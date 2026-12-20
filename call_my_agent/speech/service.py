"""One on-demand speech process. Reap it to free even the native ONNX arenas."""

import asyncio
import io
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import wave
from contextlib import aclosing, suppress
from multiprocessing.connection import Connection

from ..paths import ROOT, speech_dir
from . import relay
from .backends import BACKENDS
from .models import GIGA_FILES, PIPER_FILES, fetch_files
from .personal import PERSONAL, LineVoice, trained_id
from .voices import CATALOG, LINES, references

CACHE = speech_dir()
RATE = 16_000
MAX_SECONDS = 25
MAX_PCM = MAX_SECONDS * RATE * 2
IDLE_SECONDS = 30
VOICES = {key: voice.name for key, voice in LINES.items()}
log = logging.getLogger(__name__)
DEMO = "Привет! Я на связи. Как меня слышно? Давай обсудим, что будем делать дальше."


def phrases(text):
    """Start with one sentence, then batch full sentences for continuous speech."""
    result = []
    while len(text) > 65:
        if result and len(text) <= 125:
            break
        stops = [
            m
            for m in re.finditer(r"(?<=[.!?…])\s+", text)
            if 10 <= m.start() <= 125 and len(text) - m.end() >= 8
        ]
        if stops:
            stop = stops[-1] if result else stops[0]
        elif len(text) > 125:
            # Never split a short list at every comma or divide a decimal.
            pauses = [
                m
                for m in re.finditer(r"(?<=,)\s+(?=\D)", text)
                if 50 <= m.start() <= 125 and len(text) - m.end() >= 8
            ]
            if not pauses:
                break
            stop = pauses[-1]
        else:
            break
        result.append(text[: stop.start()])
        text = text[stop.end() :]
    return [*result, text]


class Speech:
    """No inference loop, loaded weights or microphone in the HTTP process."""

    def __init__(self, cache=CACHE, *, idle_seconds=IDLE_SECONDS, calls=True):
        if calls:
            fetch_files(cache, PIPER_FILES)
            fetch_files(cache / "gigaam", GIGA_FILES)
        self.cache = cache
        self.voice_id = "piper"
        self.speed = 1.0
        self.idle_seconds = idle_seconds
        self._lock = threading.Lock()
        self._process = self._channel = self._timer = None
        self._closed = False
        self.asr_ready = False
        self._verified = {"piper"} if calls else set()
        self._preparing = {key: threading.Lock() for key in BACKENDS}
        self.personal = None
        self.trained = {}
        if calls and self.available(PERSONAL) and self.cached(PERSONAL):
            try:
                self.personal = LineVoice.read(cache)
                self.trained[PERSONAL] = self.personal
            except FileNotFoundError:
                pass
            except (ValueError, OSError, TypeError):
                log.warning("Local line voice unavailable")
            self.trained.update(LineVoice.installed(cache))
        self.line_voices = {}
        self.set_saved({})

    def set_saved(self, saved):
        # Keep the phone's mapping alive and hand workers a snapshot of the
        # profile dictionary. They never access SQLite from a worker thread.
        self.saved = dict(saved)
        self.line_voices.clear()
        self.line_voices.update(VOICES)
        self.line_voices.update(
            {key: v.name for key, v in references().items() if self.available(v.engine)}
        )
        self.line_voices.update({key: v.name for key, v in self.trained.items()})
        self.line_voices.update(
            {key: v.name for key, v in self.saved.items() if self.available(v.engine)}
        )

    def engine_for(self, voice):
        if voice == PERSONAL or voice in self.trained:
            return PERSONAL
        if sample := self.saved.get(voice):
            return sample.engine
        return CATALOG[voice].engine

    @property
    def supertonic_cached(self):
        return self.cached("supertonic")

    def cached(self, engine):
        backend = BACKENDS[engine]
        return all((self.cache / backend.folder / name).is_file() for name in backend.files)

    @staticmethod
    def available(engine):
        return BACKENDS[engine].available()

    @property
    def worker_pid(self):
        worker = self._process
        return worker.pid if worker and worker.poll() is None else None

    def _start(self):
        # A private inherited socket. Neither prompts nor audio touch disk or argv.
        parent, child = socket.socketpair()
        with parent, child:
            self._process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "call_my_agent.engine",
                    str(child.fileno()),
                    str(self.cache),
                ],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                env={
                    **{
                        k: os.environ[k]
                        for k in ("HOME", "PATH", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE")
                        if k in os.environ
                    },
                    "ORT_DISABLE_TELEMETRY": "1",
                    "HF_HUB_OFFLINE": "1",
                    "HF_HUB_DISABLE_TELEMETRY": "1",
                    "TOKENIZERS_PARALLELISM": "false",
                    "OMP_NUM_THREADS": "1",
                    "VECLIB_MAXIMUM_THREADS": "1",
                    "OPENBLAS_NUM_THREADS": "1",
                    "MKL_NUM_THREADS": "1",
                },
                pass_fds=(child.fileno(),),
            )
            self._channel = Connection(parent.detach())

    def _stop(self):
        self.asr_ready = False
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self._channel:
            self._channel.close()
            self._channel = None
        if self._process:
            try:
                self._process.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
            self._process = None

    def close(self):
        with self._lock:
            self._closed = True
            self._stop()

    def _expire(self):
        with self._lock:
            if self._timer is threading.current_thread():
                self._stop()

    def _request(self, action, audio=b"", **args):
        with self._lock:
            if self._closed:
                raise RuntimeError("Телефон выключен.")
            if self._timer:
                self._timer.cancel()
                self._timer = None
            if not self.worker_pid:
                self._stop()
                self._start()
            try:
                self._channel.send_bytes(json.dumps([action, args, bool(audio)]).encode())
                if audio:
                    self._channel.send_bytes(audio)
                if not self._channel.poll(60):
                    raise TimeoutError("Speech worker timed out")
                result = self._channel.recv_bytes()
            except (EOFError, OSError) as exc:
                self._stop()
                raise RuntimeError("Локальная обработка речи прервалась.") from exc
            self._timer = threading.Timer(self.idle_seconds, self._expire)
            self._timer.daemon = True
            self._timer.start()
            if not result.startswith(b"+"):
                raise RuntimeError("Не удалось обработать речь локально.")
            if action in {"warm", "recognize"}:
                self.asr_ready = True
            return result[1:]

    def prepare_voice(self, voice):
        if voice in CATALOG and not CATALOG[voice].has_source:
            raise RuntimeError("Нет локального образца этого голоса.")
        if self.engine_for(voice) == PERSONAL:
            if voice not in self.trained:
                raise RuntimeError("Личный голос недоступен.")
            self.prepare_engine("fish-s2-pro")
            return
        self.prepare_engine(self.engine_for(voice))

    def prepare_engine(self, engine):
        with self._preparing[engine]:
            if engine in self._verified:
                return
            if not self.available(engine):
                raise RuntimeError("Для этого голоса установите MLX на Mac с Apple Silicon.")
            backend = BACKENDS[engine]
            fetch_files(self.cache / backend.folder, backend.files)
            self._verified.add(engine)

    def reference(self, engine, text, voice, pcm=b"", transcript="", *, tempo=1.0):
        self.prepare_engine(engine)
        return self._request(
            "reference",
            pcm,
            engine=engine,
            text=text,
            voice=voice,
            transcript=transcript,
            tempo=tempo,
        )

    def _sample(self, sample, text, speed):
        if style := BACKENDS[sample.engine].styles.get(sample.style):
            text = style.prefix + text
            speed *= style.tempo
        return self.reference(
            sample.engine, text, "custom", sample.pcm, sample.transcript, tempo=speed
        )

    def preview(self, voice, speed, text=DEMO):
        if sample := self.saved.get(voice):
            return self._sample(sample, text, speed)
        self.prepare_voice(voice)
        return self._request("speak", text=text, voice=voice, speed=speed, strict=True)

    def streams_for(self, voice):
        if sample := self.saved.get(voice):
            if sample.engine != "fish-s2-pro":
                return False
            style = BACKENDS[sample.engine].styles.get(sample.style)
            return self.speed == 1 and (style is None or style.tempo == 1)
        return self.speed == 1 and (
            (voice == PERSONAL and self.personal is not None) or voice in self.trained
        )

    @property
    def streams_line(self):
        return self.streams_for(self.voice_id)

    def relayed(self, line_id, voice=None):
        # The paired PC has only the original adapter. Never send another
        # speaker's audio or synthesize with the wrong adapter there.
        voice = voice or self.voice_id
        return voice == PERSONAL and self.streams_for(voice) and relay.active(self.cache, line_id)

    async def stream(self, text, *, line_id=None, voice=None, language="ru"):
        """Pull one block per request so a continuation can still reach the recognizer."""
        if language not in {"ru", "en"}:
            raise ValueError("Unsupported speech language")
        voice = voice or self.voice_id
        if language == "ru" and self.relayed(line_id, voice):
            started = False
            try:
                async with aclosing(relay.pcm(self.cache, line_id, text)) as audio:
                    async for block in audio:
                        started = True
                        yield block
                if started:
                    return
            except (OSError, ValueError):
                if started:
                    raise
            log.warning("Voice relay unavailable, switching to local synthesis")
        await asyncio.to_thread(self.prepare_voice, voice)
        token = secrets.token_hex(8)
        sentences = [text] if len(text) <= 125 else phrases(text)
        first = {"sentences": sentences, "profile": voice}
        if language != "ru":
            first["language"] = language
        if sample := self.saved.get(voice):
            if sample.engine != "fish-s2-pro" or not self.streams_for(voice):
                raise ValueError("Для этого образца потоковый режим недоступен.")
            if style := BACKENDS[sample.engine].styles.get(sample.style):
                first["sentences"] = [style.prefix + s for s in sentences]
            first.update(audio=sample.pcm, transcript=sample.transcript)
        done = False
        try:
            while True:
                block = await asyncio.to_thread(self._request, "part", token=token, **first)
                if not block:
                    done = True
                    return
                first = {}
                yield block
        finally:
            if not done and self.worker_pid:
                await asyncio.to_thread(self._request, "part", token=token, cancel=True)

    async def stream_wav(self, text, line_id, voice):
        """Collect a complete preview or greeting using the paired speech path."""
        buf = io.BytesIO()
        async with aclosing(self.stream(text, line_id=line_id, voice=voice)) as blocks:
            with wave.open(buf, "wb") as wav:
                wav.setparams((1, 2, RATE, 0, "NONE", ""))
                async for block in blocks:
                    wav.writeframesraw(block)
                if not wav.getnframes():
                    raise ValueError("Пустой ответ синтезатора.")
        return buf.getvalue()

    def synthesize(self, text, voice=None):
        voice = voice or self.voice_id
        if (
            (profile := self.trained.get(voice))
            and self.speed == 1.0
            and (greeting := profile.greeting(text))
        ):
            return greeting
        try:
            if sample := self.saved.get(voice):
                return self._sample(sample, text, self.speed)
            if voice != "piper":
                self.prepare_voice(voice)
            return self._request("speak", text=text, voice=voice, speed=self.speed)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            if voice == "piper":
                raise
            log.warning("Local voice unavailable, using Piper for this phrase")
            return self._request("speak", text=text, voice="piper", speed=self.speed)

    def synthesize_as(self, text, voice, engine=None):
        """Use the same worker without changing the ordinary line's settings."""
        if trained_id(voice):
            if engine not in (None, PERSONAL) or voice not in self.trained:
                raise ValueError("Дообученный голос недоступен.")
            return self.preview(voice, self.speed, text)
        if sample := self.saved.get(voice):
            if engine and engine != sample.engine:
                raise ValueError("Модель образца изменилась.")
            return self._sample(sample, text, self.speed)
        if not CATALOG[voice].has_source:
            raise RuntimeError("Нет локального образца этого голоса.")
        engine = engine or CATALOG[voice].engine
        self.prepare_engine(engine)
        return self._request(
            "speak", text=text, voice=voice, engine=engine, speed=self.speed, strict=True
        )

    def for_line(self, line_id):
        if line_id and (self.streams_line or relay.active(self.cache, line_id, listen=True)):
            return relay.Recognizer(self, line_id)
        return self

    def warm_line(self, line_id, voice=None):
        if self.relayed(line_id, voice):
            with suppress(OSError):
                relay.prewarm(self.cache, line_id)
        if not relay.active(self.cache, line_id, listen=True):
            self._request("warm")

    def warm_dispatcher(self, line_id):
        with suppress(OSError):
            relay.prewarm(self.cache, line_id)
        if not self.asr_ready:
            self._request("warm")

    def warm(self, voice=None, *, engine=None):
        if voice in CATALOG and not CATALOG[voice].has_source:
            self._request("warm")
            return
        if engine == PERSONAL or (
            not engine and self.engine_for(voice or self.voice_id) == PERSONAL
        ):
            voice = voice or PERSONAL
            self.prepare_voice(voice)
            self._request("warm", voice=voice)
            return
        if voice and not engine:
            engine = self.engine_for(voice)
        if engine and BACKENDS[engine].prewarm:
            self.prepare_engine(engine)
            self._request("warm", engine=engine)
        else:
            self._request("warm")

    def recognize(self, pcm):
        return self._request("recognize", pcm).decode()

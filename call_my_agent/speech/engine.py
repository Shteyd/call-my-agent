"""One recognizer and at most one active synthesis backend in the speech process."""

import io
import logging
import re
import subprocess
import wave
from functools import cached_property

from .backends import BACKENDS, REFERENCE_MODELS
from .backends.onnx import cpu_session, trim
from .personal import PERSONAL, trained_id
from .service import DEMO, MAX_PCM, RATE
from .voices import CATALOG

log = logging.getLogger(__name__)


def change_tempo(data, rate, tempo):
    """Preserve pitch. Only the worker's generated mono PCM crosses the pipe."""
    import numpy as np

    process = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-threads",
            "1",
            "-f",
            "f32le",
            "-ar",
            str(rate),
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-af",
            f"atempo={tempo}",
            "-f",
            "f32le",
            "pipe:1",
        ],
        input=np.asarray(data, dtype="<f4").tobytes(),
        capture_output=True,
        check=True,
        timeout=10,
    )
    return np.frombuffer(process.stdout, dtype="<f4")


def spoken_text(text):
    # Keep exact code and characters on screen, pronounce common agent names and pauses.
    text = re.sub(r"[\r\n]+", ". ", text)
    text = re.sub(r"([.!?])\.", r"\1", text)
    text = re.sub(r"\s+[—–]\s+", ", ", text)
    digits = ["ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
    text = re.sub(r"(?<![\w.,])[0-9](?!\w|[.,]\d)", lambda m: digits[int(m[0])], text)
    for name, spoken in {
        "Codex": "Кодекс",
        "OpenCode": "Оупен код",
        "MCP": "эм си пи",
        "GitHub": "Гитхаб",
        "SIP": "сип",
        "Orca": "Орка",
    }.items():
        text = re.sub(rf"\b{name}\b", spoken, text, flags=re.IGNORECASE)
    return text.strip()


class Engine:
    def __init__(self, cache):
        self.cache = cache
        self.stream = self.stream_id = None
        self.backend = None

    @cached_property
    def recognizer(self):
        folder = self.cache / "gigaam"
        features = cpu_session(folder / "preprocessor.onnx")
        decoder = cpu_session(folder / "model.int8.onnx")
        blank = int(decoder.get_modelmeta().custom_metadata_map["blank_id"])
        vocab = {}
        for line in (folder / "tokens.txt").read_text(encoding="utf8").splitlines():
            symbol, number = line.rsplit(" ", 1)
            vocab[int(number)] = symbol.replace("▁", " ")
        return features, decoder, blank, vocab

    def select(self, voice, engine=None):
        if trained_id(voice):
            self.select_backend(BACKENDS[PERSONAL], profile=voice)
        else:
            self.select_backend(BACKENDS[engine or CATALOG[voice].engine])

    def select_backend(self, factory, *, profile=PERSONAL):
        # QwenLarge inherits from Qwen. An isinstance check would reuse the
        # wrong weights on the way back to the small model.
        if (
            type(self.backend) is factory
            and getattr(self.backend, "profile_id", PERSONAL) == profile
        ):
            return
        if self.backend is not None:
            was_mlx = self.backend.mlx_extra is not None
            self.backend = None
            if was_mlx:
                import gc

                import mlx.core as mx

                gc.collect()
                mx.clear_cache()
        self.backend = factory(self.cache) if profile == PERSONAL else factory(self.cache, profile)

    def reference(self, engine, text, voice, pcm, transcript, tempo=1.0):
        import numpy as np

        self.select_backend(REFERENCE_MODELS[engine])
        text = spoken_text(text)
        if pcm:
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
            if np.abs(samples).max() < 0.003:
                raise ValueError("В образце слишком тихо.")
            data, rate = self.backend.clone(samples, transcript, text)
        else:
            data, rate = self.backend.synthesize(voice, text, 1.0)
        if tempo != 1.0:
            data = change_tempo(data, rate, tempo)
        return self.waveform(data, rate)

    def speak(self, text, voice, speed, engine=None):
        if trained_id(voice) or CATALOG[voice].language == "ru":
            text = spoken_text(text)
        self.select(voice, engine)
        data, rate = self.backend.synthesize(voice, text, speed)
        return self.waveform(data, rate)

    @staticmethod
    def waveform(data, rate):
        import numpy as np

        samples = np.asarray(data).ravel()
        if not samples.size or not np.isfinite(samples).all():
            raise RuntimeError("Получен пустой или повреждённый звук.")
        if samples.dtype != np.dtype("<i2"):
            gain = min(2.0, 0.93 / max(0.01, np.abs(samples).max()))
            samples = (np.clip(samples * gain, -1, 1) * 32767).astype("<i2")
            samples = trim(samples, rate)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as output:
            output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            output.writeframes(samples.tobytes())
        return buffer.getvalue()

    def recognize(self, pcm):
        import numpy as np

        if len(pcm) % 2 or not RATE // 2 <= len(pcm) <= MAX_PCM:
            return ""
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if np.abs(samples).max() < 0.003:
            return ""
        loud = np.flatnonzero(np.abs(samples) > 0.002)
        samples = samples[max(0, loud[0] - RATE // 4) : loud[-1] + RATE // 4]
        features, decoder, blank, vocab = self.recognizer
        data, length = features.run(
            None,
            {
                "waveforms": samples[None, :],
                "waveform_lengths": np.array([samples.size], dtype=np.int64),
            },
        )
        scores, frames = decoder.run(None, {"features": data, "feature_lengths": length})
        # CTC collapses adjacent repeats before removing the blank token.
        ids = scores[0, : int(frames[0])].argmax(axis=-1)
        if not ids.size:
            return ""
        unique = ids[np.r_[True, ids[1:] != ids[:-1]]]
        return "".join(vocab[i] for i in unique if i != blank).strip()

    def _end_stream(self):
        stream, self.stream = self.stream, None
        self.stream_id = None
        if stream:
            stream.close()

    def _part(
        self,
        token,
        sentences=None,
        cancel=False,
        profile=PERSONAL,
        pcm=b"",
        transcript="",
        language="ru",
    ):
        from .stream import line_pcm

        if cancel:
            if token == self.stream_id:
                self._end_stream()
            return b""
        if sentences:
            self._end_stream()
            reference = None
            if pcm:
                import numpy as np

                self.select_backend(BACKENDS["fish-s2-pro"])
                samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
                reference = self.backend.prepare_reference(samples, transcript)
            else:
                self.select_backend(BACKENDS[PERSONAL], profile=profile)
            # The Russian normalizer rewrites digits and names like GitHub in Cyrillic.
            if language == "ru":
                sentences = [spoken_text(s) for s in sentences]
            self.stream = line_pcm(self.backend, sentences, reference)
            self.stream_id = token
        if self.stream_id != token or not self.stream:
            raise RuntimeError("Inactive voice stream")
        try:
            data = next(self.stream, b"")
        except Exception:
            self._end_stream()
            raise
        if not data:
            self._end_stream()
        return data

    def run(self, action, args, pcm):
        if action == "part":
            return self._part(**args, pcm=pcm)
        if self.stream is not None and action != "recognize":
            self._end_stream()
        if action == "reference":
            return self.reference(pcm=pcm, **args)
        if action == "warm":
            _ = self.recognizer
            if args.get("engine"):
                self.select_backend(BACKENDS[args["engine"]])
            elif args.get("voice"):
                self.select(args["voice"])
            return b""
        if action == "speak":
            strict = args.pop("strict", False)
            try:
                return self.speak(**args)
            except Exception:
                if (
                    trained_id(args["voice"])
                    or CATALOG[args["voice"]].engine != "supertonic"
                    or args.get("text") == DEMO
                    or strict
                ):
                    raise
                log.warning("Using fallback voice")
                return self.speak(**{**args, "voice": "piper"})
        if action == "recognize":
            return self.recognize(pcm).encode()
        raise ValueError("Unknown request")

"""Direct SIP with one explicitly configured handset on a trusted local network."""

import asyncio
import contextlib
import errno
import io
import ipaddress
import logging
import socket
import subprocess
import time
import wave

from .inbox import RouteError
from .paths import LOCAL, SIP_SOURCES
from .speech import RATE, Speech
from .turn import Turn

log = logging.getLogger(__name__)
BINARY = LOCAL / "cma-desk"
# Keep sending RTP during the handset's playout delay. The SIP port already
# pads each prompt with 160 ms. This guard applies only to an automatic hangup.
GOODBYE_MS = 300
MEDIA_FIELDS = (
    "sent",
    "reports",
    "out_lost",
    "out_jitter_us",
    "out_jitter_max_us",
    "received",
    "in_lost",
    "in_jitter_us",
    "in_jitter_max_us",
    "in_reordered",
    "in_buffer_discards",
    "playout_underruns",
    "max_frame_gap_ms",
)


def media_report(values):
    codec, *fields = values
    stats = dict(zip(MEDIA_FIELDS, map(int, fields), strict=True))
    if not stats["reports"]:
        for key in ("out_lost", "out_jitter_us", "out_jitter_max_us"):
            stats[key] = None
    return {"codec": codec, **stats, "ended": time.time()}


NETWORKS = tuple(
    map(ipaddress.ip_network, ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
)


def private_address(address):
    ip = ipaddress.IPv4Address(address)
    if not any(ip in network for network in NETWORKS):
        raise ValueError("Укажите локальный IPv4-адрес телефона.")
    return str(ip)


def phone_audio(wav, *, cue=True, goodbye=False):
    """Resample a local WAV to 16 kHz mono and cue the start of a reply."""
    import numpy as np

    with wave.open(io.BytesIO(wav)) as f:
        rate = f.getframerate()
        samples = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
    sound = np.interp(np.arange(0, len(samples), rate / RATE), np.arange(len(samples)), samples)
    return sound.astype("<i2").tobytes() + reply_tail(cue=cue, goodbye=goodbye)


def reply_tail(*, cue=True, goodbye=False):
    """Only the very last block carries the listening cue or hangup guard."""
    import numpy as np

    if goodbye:
        return bytes(2 * RATE * GOODBYE_MS // 1000)
    if not cue:
        return b""
    t = np.arange(RATE // 6)
    beep = 6400 * np.sin(2 * np.pi * 880 * t / RATE) * np.hanning(len(t))
    return bytes(2 * (RATE // 8)) + beep.astype("<i2").tobytes()


class Desk:
    """The subprocess owns SIP for its lifetime. Exchange events carry a unique call tag."""

    def __init__(self, address, port, listen_port=5060):
        self.address = private_address(address)
        if not 1 <= port <= 65535 or not 1 <= listen_port <= 65535:
            raise ValueError("Неверный порт SIP.")
        self.port = port
        self.listen_port = listen_port
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            # UDP connect only selects the local interface, it sends no packets.
            sock.connect((self.address, self.port))
            self.local = private_address(sock.getsockname()[0])
        if self.local == self.address and self.port == self.listen_port:
            raise ValueError("У телефона и Mac должны быть разные адреса или порты.")
        self.process = self.reader = self.current = None
        self.last_media = None
        self.ready = False
        sources = ["desk.cpp", "Makefile", "build.sh"]
        if not BINARY.exists() or any(
            (SIP_SOURCES / name).stat().st_mtime > BINARY.stat().st_mtime for name in sources
        ):
            subprocess.run(["/bin/sh", SIP_SOURCES / "build.sh", "--output", LOCAL], check=True)

    async def open(self, line):
        # During a restart the previous HTTP socket can close before PJSIP has
        # finished releasing its UDP socket. Never change the configured port.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 4
        while True:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                    probe.bind((self.local, self.listen_port))
                break
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE or loop.time() >= deadline:
                    raise RuntimeError(f"Проверьте UDP-порт {self.listen_port} на Mac.") from exc
                await asyncio.sleep(0.1)
        self.process = await asyncio.create_subprocess_exec(
            BINARY,
            self.local,
            str(self.listen_port),
            self.address,
            str(self.port),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            hello = await asyncio.wait_for(self.process.stdout.readline(), 8)
            if not hello.startswith(b"READY "):
                raise RuntimeError(f"Проверьте UDP-порт {self.listen_port} на Mac.")
        except BaseException:
            await self.close()
            raise
        self.ready = True
        self.reader = asyncio.create_task(self._read(line))
        zero = "диспетчер" if line.dispatcher.profile.enabled else "проверка связи"
        print(
            f"SIP на Mac {self.local}:{self.listen_port} · 0 — {zero} · 1–9 — линии",
            flush=True,
        )

    async def close(self):
        self.ready = False
        if self.reader:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
        if self.process and self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.terminate()
            try:
                await asyncio.wait_for(self.process.communicate(), 3)
            except TimeoutError:
                self.process.kill()
                await self.process.communicate()

    def _send(self, op, tag, value=0, audio=b""):
        if self.ready:
            self.process.stdin.write(f"{op} {tag} {value}\n".encode() + audio)

    def _attach(self, call, tag):
        self.current = call
        self.tag = tag
        self.events = asyncio.Queue(maxsize=180)
        return self.events

    async def _read(self, line):
        from .line import Conflict

        try:
            while raw := await self.process.stdout.readline():
                kind, tag, *args = raw.decode("ascii").split()
                if kind == "MEDIA":
                    try:
                        self.last_media = media_report(args)
                    except ValueError:
                        log.warning("Некорректный отчёт RTP.")
                    continue
                payload = args[0] if args else ""
                if kind == "PCM":
                    size = int(payload)
                    if not 0 < size <= 65536 or size % 2:
                        raise ValueError("Неверный размер звукового фрагмента.")
                    payload = await self.process.stdout.readexactly(size)
                if kind == "IN":
                    try:
                        call = line.dial(payload, desk_id=tag)
                    except Conflict:
                        self._send("DROP", tag, 486)
                    except RouteError:
                        self._send("DROP", tag, 404)
                    else:
                        self._attach(call, tag)
                    continue
                if not self.current or self.tag != tag:
                    continue
                if kind == "END" and self.current.desk_id and not self.current.picked:
                    line.finish(self.current, "hung_up")
                    self.current = None
                else:
                    await self.events.put((kind, payload))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Ошибка аудиоканала SIP")
        finally:
            if self.ready:
                self.ready = False
                if self.current and self.current.device == "desk":
                    line.finish(self.current, "hung_up")
                if self.current and self.current.desk_id and not self.current.picked:
                    line.finish(self.current, "cancelled")
                if self.current and not self.events.full():
                    self.events.put_nowait(("END", ""))
                log.error("SIP отключился. Телефон в браузере доступен.")
                line.notify()

    def play_turn(self, call):
        if self.current is call:
            self.events.put_nowait(("TURN", ""))

    async def play_stream(self, call, first, rest):
        """Send contiguous audio while the normal event loop still handles hangup."""
        if self.current is not call:
            return
        tag, turn = self.tag, call.turn
        self.events.put_nowait(("STREAM", ""))
        self._send("STREAM", tag, len(first), first)
        async for pcm in rest:
            if self.current is not call or turn != call.turn:
                return
            self._send("CHUNK", tag, len(pcm), pcm)
            await self.process.stdin.drain()
        if self.current is call and turn == call.turn:
            tail = reply_tail(goodbye=call.end_call)
            self._send("LAST", tag, len(tail), tail)
            await self.process.stdin.drain()

    async def play_progress(self, call, audio):
        pcm = await asyncio.to_thread(phone_audio, audio, cue=False)
        if call.voice_window:
            await call.voice_window.before_speaking()
        if self.current is call and call.state == "waiting":
            self._send("NOTE", self.tag, len(pcm), pcm)
            call.progress_until = time.monotonic() + len(pcm) / (2 * RATE) + 0.32

    def cancel_incoming(self, call):
        if self.current is call:
            self._send("DROP", self.tag, 486)
            self.current = None

    async def _play(self, tag, call, line, index=0):
        audio = call.audio if index == 0 else await line.part(call, index)
        if not audio:
            raise RuntimeError("Не удалось подготовить звук для аппарата.")
        more = index + 1 < len(call.phrases)
        pcm = await asyncio.to_thread(
            phone_audio,
            audio,
            cue=not more and not call.pairing,
            goodbye=not more and call.end_call,
        )
        if index == 0:
            op = "BEGIN" if more else "PLAY"
        else:
            op = "MORE" if more else "LAST"
        self._send(op, tag, len(pcm), pcm)
        await self.process.stdin.drain()
        if more:
            # Buffer ahead, without blocking keypresses and remote hangup on synthesis.
            events, turn = self.events, call.turn

            def ready(part):
                if (
                    not part.cancelled()
                    and self.current is call
                    and call.turn == turn
                    and call.state == "connected"
                ):
                    events.put_nowait(("PART", (turn, index + 1)))

            line.part(call, index + 1).add_done_callback(ready)

    async def ring(self, line, call):
        """Handle either direction. Picking up in the browser cancels this task."""
        if not self.ready:
            if call.desk_id:
                line.finish(call, "cancelled")
            return
        tag = call.desk_id or "o" + call.id
        if call.desk_id:
            events = self.events
            self._send("PICK", tag)
        else:
            events = self._attach(call, tag)
            self._send("DIAL", tag, int(call.number))

        def recognition():
            if isinstance(line.speech, Speech) and not call.dialogue:
                return line.speech.for_line(call.line_id)
            return line.speech

        def new_turn():
            return Turn(line.preferences["pause"], line.preferences["adaptive"])

        try:
            turn = new_turn()
            listening = False
            while not call.done.is_set():
                kind, value = await events.get()
                if kind == "END":
                    break
                if kind in ("UP", "TURN", "STREAM"):
                    if kind == "UP":
                        line.pickup(call.id, device="desk")
                    turn = new_turn()
                    listening = False
                    if kind != "STREAM":
                        await self._play(tag, call, line)
                    continue
                if call.state == "waiting" and kind == "KEY" and value == "*":
                    line.request_callback(call.id, call.message_id, device="desk")
                    break
                if (
                    kind == "KEY"
                    and call.device == "desk"
                    and not call.end_call
                    and call.state in {"preparing", "connected"}
                    and call.dialogue
                    and (value.isdigit() or value == "*" or (value == "#" and not turn.started))
                ):
                    self._send("PAUSE", tag)
                    listening = False
                    turn = new_turn()
                    line.dispatcher_key(call, value)
                    continue
                if call.voice_window:
                    if kind == "PCM":
                        submit = await turn.push(value, recognition())
                        call.voice_window.observe(turn, len(value))
                    elif kind == "KEY" and value == "#" and turn.started:
                        submit = True
                    else:
                        continue
                    if submit:
                        extra = await turn.decode(recognition())
                        if call.voice_window.continuation(extra):
                            line.extend_voice(call, extra)
                        turn = new_turn()
                    continue
                if call.state != "connected" or call.device != "desk":
                    continue
                if kind == "PART":
                    part_turn, index = value
                    if call.turn == part_turn:
                        await self._play(tag, call, line, index)
                    continue
                if kind == "PLAYED":
                    if call.response_id:
                        line.shown(call.id, call.response_id, device="desk")
                    if call.pairing:
                        self._send("PAUSE", tag)
                        continue
                    listening = True
                    continue
                if call.end_call:
                    continue
                if (
                    call.transferred
                    and kind == "KEY"
                    and value == "*"
                    and not turn.started
                    and not turn.digits
                    and listening
                ):
                    self._send("PAUSE", tag)
                    listening = False
                    line.return_to_dispatcher(call, "desk")
                    continue
                if call.pairing and kind == "KEY" and value.isdigit():
                    self._send("PAUSE", tag)
                    listening = False
                    line.reply(call.id, value, "keypad", device="desk")
                    continue
                if call.pairing:
                    continue
                if kind == "KEY":
                    submit = turn.key(value)
                elif kind == "PCM" and listening:
                    submit = await turn.push(value, recognition())
                else:
                    continue
                if not submit:
                    continue
                # Auto-detected pauses can be false endings. Keep the RTP
                # input open until we have actually yielded to an answer.
                follow = bool((call.line_id or call.dialogue) and kind == "PCM")
                if not follow:
                    self._send("PAUSE", tag)
                listening = False
                if turn.digits:
                    line.reply(call.id, turn.digits, "keypad", device="desk")
                else:
                    reply = await turn.decode(recognition())
                    if reply and any(c.isalnum() for c in reply):
                        line.reply(call.id, reply, "voice", device="desk", listen_for_more=follow)
                        turn = new_turn()
                    else:
                        turn = new_turn()
                        await self._play(tag, call, line)
        except Exception:
            log.exception("Ошибка прямого вызова SIP")
        finally:
            if self.current is call:
                self.current = None
            self._send("DROP", tag)
            if (call.desk_id or call.device == "desk") and not call.done.is_set():
                line.finish(call, "hung_up")

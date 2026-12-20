"""One local line. A caller can wait for a reply, decline, hangup or timeout."""

import asyncio
import io
import logging
import secrets
import sqlite3
import subprocess
import time
import wave
from contextlib import aclosing

from . import ringer
from .call import Call
from .desk import Desk
from .dispatcher import Dispatcher
from .dispatcher.transfer import Transfer
from .harnesses import BUILTINS
from .inbox import Inbox, RouteError
from .speech import VOICES, Speech, phrases
from .speech.library import VoiceLibrary
from .speech.personal import PERSONAL
from .turn import VoiceWindow

log = logging.getLogger(__name__)
ACTIVE = {"preparing", "ringing", "connected", "transcribing", "waiting"}
CALLBACK_WINDOW = 10 * 60
DESK_PICKUP_SECONDS = 0.4
SPEECH_ERRORS = (OSError, RuntimeError, ValueError, KeyError, EOFError, subprocess.SubprocessError)


class Conflict(Exception):
    """A command concerns a busy line, an old call or an outdated phase."""


class Line:
    def __init__(
        self,
        speech: Speech | None,
        desk: Desk | None = None,
        inbox=None,
        *,
        provider=None,
        harnesses=BUILTINS,
    ):
        self.harnesses = harnesses
        self.speech = speech
        self.desk = desk
        self.call: Call | None = None
        self.changed = asyncio.Event()
        self.revision = secrets.token_hex(8)
        self.tasks = set()
        self.retire = None
        self.inbox = inbox or Inbox()
        self.library = VoiceLibrary(
            self.inbox.db, speech.trained if isinstance(speech, Speech) else None
        )
        if isinstance(speech, Speech):
            speech.set_saved(self.library.saved)
        self.dispatcher = Dispatcher(self.inbox, provider, saved=self.library.saved)
        self.inbox.on_change = self.notify
        self.last_browser = 0.0
        self.callbacks = {}
        self.preferences = self.inbox.preferences(
            speech.voice_id if isinstance(speech, Speech) else "piper"
        )
        self.voices = speech.line_voices if isinstance(speech, Speech) else VOICES
        if isinstance(speech, Speech):
            if self.preferences["voice"] not in self.voices:
                # A Docker run shares preferences but cannot load a Mac-only voice.
                self.preferences["voice"] = "piper"
            speech.voice_id, speech.speed = self.preferences["voice"], self.preferences["speed"]

    def heartbeat(self, browser=None):
        self.last_browser = time.monotonic()
        call = self.call
        if call and call.browser and browser != call.browser:
            return
        if (
            call
            and call.state in ACTIVE
            and call.device == "web"
            and call.timeout is None
            and not call.end_call
        ):
            # Release an abandoned handset, never cut off a browser that is still present.
            if call.timer:
                call.timer.cancel()
            call.timer = asyncio.get_running_loop().call_later(120, self.finish, call, "hung_up")

    def settings(self, voice, speed, pause, adaptive=True):
        self.inbox.save_preferences(voice, speed, pause, adaptive)
        self.preferences = self.inbox.preferences(voice)
        if self.speech:
            self.speech.voice_id, self.speech.speed = voice, speed
        self.notify()

    def voice_for(self, line_id, *, overrides=None):
        if not line_id:
            return self.preferences["voice"]
        if overrides is None:
            overrides = self.library.overrides()
        key = overrides.get(line_id)
        return key if key in self.voices else self.preferences["voice"]

    def snapshot(self, browser=None):
        call = self.call
        state = call.public(browser) if call else None
        overrides = self.library.overrides()
        active_voice = None
        if call:
            if call.dialogue:
                active_voice = call.dialogue.profile.voice
            elif call.line_id:
                active_voice = self.voice_for(call.line_id, overrides=overrides)
            if call.message_id:
                state["delivered"] = self.inbox.delivered(call.message_id)
                state["callback_until"] = self.callbacks.get(call.message_id)
        profile = self.dispatcher.profile
        return {
            "revision": self.revision,
            "lines": self.inbox.directory(),
            "dispatcher_name": profile.name if profile.enabled else None,
            "active_voice": active_voice,
            "preferences": self.preferences,
            "voices": self.voices,
            "voice_overrides": overrides,
            "extra_voices_cached": isinstance(self.speech, Speech)
            and self.speech.supertonic_cached,
            "speech": self.speech is not None,
            "mac_ring": ringer.available() and not self.desk,
            "desk": bool(self.desk and self.desk.ready),
            "call": state,
        }

    def notify(self):
        self.revision = secrets.token_hex(8)
        self.changed.set()
        self.changed = asyncio.Event()

    def require(self, call_id, states=ACTIVE, device=None):
        call = self.call
        if not call or call.id != call_id or call.state not in states:
            raise Conflict("Состояние звонка изменилось.")
        if device and call.device != device:
            raise Conflict("Звонок уже принят на другом устройстве.")
        return call

    def start(self, **kwargs):
        if self.call and self.call.state in ACTIVE:
            raise Conflict("Линия занята. Завершите текущий звонок.")
        if self.retire:
            self.retire.cancel()
        call = self.call = Call(**kwargs)
        if call.timeout:
            call.timer = asyncio.get_running_loop().call_later(
                call.timeout, self.finish, call, "timeout"
            )
        call.task = asyncio.create_task(self._ring(call))
        self.tasks.add(call.task)
        call.task.add_done_callback(self.tasks.discard)
        self.notify()
        return call

    def dial(self, number, *, desk_id=None, expected_id=None, browser=None, dispatcher=False):
        if number == "0":
            if dispatcher and not self.dispatcher.profile.enabled:
                raise RouteError("Диспетчер сейчас выключен.")
            if (desk_id or dispatcher) and self.dispatcher.profile.enabled:
                dialogue = self.dispatcher.begin()
                return self.start(
                    question=dialogue.profile.greeting,
                    agent=dialogue.profile.name,
                    number=number,
                    source="dispatcher",
                    timeout=None,
                    outgoing=True,
                    desk_id=desk_id,
                    browser=browser,
                    dialogue=dialogue,
                )
            return self.start(
                question="Проверка связи. После сигнала скажите пару слов. Я повторю их.",
                agent="Проверка связи",
                number=number,
                source="check",
                timeout=120 if desk_id else None,
                outgoing=True,
                desk_id=desk_id,
                browser=browser,
            )
        route = self.inbox.by_number(number)
        if not route:
            raise RouteError("На кнопке нет сессии агента.")
        if expected_id is not None and expected_id != route["id"]:
            raise RouteError("Назначение кнопки изменилось. Выберите линию снова.")
        pending = self.inbox.response(route["id"])
        greeting = f"Линия {number}. Говорите."
        return self.start(
            question=pending["response"] if pending else greeting,
            agent=route["label"],
            number=number,
            source="inbox",
            timeout=None,
            outgoing=True,
            line_id=route["id"],
            response_id=pending["id"] if pending else None,
            end_call=bool(pending and pending["end_call"]),
            desk_id=desk_id,
            browser=browser,
        )

    async def pair(self, pairing, intro):
        call = self.start(
            question=pairing.invitation(self.inbox, intro),
            agent=pairing.label,
            number="0",
            source="pairing",
            timeout=90,
            pairing=pairing,
        )
        try:
            await call.done.wait()
        except asyncio.CancelledError:
            self.finish(call, "cancelled")
            raise
        return {
            "status": pairing.status or call.state,
            "number": pairing.selected,
            "label": pairing.label,
        }

    async def ask(self, question, agent, number, timeout, line_key=None):
        route = self.inbox.owner(line_key) if line_key else None
        call = self.start(
            question=question,
            agent=route["label"] if route else agent,
            number=route["number"] if route else number,
            timeout=timeout,
            source="agent",
            line_id=route["id"] if route else None,
            asking=bool(route),
        )
        try:
            if route:
                await asyncio.wait_for(call.first.wait(), timeout)
            else:
                await call.done.wait()
        except TimeoutError:
            if not call.picked:
                self.finish(call, "timeout")
            elif not call.first.is_set():
                return {"id": call.id, "status": "listening", "reply": None}
        except asyncio.CancelledError:
            if not (route and call.picked):
                self.finish(call, "cancelled")
            raise
        finally:
            call.asking = False
        if call.submission and call.submission.get("message_id"):
            self.inbox.seen(call.submission["message_id"])
        return call.submission or call.result()

    async def _render(self, text, dialogue=None, line_id=None, *, voice=None):
        try:
            if dialogue:
                profile = dialogue.profile
                if text == profile.greeting:
                    return await self.dispatcher.greeting_audio(self.speech, profile)
                return await self.dispatcher.render(self.speech, profile, text)
            voice = voice or self.voice_for(line_id)
            if line_id and isinstance(self.speech, Speech) and self.speech.relayed(line_id, voice):
                if greeting := self.speech.personal.greeting(text):
                    return greeting
                try:
                    return await self.speech.stream_wav(text, line_id, voice)
                except (RuntimeError, OSError, ValueError):
                    log.warning("Could not render remote greeting")
            if isinstance(self.speech, Speech):
                return await asyncio.to_thread(self.speech.synthesize, text, voice)
            return await asyncio.to_thread(self.speech.synthesize, text)
        except SPEECH_ERRORS:
            if dialogue and isinstance(self.speech, Speech):
                # A dispatcher on a missing/unsupported backend must still be
                # reachable. Previews stay strict and the preference is unchanged.
                log.warning("Dispatcher voice unavailable, using Piper for this phrase")
                try:
                    return await asyncio.to_thread(
                        self.speech.synthesize, dialogue.profile.pronounce(text), "piper"
                    )
                except SPEECH_ERRORS:
                    log.warning("Dispatcher fallback unavailable")
            else:
                log.warning("Speech synthesis failed")
            return b""

    def part(self, call, index):
        """Make the next clause only on demand. Replay does not repeat synthesis."""
        if index not in range(1, len(call.phrases)):
            raise Conflict("Фрагмент недоступен.")
        if index not in call.parts:
            line = call.line_id if call.desk_id or call.device == "desk" else None
            task = asyncio.create_task(
                self._render(
                    call.phrases[index], call.dialogue, line, voice=self.voice_for(call.line_id)
                )
            )
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            call.parts[index] = task
        return call.parts[index]

    async def _prepare(self, call, *, transfer=None):
        if self.speech:
            parts = phrases(call.question)
            owner = call.speaking
            target = transfer or call.line_id
            line = target if call.desk_id or call.device == "desk" else None
            sound = await self._render(
                parts[0],
                None if transfer else call.dialogue,
                line,
                voice=self.voice_for(target),
            )
            if not call.done.is_set() and call.speaking is owner:
                call.phrases, call.audio = parts, sound

    async def _ring(self, call):
        # The SIP peer is already ringing while we synthesize the greeting.
        started = time.monotonic()
        await self._prepare(call)
        call.state = "ringing"
        if call.outgoing and not call.desk_id:
            self.pickup(call.id)
            return
        if not call.desk_id:
            self.notify()
        if self.desk and call.audio:
            if call.desk_id and call.source in {"inbox", "dispatcher"}:
                remaining = DESK_PICKUP_SECONDS - (time.monotonic() - started)
                if remaining > 0:
                    await asyncio.sleep(remaining)
            await self.desk.ring(self, call)
        elif call.desk_id:
            self.finish(call, "cancelled")

    @staticmethod
    def stop_ring(call):
        if call.bell:
            call.bell.cancel()
            call.bell = None
        call.ringer = None

    def ring_mode(self, call_id, mode):
        call = self.require(call_id, {"ringing"})
        if call.outgoing or call.desk_id:
            raise Conflict("Не входящий вызов.")
        if mode == "mac":
            if call.ringer in {"browser", "mac", "muted"}:
                return
            if self.desk or not ringer.available():
                mode = "blocked"
            else:
                call.bell = asyncio.create_task(self._mac_ring(call))
                self.tasks.add(call.bell)
                call.bell.add_done_callback(self.tasks.discard)
        elif mode in {"browser", "muted"}:
            self.stop_ring(call)
        else:
            raise RouteError("Неизвестный режим звонка.")
        call.ringer = mode
        self.notify()

    async def _mac_ring(self, call):
        try:
            await ringer.play(lambda: time.monotonic() - self.last_browser < 28)
            if call.bell is asyncio.current_task():
                call.bell = call.ringer = None
                self.notify()
        except OSError:
            if call.state == "ringing" and call.bell is asyncio.current_task():
                call.ringer = "blocked"
                self.notify()
            log.warning("Unable to play the Mac ringtone")

    def warm(self, call):
        if not isinstance(self.speech, Speech) or call.end_call:
            return
        profile = call.dialogue.profile if call.dialogue else None
        voice = profile.voice if profile else self.voice_for(call.line_id)
        if profile:
            remote = self.dispatcher.speech_route(self.speech, profile)
        else:
            remote = call.line_id if self.speech.relayed(call.line_id, voice) else None
        if not remote and self.speech.asr_ready:
            return
        task = asyncio.create_task(self._warm(profile.engine if profile else None, remote, voice))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _warm(self, engine, remote=None, voice=None):
        try:
            if remote and engine == PERSONAL:
                # For a dispatcher only TTS was opted in. ASR stays on this Mac.
                await asyncio.to_thread(self.speech.warm_dispatcher, remote)
            elif remote:
                await asyncio.to_thread(self.speech.warm_line, remote, voice)
            else:
                await asyncio.to_thread(self.speech.warm, voice, engine=engine)
        except (KeyError, RuntimeError, OSError):
            log.warning("Could not warm up speech recognition")

    def pickup(self, call_id, device="web", browser=None):
        call = self.require(call_id, {"ringing"})
        if call.desk_id and device != "desk":
            raise Conflict("Звонок начат с аппарата.")
        self.stop_ring(call)
        if call.task is not asyncio.current_task():
            call.task.cancel()  # A browser picked up before the desk phone.
        call.picked = time.time()
        call.device = device
        if device == "web" and browser:
            call.browser = browser
        call.state = "connected"
        if device == "desk" and not call.pairing:
            self.warm(call)
        if call.line_id or (device == "web" and call.source in {"demo", "check", "dispatcher"}):
            if call.timer:
                call.timer.cancel()
            call.timeout = None
            if device == "web":
                self.heartbeat(call.browser)
        self._closing_timer(call)
        self.notify()

    def take_over(self, call_id, browser):
        call = self.require(call_id, {"connected", "waiting"}, "web")
        if not browser or call.end_call:
            raise Conflict("Нельзя перенести этот звонок.")
        call.browser = browser
        self.heartbeat(browser)
        self.notify()

    def _closing_timer(self, call):
        # Normally the audio device confirms playback. Do not hold the line
        # forever if a browser is suspended or disappears during the goodbye.
        if not call.end_call or call.device != "web":
            return
        if call.timer:
            call.timer.cancel()
        seconds = 0
        if call.audio:
            try:
                with wave.open(io.BytesIO(call.audio)) as wav:
                    seconds = wav.getnframes() / wav.getframerate()
            except (wave.Error, EOFError):
                seconds = 15
        # The browser signals completion. This is only a fallback for abandoned tabs.
        call.timer = asyncio.get_running_loop().call_later(
            120 if len(call.phrases) > 1 else seconds + 5, self.finish, call, "received"
        )

    async def transcribe(self, call_id, pcm, device="web"):
        call = self.require(call_id, {"connected"}, device)
        if not self.speech:
            raise Conflict("Распознавание речи выключено.")
        call.state = "transcribing"
        self.notify()
        try:
            text = await asyncio.to_thread(self.speech.recognize, pcm)
        finally:
            # A slow transcription may outlive its call. Never reopen a closed line.
            if not call.done.is_set():
                call.state = "connected"
                self.notify()
        self.require(call_id, {"connected"}, device)
        return text

    def reply(self, call_id, reply, method, device="web", *, listen_for_more=False):
        call = self.require(call_id, {"connected"}, device)
        if call.end_call:
            raise Conflict("Агент завершает звонок.")
        if call.pairing:
            if method != "keypad" or len(reply) != 1 or reply not in "0123456789":
                raise RouteError("Нажмите одну цифру. Ноль отменяет подключение.")
            text = call.pairing.choose(self.inbox, reply)
            done = call.pairing.status is not None
            self.respond(call, text, call.id if done else None, end_call=done)
            return
        if call.source == "check":
            call.reply, call.method = reply, method
            echoed = " ".join(reply) if method == "keypad" else reply[:260]
            self.respond(call, "Я услышал. " + echoed + " До связи!", call.id, end_call=True)
            return
        if call.dialogue:
            self._dispatch(call, reply, listen_for_more)
            return
        self._submit(call, reply, method, listen_for_more)

    def _dispatch(self, call, text, listen_for_more):
        call.clear_audio()
        call.state = "preparing"
        call.voice_window = VoiceWindow(text, call.question) if listen_for_more else None
        call.speaking = asyncio.create_task(self._dispatch_answer(call, text))
        self.tasks.add(call.speaking)
        call.speaking.add_done_callback(self.tasks.discard)
        self.notify()

    def dispatcher_key(self, call, key):
        """A DTMF choice can supersede a web search or a draft before playback."""
        self.require(call.id, {"connected", "preparing"}, "desk")
        if not call.dialogue or call.end_call or key not in "0123456789#*":
            raise Conflict("Диспетчер не на линии.")
        if call.speaking and not call.speaking.done():
            call.speaking.cancel()
        if key == "*":
            key = "отмена" if call.dialogue.pending else "0"
        self._dispatch(call, key, False)

    def return_to_dispatcher(self, call, device):
        self.require(call.id, {"connected"}, device)
        if not call.transferred or call.dialogue or call.end_call:
            raise Conflict("Эта линия не была переведена диспетчером.")
        if call.speaking and not call.speaking.done():
            call.speaking.cancel()
        call.dialogue = self.dispatcher.begin()
        call.transferred = False
        call.source, call.number, call.agent = "dispatcher", "0", call.dialogue.profile.name
        call.line_id = call.message_id = call.response_id = call.queued_at = None
        call.reply = call.method = call.submission = call.voice_window = None
        call.delivery_failed = False
        call.progress_until = 0
        self.respond(call, call.dialogue.profile.greeting)

    async def _dispatch_answer(self, call, text):
        dialogue = call.dialogue

        def current_turn():
            return (
                not call.done.is_set()
                and call.speaking is asyncio.current_task()
                and call.dialogue is dialogue
            )

        try:
            answer = await dialogue.plan(text)
            if not current_turn():
                return
            target = Transfer.prepare(self.inbox, answer)
            if target:
                call.question = target.question
            else:
                call.question = answer.text
                profile = dialogue.profile
                if profile.engine == PERSONAL and answer.text != profile.greeting:
                    # A continuation can cancel the task before the first block is ready.
                    if await self._stream_reply(
                        call,
                        profile.pronounce(answer.text),
                        profile.voice,
                        self.dispatcher.speech_route(self.speech, profile),
                        lambda: call.accept_answer(text, answer),
                    ):
                        return
            await self._prepare(call, transfer=target.line_id if target else None)
            if not current_turn():
                return
            if call.voice_window:
                await call.voice_window.before_speaking()
            if not current_turn():
                return
            call.voice_window = None
            if call.device == "desk" and not call.audio:
                raise RouteError("Не получилось подготовить звук. Повтори команду.")
            if target:
                target.check_current(self.inbox)
                call.transfer(target)
                if call.device == "desk":
                    self.warm(call)
            else:
                call.accept_answer(text, answer)
            self._play_ready(call)
        except RouteError as exc:
            if current_turn():
                self.respond(call, str(exc))
        except (sqlite3.Error, RuntimeError, OSError, ValueError):
            # Provider payloads, notes and speech are private, even on failure.
            if current_turn():
                log.warning("Не удалось обработать вопрос диспетчеру.")
                self.respond(call, "Не удалось ответить. Попробуем ещё раз.")

    def extend_voice(self, call, text):
        """A caller resumed before hearing the answer to the previous fragment."""
        self.require(call.id, {"waiting", "preparing"}, "desk")
        window = call.voice_window
        if not window or not (call.message_id or call.dialogue):
            raise Conflict("Реплика уже завершена.")
        if call.speaking:
            call.speaking.cancel()
        call.question = window.question
        call.response_id = None
        call.end_call = call.delivery_failed = False
        if call.dialogue:
            self._dispatch(call, window.text + " " + text, True)
            return
        self._submit(call, window.text + " " + text, "voice", True, replaces=call.message_id)

    def _submit(self, call, reply, method, listen_for_more, *, replaces=None):
        if call.line_id:
            message_id = secrets.token_hex(8)
            self.inbox.enqueue(call, reply, method, message_id, replaces=replaces)
            call.voice_window = VoiceWindow(reply, call.question) if listen_for_more else None
            call.message_id = message_id
            call.queued_at = time.time()
            call.progress_until = 0
            call.progress_playback = None
        call.reply, call.method = reply, method
        if call.line_id:
            if not call.first.is_set():
                call.submission = {**call.result(), "status": "answered"}
                call.first.set()
            call.clear_audio()
            call.state = "waiting"
            self.notify()
            # A waiting MCP tool owns this turn. Push only when no tool is receiving it.
            if not call.asking and call.line_id not in self.inbox.waiters:
                session = self.inbox.destination(call.line_id)
                if session:
                    task = asyncio.create_task(self._forward(session, call, message_id, replaces))
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
        else:
            self.finish(call, "answered")

    async def _forward(self, session, call, message_id, replaces):
        """One delivery per new turn, even if the person hangs up immediately."""
        if (
            call.message_id != message_id
            or self.inbox.destination(call.line_id) != session
            or self.inbox.delivered(message_id)
        ):
            return
        try:
            await self.harnesses.deliver(
                session,
                {
                    "number": call.number,
                    "message_id": message_id,
                    "method": call.method,
                    "text": call.reply,
                    "direct": True,
                    **({"replaces": replaces} if replaces else {}),
                },
            )
        except (OSError, RuntimeError, ValueError, TimeoutError):
            log.warning("Клиент не подтвердил доставку. Сообщение осталось на линии.")
            if (
                call.state == "waiting"
                and call.message_id == message_id
                and not self.inbox.delivered(message_id)
            ):
                call.delivery_failed = True
                self.respond(
                    call, "Не удалось связаться с чатом. Сообщение сохранено.", call.id, True
                )
        else:
            self.inbox.seen(message_id)

    def speak_progress(self, key, message_id, text):
        """Speak once without consuming the message, opening the mic or scheduling a callback."""
        route = self.inbox.owner(key)
        call = self.call
        if (
            not call
            or call.state != "waiting"
            or not message_id
            or call.message_id != message_id
            or call.line_id != route["id"]
        ):
            return {"status": "inactive"}
        if call.progress:
            return {"status": "already_sent"}
        call.progress = text
        self.inbox.seen(message_id)
        if self.speech:
            call.progress_task = asyncio.create_task(self._progress(call, message_id, text))
            self.tasks.add(call.progress_task)
            call.progress_task.add_done_callback(self.tasks.discard)
        self.notify()
        return {"status": "accepted"}

    async def _progress(self, call, message_id, text):
        sound = await self._render(
            text,
            line_id=call.line_id if call.device == "desk" else None,
            voice=self.voice_for(call.line_id),
        )
        if not sound or call.state != "waiting" or call.message_id != message_id:
            return
        call.progress_audio = sound
        call.progress_playback = "ready"
        if call.device == "desk" and self.desk:
            await self.desk.play_progress(call, sound)
        self.notify()

    def request_callback(self, call_id, message_id, device="web"):
        call = self.require(call_id, {"waiting"}, device)
        if not message_id or call.message_id != message_id:
            raise Conflict("Ответ уже поступил или разговор продолжился.")
        now = time.time()
        self.callbacks = {mid: end for mid, end in self.callbacks.items() if end > now}
        self.callbacks[message_id] = now + CALLBACK_WINDOW
        self.finish(call)

    def _callback(self, key, message_id, response, end_call):
        until = self.callbacks.pop(message_id, 0)
        if not response or until <= time.time() or (self.call and not self.call.done.is_set()):
            return False
        route = self.inbox.owner(key)
        self.start(
            question=response,
            agent=route["label"],
            number=route["number"],
            source="callback",
            line_id=route["id"],
            response_id=message_id,
            timeout=35,
            end_call=end_call,
        )
        return True

    def acknowledge(self, key, message_id, response=None, end_call=False):
        created = self.inbox.acknowledge(key, message_id, response, end_call)
        call = self.call
        live = bool(created and call and call.message_id == message_id and call.state == "waiting")
        if live and response:
            call.reply = call.method = None
            self.respond(call, response, message_id, end_call)
        elif live and call.voice_window:
            # An acknowledgement without speech normally hangs up. Give the
            # caller the same chance to finish as for a spoken goodbye.
            call.state = "preparing"
            call.clear_audio()
            call.speaking = asyncio.create_task(self._close_after_pause(call))
            self.tasks.add(call.speaking)
            call.speaking.add_done_callback(self.tasks.discard)
            self.notify()
        elif live:
            self.finish(call, "received")
        callback = created and not live and self._callback(key, message_id, response, end_call)
        return {
            "status": "acknowledged",
            "message_id": message_id,
            "live": live,
            "already_acknowledged": not created,
            **({"callback": True} if callback else {}),
        }

    async def _close_after_pause(self, call):
        await call.voice_window.before_speaking()
        self.finish(call, "received")

    async def answer_and_wait(self, key, message_id, response, end_call, listen_seconds):
        """Reply and keep the same MCP request open for one more turn."""
        ack = self.acknowledge(key, message_id, response, end_call)
        if (
            not listen_seconds
            or not response
            or end_call
            or not (ack["live"] or ack.get("callback"))
        ):
            return ack
        call = self.call
        if call.line_id in self.inbox.waiters:
            return {**ack, "next": {"status": "already_listening"}}
        next_msg = asyncio.create_task(self.inbox.receive(key, listen_seconds))
        ended = asyncio.create_task(call.done.wait())
        try:
            await asyncio.wait({next_msg, ended}, return_when=asyncio.FIRST_COMPLETED)
            if next_msg.done():
                item = next_msg.result()
                # Strip only redundant context. An earlier, queued answer
                # might belong to a different prompt on this same line.
                if not item.get("question") or item["question"] == response:
                    item.pop("question", None)
            else:
                item = {"status": "hung_up"}
            return {**ack, "next": item}
        finally:
            next_msg.cancel()
            ended.cancel()
            await asyncio.gather(next_msg, ended, return_exceptions=True)

    def respond(self, call, text, message_id=None, end_call=False):
        call.state = "preparing"
        call.response_id = message_id
        call.end_call = end_call
        call.turn += 1
        call.question = text
        call.clear_audio()
        call.speaking = asyncio.create_task(self._continue(call))
        self.tasks.add(call.speaking)
        call.speaking.add_done_callback(self.tasks.discard)
        self.notify()

    async def _continue(self, call):
        if (
            call.line_id
            and not call.dialogue
            and await self._stream_reply(
                call, call.question, self.voice_for(call.line_id), call.line_id
            )
        ):
            return
        await self._prepare(call)
        await self._wait_for_silence(call)
        self._play_ready(call)

    async def _stream_reply(self, call, text, voice, route, commit=None):
        if not (
            call.device == "desk"
            and self.desk
            and isinstance(self.speech, Speech)
            and self.speech.streams_for(voice)
        ):
            return False
        started = False
        try:
            async with aclosing(self.speech.stream(text, line_id=route, voice=voice)) as blocks:
                first = await anext(blocks, None)
                if not first:
                    return False
                await self._wait_for_silence(call)
                if call.done.is_set() or call.speaking is not asyncio.current_task():
                    return True
                if commit:
                    commit()
                call.state = "connected"
                started = True
                self.notify()
                await self.desk.play_stream(call, first, blocks)
                return True
        except RouteError:
            raise
        except SPEECH_ERRORS:
            if started:
                # Never replay an already audible answer. Only agents have an inbox.
                log.warning("Playback interrupted during synthesis")
                if call.speaking is asyncio.current_task():
                    self.finish(call, "hung_up" if call.dialogue else "queued")
                return True
            log.warning("Could not start stream, preparing full audio")
            return False

    async def _wait_for_silence(self, call):
        # Prepare the answer concurrently, but don't cut off an already playing sentence.
        remaining = call.progress_until - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(remaining)
        if call.voice_window:
            await call.voice_window.before_speaking()
            call.voice_window = None

    def _play_ready(self, call):
        call.state = "connected"
        self._closing_timer(call)
        if call.device == "desk" and self.desk:
            self.desk.play_turn(call)
        self.notify()

    def shown(self, call_id, response_id, device="web"):
        call = self.require(call_id, {"connected", "transcribing", "waiting"}, device)
        if not response_id or call.response_id != response_id:
            raise Conflict("Ответ относится к другой реплике.")
        if call.source == "check":
            self.finish(call, "answered")
            return
        if call.dialogue:
            self.finish(call, "received")
            return
        if call.pairing or call.delivery_failed:
            self.finish(call, "queued" if call.delivery_failed else "received")
            return
        self.inbox.mark_shown(response_id)
        call.response_id = None
        if call.end_call:
            self.finish(call, "received")
        else:
            self.notify()

    def finish(self, call, state=None):
        if call.done.is_set():
            return
        self.stop_ring(call)
        if call.timer:
            call.timer.cancel()
        call.ended = time.time()
        if call.desk_id and not call.picked and self.desk:
            self.desk.cancel_incoming(call)
        call.voice_window = None
        if call.dialogue:
            call.dialogue.history.clear()
            call.dialogue = None
            call.question = ""
        call.clear_audio()
        call.done.set()
        call.first.set()
        if call.task is not asyncio.current_task():
            call.task.cancel()
        if call.speaking and call.speaking is not asyncio.current_task():
            call.speaking.cancel()
        if call.state == "waiting":
            state = "queued" if state != "received" else "received"
        call.state = state or ("hung_up" if call.picked else "declined")
        self.notify()
        # Keep the result just long enough for reconnecting browser clients.
        self.retire = asyncio.get_running_loop().call_later(30, self.clear)

    def clear(self):
        self.call = None
        self.notify()

    async def shutdown(self):
        if self.call:
            self.finish(self.call, "cancelled")
        if self.retire:
            self.retire.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if isinstance(self.speech, Speech):
            await asyncio.to_thread(self.speech.close)
        self.inbox.close()

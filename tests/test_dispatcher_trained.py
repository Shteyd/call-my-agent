"""Installed dispatcher voices, explicit PCM relay and independent agent routes."""

import asyncio
import io
import tempfile
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx2

from call_my_agent.dispatcher import Dispatcher, Profile
from call_my_agent.inbox import Inbox, RouteError
from call_my_agent.line import Call
from call_my_agent.llm import Completion
from call_my_agent.server import create_app
from call_my_agent.speech import Speech
from call_my_agent.speech.personal import PERSONAL, LineVoice
from tests.voice_fixtures import local_presets


class TrainedDispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(temp)
        self.enterContext(local_presets())
        self.enterContext(patch.object(Speech, "available", return_value=True))
        self.enterContext(patch.object(Speech, "cached", return_value=True))
        self.speech = Speech(self.home, calls=False)
        self.speech.personal = LineVoice("Диктор", self.home / "private-adapter", {})
        self.speech.trained.update(
            {
                PERSONAL: self.speech.personal,
                "trained_second": LineVoice("Второй", self.home / "private-other", {}),
            }
        )
        self.speech.prepare_engine = Mock()
        self.speech._request = Mock(return_value=b"RIFF")
        app = create_app(self.speech)
        self.line = app.state.line
        self.addAsyncCleanup(self.line.shutdown)
        self.service = self.line.dispatcher
        self.http = await self.enterAsyncContext(
            httpx2.AsyncClient(base_url="http://127.0.0.1", transport=httpx2.ASGITransport(app=app))
        )
        self.key = self.line.inbox.register("Дизайн", "8")["line_key"]
        self.line.inbox.attach("test-chat", self.key)
        self.route = self.line.inbox.by_number("8")["id"]

    async def post(self, path, **body):
        admin = (await self.http.get("/api/admin")).json()
        return await self.http.post(
            "/api/" + path,
            json=body,
            headers={"X-Call-My-Agent": path.split("/")[0], "X-CMA-Config": admin["config"]},
        )

    async def test_private_voice_in_both_pickers_strict_preview_and_profile(self):
        for path in ("admin", "dispatcher", "voices"):
            response = await self.http.get("/api/" + path)
            self.assertNotIn("private-adapter", response.text)
            self.assertNotIn("private-other", response.text)
            voices = {r["id"]: r for r in response.json()["voices"]}
            for v in (PERSONAL, "trained_second"):
                self.assertTrue(voices[v]["dispatcher"] and voices[v]["trained"])
                self.assertEqual(voices[v]["engine"], PERSONAL)
                self.assertFalse(voices[v].get("sample"))
                self.assertEqual(voices[v]["uses_pc"], v == PERSONAL)
        self.speech._request.assert_not_called()
        original = self.service.profile
        for path in ("admin/preview", "dispatcher/audio"):
            r = await self.post(path, voice=PERSONAL, text="Привет!")
            self.assertEqual(r.content, b"RIFF")
            self.speech._request.assert_called_with(
                "speak", voice=PERSONAL, speed=1.0, text="Привет!", strict=True
            )
        self.assertEqual(self.service.profile, original)
        r = await self.post(
            "dispatcher/profile", name="Захар", voice="trained_second", enabled=True
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.service.profile.engine, PERSONAL)
        self.assertEqual(self.speech._request.call_args.kwargs["voice"], "trained_second")
        self.assertEqual(self.speech.voice_id, "piper")
        self.assertIsNone(self.line.call)

    async def test_only_installed_adapters_no_model_substitution(self):
        for data in [
            {"voice": "trained_missing"},
            {"voice": "trained_../bad"},
            {"voice": PERSONAL, "voice_model": "qwen"},
            {"voice": PERSONAL, "voice_model": "fish-s2-pro"},
            {"voice": "mia", "voice_model": PERSONAL},
            {"voice": PERSONAL, "gender": []},
            {"voice": PERSONAL, "tts_line": "not-an-id"},
            {"voice": PERSONAL, "tts_line": self.route},
            {"voice": "trained_second", "tts_line": self.route},
            {"voice": "mia", "tts_line": self.route},
        ]:
            with self.subTest(data=data):
                r = await self.post("admin/preview", **data, text="Проверка")
                self.assertEqual(r.status_code, 400)
        with self.assertRaises(ValueError):
            self.speech.synthesize_as("Тест", "trained_missing")
        with self.assertRaises(ValueError):
            self.speech.synthesize_as("Тест", PERSONAL, "qwen")
        self.speech._request.assert_not_called()

    async def test_restored_without_voice_keeps_selection_but_uses_fallback(self):
        db = self.home / "settings"
        first = Inbox(db)
        Dispatcher(first).save(Profile(voice=PERSONAL, enabled=True))
        first.close()
        app = create_app(Speech(self.home, calls=False), inbox=Inbox(db))
        other = app.state.line
        self.addAsyncCleanup(other.shutdown)
        self.assertEqual(other.dispatcher.profile.voice, PERSONAL)
        self.assertEqual(other.dispatcher.profile.engine, PERSONAL)
        other.speech._request = Mock(return_value=b"RIFF")
        with self.assertLogs("call_my_agent.line", level="WARNING"):
            self.assertEqual(await other._render("Слушаю", other.dispatcher.begin()), b"RIFF")
        self.assertEqual(other.speech._request.call_args.kwargs["voice"], "piper")
        self.assertEqual(other.dispatcher.profile.voice, PERSONAL)
        with self.assertRaises(RouteError):
            other.dispatcher.parse_profile({"voice": PERSONAL}, other.speech, {})

    async def test_forms_and_local_notes(self):
        profile = Profile(name="Диктор", voice=PERSONAL, gender="male")
        self.service.save(profile)
        dialogue = self.service.begin()
        self.assertEqual((await dialogue.plan("Повтори привет")).text, "Я услышал. привет")
        note = await dialogue.plan("Диктор, запомни, что люблю чай.")
        self.assertEqual(note.text, "Запомнил.")
        dialogue.accept("тест", note)
        self.assertEqual((await dialogue.plan("забудь про чай")).text, "Забыл.")
        self.service.provider.answer = AsyncMock(return_value=Completion("Да"))
        await dialogue.plan("Как дела?")
        policy = self.service.provider.answer.await_args.args[0][0]["content"]
        self.assertIn("в мужском роде", policy)
        self.assertNotIn("от женского лица", policy)
        self.assertNotIn(self.route, policy)
        self.service.save(replace(profile, gender="auto"))
        self.assertEqual(
            (await self.service.begin().plan("Повтори привет")).text, "Повторяю. привет"
        )

    async def test_relay_explicit_only_pinned_to_route_and_no_chat_delivery(self):
        self.speech.stream_wav = AsyncMock(return_value=b"RIFFpc")
        with patch("call_my_agent.speech.relay.active", return_value=True):
            r = await self.post("admin/preview", voice=PERSONAL, text="Моя фраза")
            self.assertEqual(r.content, b"RIFF")
            self.speech.stream_wav.assert_not_awaited()
            r = await self.post(
                "admin/dispatcher", voice=PERSONAL, enabled=True, gender="male", tts_line=self.route
            )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(self.service.profile.tts_line, self.route)
            self.assertEqual(self.line.preferences["voice"], "piper")
            self.speech.stream_wav.assert_awaited_once_with(
                self.service.profile.greeting, self.route, PERSONAL
            )
            self.line.inbox.move("8", "3", self.route)
            self.assertEqual(await self.line._render("Проверяю", self.service.begin()), b"RIFFpc")
            self.assertEqual(self.speech.stream_wav.await_args.args[1], self.route)
            self.assertIsNone(self.line.inbox.peek(self.route))
            self.speech.speed = 1.15
            self.assertEqual(await self.line._render("Медленно", self.service.begin()), b"RIFF")
            self.speech.speed = 1.0
            self.line.inbox.admin("3", "release")
            new = self.line.inbox.register("Новая линия", "3")
            self.line.inbox.attach("other-chat", new["line_key"])
            self.assertEqual(await self.line._render("Слушаю", self.service.begin()), b"RIFF")
            self.assertEqual(self.speech.stream_wav.await_count, 2)
            res = await self.post("admin/dispatcher", voice="mia", voice_model="qwen")
            self.assertEqual(res.status_code, 200)
            self.assertFalse(self.service.profile.tts_line)

    async def test_stream_wav_preserves_every_frame(self):
        async def blocks(*args, **kwargs):
            yield b"\x01\x02" * 1234
            yield b"\x03\x04" * 40

        self.speech.stream = blocks
        wav = await self.speech.stream_wav("Проверяю", self.route, PERSONAL)
        with wave.open(io.BytesIO(wav)) as f:
            self.assertEqual((f.getframerate(), f.getsampwidth(), f.getnchannels()), (16000, 2, 1))
            self.assertEqual(f.readframes(f.getnframes()), b"\x01\x02" * 1234 + b"\x03\x04" * 40)

    async def test_conditional_hangup_through_paired_voice_waits_for_playout(self):
        self.service.save(
            Profile(name="Диктор", voice=PERSONAL, enabled=True, gender="male", tts_line=self.route)
        )
        self.service.provider.answer = AsyncMock()
        self.line.desk = Mock(play_stream=AsyncMock())
        call = self.line.call = Call(
            "Слушаю",
            "Диктор",
            "0",
            "dispatcher",
            None,
            dialogue=self.service.begin(),
            device="desk",
            state="connected",
        )
        call.task = asyncio.create_task(call.done.wait())
        spoken = []

        async def paired_audio(cache, route, text):
            self.assertEqual(route, self.route)
            spoken.append(text)
            yield b"\x01\x02" * 320

        with (
            patch("call_my_agent.speech.relay.active", return_value=True),
            patch("call_my_agent.speech.relay.pcm", paired_audio),
        ):
            for text in ("Диктор, ты умеешь завершать вызов?", "Если да, заверши вызов."):
                self.line.reply(call.id, text, "voice", "desk")
                await call.speaking
                self.assertFalse(call.done.is_set())
                self.assertIsNone(call.line_id)
        self.assertIn("могу", spoken[0])
        self.assertEqual(spoken[1], "До связи!")
        self.assertTrue(call.end_call)
        self.assertEqual(call.turn, 2)
        self.assertEqual(self.line.desk.play_stream.await_count, 2)
        self.service.provider.answer.assert_not_awaited()
        self.assertIsNone(self.line.inbox.peek(self.route))
        self.line.shown(call.id, call.id, device="desk")
        self.assertEqual(call.state, "received")

    async def test_continuation_cancels_draft_before_first_pcm(self):
        self.service.save(Profile(voice=PERSONAL, enabled=True, gender="male"))
        self.line.desk = Mock()
        self.line.desk.play_stream = AsyncMock()
        started = asyncio.Event()

        async def blocks(text, **kwargs):
            started.set()
            self.assertEqual(kwargs["voice"], PERSONAL)
            self.assertIsNone(kwargs["line_id"])
            yield b"\x11\x22" * 100

        self.speech.stream = blocks
        call = self.line.call = Call(
            "Слушаю",
            "Тест",
            "0",
            "dispatcher",
            None,
            dialogue=self.service.begin(),
            device="desk",
            state="connected",
        )
        call.task = asyncio.create_task(call.done.wait())
        self.line.reply(call.id, "Запомни, что люблю чай", "voice", "desk", listen_for_more=True)
        await asyncio.wait_for(started.wait(), 1)
        self.assertFalse(self.service.notes())
        self.line.extend_voice(call, "Нет, не запоминай.")
        async with asyncio.timeout(2):
            while not call.voice_window.remaining:
                await asyncio.sleep(0.001)
            call.voice_window.observe(Mock(started=False, loud=False), 32000)
            await call.speaking
        self.assertFalse(self.service.notes())
        self.assertEqual(call.state, "connected")
        self.assertIsNone(call.line_id)
        self.line.desk.play_stream.assert_awaited_once()
        self.line.reply(call.id, "До связи", "voice", "desk")
        await call.speaking
        self.assertTrue(call.end_call)
        self.assertEqual(call.response_id, call.id)
        self.assertEqual(self.line.desk.play_stream.await_count, 2)
        self.line.shown(call.id, call.id, device="desk")
        self.assertEqual(call.state, "received")

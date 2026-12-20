"""Explicit opt-in, privacy, route stability, real phone paths and worker isolation."""

import asyncio
import base64
import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx2

from call_my_agent.dispatcher import Profile
from call_my_agent.inbox import Inbox, RouteError
from call_my_agent.line import Call
from call_my_agent.server import create_app
from call_my_agent.speech import Speech
from call_my_agent.speech.engine import Engine
from call_my_agent.speech.library import SavedVoice
from call_my_agent.speech.personal import PERSONAL, LineVoice

AUDIO = b"\x02\x13\x95\xf1" * 36_000
SAMPLE = {
    "pcm": base64.b64encode(AUDIO).decode(),
    "name": "Артём",
    "engine": "fish-s2-pro",
    "style": "cheerful",
    "transcript": "Слова из личной записи",
}


class LibraryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Speech, "available", return_value=True))
        self.enterContext(patch.object(Speech, "cached", return_value=True))
        await self.start()
        self.line.inbox.register("Дизайн", "8")
        self.route = self.line.inbox.by_number("8")["id"]

    async def start(self):
        self.speech = Speech(self.home, calls=False)
        self.speech._request = Mock(return_value=b"RIFF")
        self.speech.prepare_engine = Mock()
        self.app = create_app(self.speech, inbox=Inbox(self.home / "temp.db"))
        self.line = self.app.state.line
        self.addAsyncCleanup(self.line.shutdown)
        self.http = await self.enterAsyncContext(
            httpx2.AsyncClient(
                base_url="http://127.0.0.1", transport=httpx2.ASGITransport(app=self.app)
            )
        )

    async def post(self, action, body, status=200, base="voices"):
        response = await self.http.post(
            f"/api/{base}/{action}", headers={"X-Call-My-Agent": base}, json=body
        )
        self.assertEqual(response.status_code, status)
        return response

    async def save(self):
        saved = (await self.post("save", SAMPLE)).json()
        key = saved["new_voice"]
        self.assertIn(key, self.line.voices)
        self.assertEqual(saved["default"], "piper")
        self.assertEqual(saved["dispatcher"], "F5")
        self.assertFalse(saved["overrides"])
        return key

    async def test_voice_metadata_is_safe_and_comparison_has_no_side_effects(self):
        key = await self.save()
        for path in ("voices", "state", "dispatcher", "studio"):
            result = await self.http.get("/api/" + path)
            self.assertNotIn(SAMPLE["pcm"][:40], result.text)
            self.assertNotIn(SAMPLE["transcript"], result.text)
            self.assertNotIn("temp.db", result.text)
        self.speech._request.assert_not_called()
        preview = await self.http.post(
            "/api/preview", json={"voice": key, "text": "Тест", "speed": 1.1}
        )
        self.assertEqual(preview.content, b"RIFF")
        self.speech._request.assert_called_once_with(
            "reference",
            AUDIO,
            engine="fish-s2-pro",
            text="[cheerful] Тест",
            voice="custom",
            transcript=SAMPLE["transcript"],
            tempo=1.1,
        )
        self.assertEqual(self.speech.voice_id, "piper")
        self.assertIsNone(self.line.call)
        await self.post("rename", {"voice": key, "name": "Артём 2"})
        self.assertEqual(self.line.voices[key], "Артём 2")
        await self.post("rename", {"voice": key, "name": "мия"}, 400)
        await self.post("remove", {"voice": key})
        self.assertNotIn(key, self.speech.saved)
        self.assertNotIn(key, self.line.voices)

    async def test_persistent_identity_survives_swap_and_reuse_is_clean(self):
        key = await self.save()
        await self.post("assign", {"line_id": self.route, "voice": key})
        await self.post("remove", {"voice": key}, 400)
        self.line.inbox.register("Операции", "4")
        self.line.inbox.move("8", "4")
        self.assertEqual(self.line.voice_for(self.line.inbox.by_number("8")["id"]), "piper")
        await self.line.shutdown()
        await self.start()
        self.assertEqual(self.line.voice_for(self.line.inbox.by_number("4")["id"]), key)
        self.assertEqual(self.speech.saved[key].pcm, AUDIO)
        await self.post("assign", {"line_id": self.route, "voice": ""})
        self.assertEqual(self.line.voice_for(self.route), "piper")
        await self.post("assign", {"line_id": self.route, "voice": key})
        self.line.inbox.admin("4", "release")
        self.line.inbox.register("Другой проект", "4")
        self.assertFalse(self.line.library.overrides())
        self.assertEqual(self.line.voice_for(self.line.inbox.by_number("4")["id"]), "piper")
        await self.post("assign", {"line_id": self.route, "voice": key}, 400)
        await self.post("remove", {"voice": key})

    async def test_saved_default_and_dispatcher_pin_independently(self):
        key = await self.save()
        self.line.settings("piper", 1.1, 1.6, False)
        await self.post("assign", {"voice": key})
        self.assertEqual(
            self.line.preferences, {"voice": key, "speed": 1.1, "pause": 1.6, "adaptive": False}
        )
        await self.post("remove", {"voice": key}, 400)
        await self.post("assign", {"voice": "piper"})
        await self.post("profile", {"voice": key, "voice_model": "qwen"}, 400, base="dispatcher")
        await self.post("profile", {"voice": key, "enabled": True}, base="dispatcher")
        await self.post("remove", {"voice": key}, 400)
        await self.line.shutdown()
        await self.start()
        self.assertEqual(self.line.dispatcher.profile.engine, "fish-s2-pro")
        self.assertEqual(self.line.dispatcher.profile.voice, key)
        self.assertEqual(self.line.voice_for(self.route), "piper")
        await self.line._render("Тест", self.line.dispatcher.begin())
        self.assertEqual(self.speech._request.call_args.kwargs["text"], "[cheerful] Тест")
        self.assertEqual(self.speech._request.call_args.args[1], AUDIO)
        await self.post("profile", {"voice": "F1"}, base="dispatcher")
        await self.post("remove", {"voice": key})

    async def test_list_reports_each_relay_separately_without_opening_it(self):
        self.line.inbox.register("Тест", "1")
        other = self.line.inbox.by_number("1")["id"]

        def attached(cache, line, *, listen=False):
            self.assertEqual(cache, self.speech.cache)
            return line == (other if listen else self.route)

        with (
            patch("call_my_agent.speech.relay.active", side_effect=attached),
            patch("call_my_agent.speech.relay.prewarm") as warm,
        ):
            data = (await self.http.get("/api/voices")).json()
            actual = {
                row["number"]: (row["pc_voice"], row["pc_recognition"]) for row in data["lines"]
            }
            self.assertEqual(actual, {"8": (True, False), "1": (False, True)})
            warm.assert_not_called()
            self.speech._request.assert_not_called()

    async def test_bad_inputs_active_call_and_foreign_requests(self):
        for change in (
            {"name": "  "},
            {"pcm": "!?"},
            {"engine": "personal"},
            {"path": "not-a-file"},
            {"transcript": []},
            {"style": "bad"},
            {"style": 12},
            {"name": "Вера"},
            {"engine": []},
            {"engine": "qwen"},
            {"pcm": base64.b64encode(bytes(len(AUDIO))).decode()},
        ):
            await self.post("save", SAMPLE | change, 400)
        self.assertFalse(self.line.library.saved)
        self.assertEqual((await self.http.post("/api/voices/save", json=SAMPLE)).status_code, 403)
        self.assertEqual(
            (
                await self.http.post(
                    "/api/voices/save",
                    json=SAMPLE,
                    headers={"X-Call-My-Agent": "voices", "origin": "https://example.org"},
                )
            ).status_code,
            403,
        )
        key = await self.save()
        await self.post("save", SAMPLE | {"name": "АРТЁМ"}, 400)
        self.line.call = Call("Тест", "Сессия", "8", "inbox", None, state="connected")
        await self.post("remove", {"voice": key}, 409)
        await self.post("assign", {"voice": key}, 409)
        self.assertEqual(
            (await self.http.post("/api/preview", json={"voice": key})).status_code, 409
        )
        self.line.call = None
        self.speech._request.assert_not_called()

    async def test_destination_voice_used_for_first_phrase_web_and_transfer(self):
        key = await self.save()
        await self.post("assign", {"line_id": self.route, "voice": key})
        web = self.line.dial("8")
        await web.task
        self.assertEqual(self.line.snapshot()["active_voice"], key)
        self.assertEqual(self.speech._request.call_args.args[1], AUDIO)
        self.line.finish(web)
        self.line.desk = Mock(ring=AsyncMock())
        self.line.dispatcher.save(Profile(enabled=True))
        with patch("call_my_agent.line.DESK_PICKUP_SECONDS", 0):
            call = self.line.dial("0", desk_id="test")
            await call.task
            self.assertEqual(self.line.snapshot()["active_voice"], "F5")
            self.line.pickup(call.id, "desk")
            self.line.reply(call.id, "Переключи на линию 8", "voice", "desk")
            await call.speaking
        self.assertEqual(call.line_id, self.route)
        self.assertEqual(self.line.snapshot()["active_voice"], key)
        inputs = [
            args for args in self.speech._request.call_args_list if args.args[0] == "reference"
        ]
        self.assertGreaterEqual(len(inputs), 2)
        self.assertEqual(inputs[-1].args[1], AUDIO)
        self.assertIn("8", inputs[-1].kwargs["text"])

    async def test_unavailable_dispatcher_voice_keeps_real_call_usable_and_preview_strict(self):
        self.line.dispatcher.save(Profile(enabled=True, voice="mia"))
        self.speech.synthesize_as = Mock(side_effect=RuntimeError("Unavailable"))
        with self.assertLogs("call_my_agent.line", level="WARNING"):
            audio = await self.line._render("До связи!", self.line.dispatcher.begin())
        self.assertEqual(audio, b"RIFF")
        self.speech._request.assert_called_once_with(
            "speak", text="До связи!", voice="piper", speed=1.0
        )
        self.assertEqual(self.line.dispatcher.profile.voice, "mia")
        await self.post("preview", {"voice": "mia"}, 400, base="dispatcher")
        self.speech._request.assert_called_once()

    async def test_inflight_activation_revalidates_deleted_clip(self):
        key = await self.save()
        ready, release = threading.Event(), threading.Event()

        def prepare(*_):
            ready.set()
            release.wait(3)

        self.speech.prepare_voice = prepare
        work = asyncio.create_task(self.post("assign", {"voice": key}, 400))
        try:
            self.assertTrue(await asyncio.to_thread(ready.wait, 2))
            await self.post("remove", {"voice": key})
        finally:
            release.set()
        await work
        self.assertEqual(self.line.voice_for(self.route), "piper")

    async def test_saved_fish_uses_local_stream_once_per_reply_even_when_paired(self):
        key = await self.save()
        self.speech._request.side_effect = [b"aa", b"bb", b""]
        with patch("call_my_agent.speech.service.relay.active", return_value=True):
            self.assertFalse(self.speech.relayed(self.route, key))
            self.assertTrue(self.speech.streams_for(key))
            blocks = [b async for b in self.speech.stream("Привет!", line_id=self.route, voice=key)]
        self.assertEqual(blocks, [b"aa", b"bb"])
        first, *rest = self.speech._request.call_args_list
        self.assertEqual(first.kwargs["audio"], AUDIO)
        self.assertEqual(first.kwargs["sentences"], ["[cheerful] Привет!"])
        self.assertTrue(all("audio" not in r.kwargs for r in rest))
        self.speech.speed = 1.15
        self.assertFalse(self.speech.streams_for(key))

    def test_independent_installed_adapters_are_isolated(self):
        root = self.home / "line-voice" / "installed"
        for slug in ("a", "b", "broken", "not valid"):
            path = root / slug
            path.mkdir(parents=True)
            payload = slug.encode()
            (path / "voice.safetensors").write_bytes(payload)
            (path / "profile.json").write_text(
                json.dumps(
                    {
                        "name": slug,
                        "sha256": hashlib.sha256(payload).hexdigest()
                        if slug != "broken"
                        else "0" * 64,
                    }
                )
            )
        profiles = LineVoice.installed(self.home)
        self.assertEqual(set(profiles), {"trained_a", "trained_b"})
        with self.assertRaises(ValueError):
            LineVoice.read(self.home, "trained_../other")
        self.speech.trained = profiles
        self.speech.set_saved({})
        self.assertEqual(self.speech.engine_for("trained_b"), PERSONAL)
        self.assertFalse(self.speech.relayed(self.route, "trained_a"))
        with self.assertRaises(RouteError):
            Profile.parse({"voice": "trained_a"})

        class TestAdapter:
            mlx_extra = None

            def __init__(self, cache, profile):
                self.profile_id = profile

        engine = Engine(self.home)
        engine.select_backend(TestAdapter, profile="trained_a")
        first = engine.backend
        engine.select_backend(TestAdapter, profile="trained_a")
        self.assertIs(engine.backend, first)
        engine.select_backend(TestAdapter, profile="trained_b")
        self.assertIsNot(engine.backend, first)

    def test_optional_transcript_only_for_voice_only_models(self):
        with self.assertRaises(RouteError):
            SavedVoice.parse(SAMPLE | {"transcript": ""})
        self.assertFalse(
            SavedVoice.parse(
                SAMPLE | {"engine": "voxcpm2", "transcript": "", "style": ""}
            ).transcript
        )

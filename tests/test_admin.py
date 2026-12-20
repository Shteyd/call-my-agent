"""The phone controls only see configuration and cannot displace a call or a newer edit."""

import asyncio
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import httpx2

from call_my_agent.dispatcher import Profile
from call_my_agent.line import Call
from call_my_agent.server import create_app
from call_my_agent.speech import Speech
from tests.voice_fixtures import local_presets


class AdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(local_presets())
        self.enterContext(patch.object(Speech, "available", return_value=True))
        self.enterContext(patch.object(Speech, "cached", return_value=True))
        speech = self.speech = Speech(home, calls=False)
        speech.prepare_voice = Mock()
        speech.prepare_engine = Mock()
        speech.synthesize_as = Mock(return_value=b"RIFF")
        app = create_app(speech)
        self.line = line = app.state.line
        self.addAsyncCleanup(line.shutdown)
        self.invite = line.inbox.register("Проект", "8", reserve=True)
        line.dispatcher.save(
            Profile(
                voice="mia",
                role="Скрытая роль",
                address="Обращение",
                glossary=[{"term": "MCP", "say": "эм си пи", "meaning": "закрытый термин"}],
            )
        )
        self.http = await self.enterAsyncContext(
            httpx2.AsyncClient(base_url="http://127.0.0.1", transport=httpx2.ASGITransport(app=app))
        )
        self.state = await self.read()
        self.headers = {"X-Call-My-Agent": "admin", "X-CMA-Config": self.state["config"]}

    async def read(self):
        response = await self.http.get("/api/admin")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        for value in (
            self.invite["code"],
            "Скрытая роль",
            "Обращение",
            "закрытый термин",
            "Секретный текст",
        ):
            self.assertNotIn(value, response.text)
        return response.json()

    async def post(self, path, body, status=200, **headers):
        resp = await self.http.post("/api/" + path, json=body, headers=self.headers | headers)
        self.assertEqual(resp.status_code, status, resp.text[:100])
        return resp

    async def test_read_only_while_in_call(self):
        self.assertEqual(self.line.last_browser, 0)
        self.line.call = Call(
            "Секретный текст", "Агент", "8", "inbox", None, state="connected", device="web"
        )
        try:
            state = await self.read()
            self.assertTrue(state["busy"])
            self.assertEqual(self.line.last_browser, 0)
            self.assertIsNone(self.line.call.timer)
            await self.post("lines/create", {"number": "2", "label": "Проект"}, 409)
            await self.post("admin/dispatcher", {"name": "Зоя"}, 409)
            await self.post("admin/preview", {"voice": "mia", "text": "Привет!"}, 409)
            await self.post("preferences", {"voice": "F1"}, 409)
            await self.post(
                "voices/assign",
                {"line_id": self.invite["id"], "voice": "F1"},
                409,
                **{"X-Call-My-Agent": "voices"},
            )
            self.assertIsNone(self.line.inbox.by_number("2"))
            self.speech.synthesize_as.assert_not_called()
            self.speech.prepare_voice.assert_not_called()
        finally:
            self.line.call = None

    async def test_preview_and_partial_save(self):
        original = self.line.dispatcher.profile
        resp = await self.post("admin/preview", {"voice": "sofi", "text": "Привет, MCP!"})
        self.assertEqual(resp.content, b"RIFF")
        self.speech.synthesize_as.assert_called_once_with("Привет, эм си пи!", "sofi", "qwen")
        self.assertEqual(self.line.dispatcher.profile, original)
        self.assertIsNone(self.line.call)
        await self.post("admin/dispatcher", {"role": "Смена роли"}, 400)
        await self.post("admin/dispatcher", {"name": "Зоя", "search": False})
        self.assertEqual(self.line.dispatcher.profile, replace(original, name="Зоя", search=False))
        await self.post("admin/dispatcher", {"name": "Катя"}, 409)
        await self.read()

    async def test_origin_and_asset_rules(self):
        page = await self.http.get("/admin")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.text.count('id="device"'), 1)
        self.assertNotIn("<!-- desk-phone -->", page.text)
        self.assertEqual((await self.http.get("/device.html")).status_code, 404)
        for name in ("admin.js", "admin-api.js", "admin.css", "invite.js"):
            self.assertEqual((await self.http.get("/" + name)).status_code, 200)
        for h in (
            {"Origin": "http://example.org"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Host": "example.org"},
        ):
            self.assertEqual((await self.http.get("/api/admin", headers=h)).status_code, 403)
        self.assertEqual(
            (await self.http.post("/api/admin/dispatcher", json={"enabled": True})).status_code, 403
        )
        await self.post("admin/dispatcher", {"enabled": True}, 409, **{"X-CMA-Config": ""})
        self.speech.prepare_engine.assert_not_called()

    async def test_moving_a_button_invalidates_pending_edit(self):
        self.line.inbox.move("8", "7", self.invite["id"])
        self.line.inbox.register("Вторая", "8")
        await self.post(
            "lines/move", {"number": "8", "target": "1", "line_id": self.invite["id"]}, 409
        )
        self.assertEqual(self.line.inbox.by_number("8")["label"], "Вторая")
        self.assertIsNone(self.line.inbox.by_number("1"))

    async def test_recheck_after_awaiting_model(self):
        entered, done = threading.Event(), threading.Event()

        def block(*args):
            entered.set()
            done.wait(3)

        self.speech.prepare_voice.side_effect = block
        task = asyncio.create_task(
            self.post(
                "voices/assign",
                {"voice": "mia", "line_id": self.invite["id"]},
                409,
                **{"X-Call-My-Agent": "voices"},
            )
        )
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            self.line.inbox.claim(self.invite["code"])
        finally:
            done.set()
        await task
        self.assertFalse(self.line.library.overrides())

    async def test_only_current_route_and_delivery_status(self):
        self.line.inbox.waiters.add(self.invite["id"])
        try:
            next_state = await self.read()
            self.assertTrue(next_state["lines"][0]["waiting"])
            self.assertEqual(self.state["config"], next_state["config"])
        finally:
            self.line.inbox.waiters.remove(self.invite["id"])
        self.line.inbox.claim(self.invite["code"])
        self.assertNotEqual((await self.read())["config"], self.state["config"])

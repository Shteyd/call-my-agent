"""Direct phone pairing, delivery and failure paths. No calls to an actual chat."""

import asyncio
import json
import secrets
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx2

from call_my_agent.harnesses.orca import local_key
from call_my_agent.inbox import Inbox, RouteError, digest
from call_my_agent.line import Line
from call_my_agent.server import create_app

CHAT = f"orca_session_id:{uuid.uuid4()}"
SECOND = f"orca_session_id:{uuid.uuid4()}"
HEADERS = {"X-Call-My-Agent": "orca"}


class DirectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = Path(self.temp.name) / "db"
        self.box = Inbox(self.file)
        self.app = create_app(inbox=self.box)
        self.line = self.app.state.line
        self.addAsyncCleanup(self.line.shutdown)
        self.send = self.enterContext(
            patch("call_my_agent.harnesses.Orca.deliver", new_callable=AsyncMock)
        )
        self.key = secrets.token_urlsafe(32)
        self.client = await self.enterAsyncContext(
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=self.app), base_url="http://127.0.0.1:8765"
            )
        )
        self.body = {
            "action": "connect",
            "label": "Правки корзины",
            "intro": "Я чиню корзину.",
            "session": CHAT,
            "line_key": self.key,
        }

    async def api(self, code=200, headers=HEADERS, **overrides):
        r = await self.client.post("/api/orca", json={**self.body, **overrides}, headers=headers)
        self.assertEqual(r.status_code, code)
        self.assertNotIn(self.key, r.text)
        self.assertNotIn(CHAT, r.text)
        return r.json() if code != 403 else None

    async def ring(self, **overrides):
        task = asyncio.create_task(self.api(**overrides))
        async with asyncio.timeout(1):
            while not self.line.call or self.line.call.state != "ringing":
                if task.done():
                    self.fail(await task)
                await asyncio.sleep(0)
        call = self.line.call
        self.assertEqual(call.source, "pairing")
        self.line.pickup(call.id)
        return task, call

    async def choose(self, call, digit):
        self.line.reply(call.id, digit, "keypad")
        await call.speaking
        if call.end_call:
            self.line.shown(call.id, call.response_id)

    def register(self):
        self.box.select_button(CHAT, digest(self.key), "Задача", "5")

    async def test_pair_takes_one_digit_no_speech_and_no_secret(self):
        req, call = await self.ring()
        self.assertIn("Я чиню корзину", call.question)
        self.assertEqual(self.box.directory(), [])
        for x in (CHAT, self.key, digest(self.key)):
            self.assertNotIn(x, json.dumps(self.line.snapshot()))
        with self.assertRaises(RouteError):
            self.line.reply(call.id, "2", "voice")
        with self.assertRaises(RouteError):
            self.line.reply(call.id, "27", "keypad")
        await self.choose(call, "5")
        r = await req
        self.assertEqual((r["status"], r["number"]), ("connected", "5"))
        row = self.box.directory()[0]
        self.assertTrue(row["direct"])
        self.assertFalse(row["waiting"])
        self.assertEqual(row["pending"], 0)
        self.assertEqual((await self.api())["status"], "linked")
        self.assertEqual(self.line.call, call)
        self.send.assert_not_called()

    async def test_occupied_late_binding_and_cancel(self):
        req, call = await self.ring()
        self.box.register("Другая задача", "2")
        await self.choose(call, "2")
        self.assertFalse(call.end_call)
        self.assertIn("занята", call.question)
        self.assertEqual(self.box.by_number("2")["label"], "Другая задача")
        await self.choose(call, "0")
        self.assertEqual((await req)["status"], "cancelled")
        self.assertIsNone(self.box.session_line(CHAT, digest(self.key)))
        req, call = await self.ring()
        self.line.finish(call)
        self.assertEqual((await req)["status"], "hung_up")
        self.assertEqual(len(self.box.directory()), 1)
        req, call = await self.ring()
        req.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await req
        self.assertEqual(call.state, "cancelled")
        self.assertEqual(len(self.box.directory()), 1)

    async def test_busy_or_full_does_not_allocate(self):
        self.box.register("Первый", "1")
        call = self.line.dial("1")
        await call.task
        await self.api(409)
        self.line.finish(call)
        for i in range(2, 10):
            self.box.register(str(i), str(i))
        await self.api(400)
        self.assertEqual(len(self.box.directory()), 9)

    async def test_move_idempotence_persistence_and_release(self):
        self.register()
        other = self.box.register("Другая задача", "7")
        prev = self.box.owner(self.key)["id"]
        req, call = await self.ring(action="move")
        await self.choose(call, "7")
        await self.choose(call, "3")
        self.assertEqual((await req)["number"], "3")
        self.assertEqual(self.box.owner(other["line_key"])["number"], "7")
        self.assertEqual(self.box.by_number("3")["id"], prev)
        self.box.move("3", "7")
        await self.line.shutdown()
        line = Line(None, inbox=Inbox(self.file))
        self.addAsyncCleanup(line.shutdown)
        self.assertEqual(line.inbox.session_line(CHAT, digest(self.key))["number"], "7")
        self.assertIsNone(line.inbox.destination(line.inbox.by_number("3")["id"]))
        line.inbox.admin("7", "release")
        self.assertIsNone(line.inbox.destination(prev))
        line.inbox.register("Новый чат", "7")
        self.assertFalse(line.inbox.directory()[1]["direct"])

    async def test_attach_rejects_another_chat_and_rotating_revokes(self):
        self.key = self.box.register("Старая", "5")["line_key"]
        r = await self.api(action="attach", line_key=self.key)
        self.assertEqual(r["number"], "5")
        await self.api(400, action="attach", session=SECOND, line_key=self.key)
        await self.api(400, action="status", line_key=secrets.token_urlsafe(32))
        self.box.admin("5", "rotate")
        self.assertFalse(self.box.directory()[0]["direct"])

    async def test_local_cli_only(self):
        for extra in (
            {},
            {"Origin": "http://127.0.0.1:8765", **HEADERS},
            {"Sec-Fetch-Site": "same-origin", **HEADERS},
        ):
            await self.api(403, headers=extra)
        await self.api(400, session="garbage")
        await self.api(400, action="other")
        await self.api(400, label=" ")
        self.assertIsNone(self.line.call)

    async def test_real_time_routing_even_after_hangup_and_button_swap(self):
        self.register()
        self.box.select_button(SECOND, digest(secrets.token_urlsafe()), "Второй", "8")
        call = self.line.dial("5")
        await call.task
        self.assertEqual(call.question, "Линия 5. Говорите.")
        self.box.move("5", "8")
        self.line.reply(call.id, "Мой текст", "voice")
        self.line.finish(call)
        await asyncio.gather(*self.line.tasks)
        self.send.assert_awaited_once()
        chat, msg = self.send.await_args.args
        self.assertEqual(
            (chat, msg["message_id"], msg["text"]), (CHAT, call.message_id, "Мой текст")
        )
        self.assertNotIn(self.key, str(msg))
        self.assertTrue(self.box.delivered(call.message_id))
        await self.api(400, action="disconnect")
        self.line.acknowledge(self.key, call.message_id)
        self.assertEqual((await self.api(action="disconnect"))["status"], "disconnected")
        self.assertEqual((await self.api())["status"], "revoked")

    async def test_two_turns_and_no_double_delivery(self):
        self.register()
        call = self.line.dial("5")
        await call.task
        self.line.reply(call.id, "Начали", "voice")
        await asyncio.gather(*self.line.tasks)
        first = call.message_id
        self.line.acknowledge(self.key, first, "Продолжаем?")
        await call.speaking
        self.line.shown(call.id, first)
        self.line.reply(call.id, "1", "keypad")
        await asyncio.gather(*self.line.tasks)
        self.assertEqual(
            [args.args[1]["text"] for args in self.send.await_args_list], ["Начали", "1"]
        )
        self.assertNotEqual(call.message_id, first)
        self.line.acknowledge(self.key, call.message_id, "До связи!", True)
        await call.speaking
        self.line.shown(call.id, call.message_id)
        self.assertEqual(call.state, "received")
        self.assertEqual(self.box.directory()[0]["pending"], 0)

    async def test_mcp_owner_receives_without_duplicate_push(self):
        self.register()
        waiter = asyncio.create_task(self.box.receive(self.key, 2))
        call = self.line.dial("5")
        await call.task
        self.line.reply(call.id, "Клиент ждёт", "voice")
        self.assertEqual((await waiter)["text"], "Клиент ждёт")
        self.line.acknowledge(self.key, call.message_id)
        outbound = asyncio.create_task(self.line.ask("Куда?", "Агент", "0", 5, self.key))
        await asyncio.sleep(0)
        call = self.line.call
        await call.task
        self.line.pickup(call.id)
        self.line.reply(call.id, "Назад", "voice")
        self.assertEqual((await outbound)["reply"], "Назад")
        self.send.assert_not_called()

    async def test_caller_resumes_while_orca_is_answering_outbound_call(self):
        self.register()
        ask = asyncio.create_task(self.line.ask("Какой цвет?", "Агент", "0", 5, self.key))
        await asyncio.sleep(0)
        call = self.line.call
        await call.task
        self.line.pickup(call.id, "desk")
        self.line.reply(call.id, "Я выбрал.", "voice", "desk", listen_for_more=True)
        old = (await ask)["message_id"]
        self.line.acknowledge(self.key, old, "Прощаюсь.", True)
        goodbye = call.speaking
        await asyncio.sleep(0)
        self.assertEqual(call.state, "preparing")
        self.line.extend_voice(call, "Синий.")
        await asyncio.gather(*self.line.tasks, return_exceptions=True)
        self.assertTrue(goodbye.cancelled())
        self.assertFalse(call.end_call)
        self.assertIsNone(self.box.response(call.line_id))
        self.assertEqual(self.box.peek(call.line_id)["question"], "Какой цвет?")
        self.send.assert_awaited_once()
        chat, msg = self.send.await_args.args
        self.assertEqual((chat, msg["replaces"], msg["text"]), (CHAT, old, "Я выбрал. Синий."))
        self.assertEqual(msg["message_id"], call.message_id)
        self.assertNotEqual(msg["message_id"], old)
        self.assertFalse(self.line.acknowledge(self.key, old, "Устарело.")["live"])
        self.assertEqual(call.state, "waiting")

    async def test_failure_keeps_message_and_no_automatic_replay(self):
        self.register()
        self.send.side_effect = RuntimeError("refusal")
        call = self.line.dial("5")
        await call.task
        with self.assertLogs("call_my_agent.line", level="WARNING"):
            self.line.reply(call.id, "Не потеряй", "voice")
            await asyncio.gather(*self.line.tasks)
        await call.speaking
        self.assertTrue(call.delivery_failed)
        self.line.shown(call.id, call.response_id)
        self.assertEqual(call.state, "queued")
        self.assertFalse(self.box.delivered(call.message_id))
        self.assertEqual((await self.box.receive(self.key))["text"], "Не потеряй")
        self.send.assert_awaited_once()

    def test_private_key_is_unique_and_never_overwritten(self):
        path = Path(self.temp.name) / "key"
        key = local_key(path)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(local_key(path), key)
        with self.assertRaises(ValueError):
            local_key(path, "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
        self.assertEqual(local_key(path), key)
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            local_key(path)

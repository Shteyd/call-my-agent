"""Session identity, long calls, the pairing code and the durable mailbox."""

import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx2

from call_my_agent.inbox import PAIRING_SECONDS, DatabaseInUse, Inbox, RouteError
from call_my_agent.line import Conflict, Line
from call_my_agent.server import create_app
from call_my_agent.turn import Turn, merge


class DatabaseOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, CMA_DATA_DIR=str(self.folder)))

    def test_conflicts_precede_sqlite_open_and_clean_stops_allow_switching(self):
        for docker in (False, True):
            with closing(Inbox.open_local(docker=docker)) as box:
                with patch("sqlite3.connect") as open_db:
                    for duplicate in (True, False):
                        with self.assertRaises(DatabaseInUse):
                            Inbox.open_local(docker=duplicate)
                    open_db.assert_not_called()
                box.save_preferences("piper", 1, 1.3)
            with closing(Inbox.open_local(docker=not docker)) as other:
                self.assertEqual(other.preferences("piper")["pause"], 1.3)
            self.assertFalse((self.folder / ".phone.active").exists())

    def test_interrupted_owner_reclaims_only_its_own_lock(self):
        own = self.folder / ".docker.lock"
        own.touch()
        os.link(own, self.folder / ".phone.active")
        with self.assertRaises(DatabaseInUse):
            Inbox.open_local(docker=False)
        with closing(Inbox.open_local(docker=True)) as recovered:
            self.assertEqual(recovered.directory(), [])
        self.assertFalse((self.folder / ".phone.active").exists())

    def test_open_failure_releases_ownership(self):
        with (
            patch("sqlite3.connect", side_effect=sqlite3.OperationalError),
            self.assertRaises(sqlite3.OperationalError),
        ):
            Inbox.open_local(docker=False)
        self.assertFalse((self.folder / ".phone.active").exists())


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite"
        self.open()

    def open(self):
        self.inbox = Inbox(self.path)
        self.line = Line(None, inbox=self.inbox)
        self.addAsyncCleanup(self.line.shutdown)

    async def talk(self, number="5", words="Перезвони"):
        call = self.line.dial(number)
        await call.task
        self.line.reply(call.id, words, "voice")
        return call

    async def test_pair_after_restart_and_move(self):
        invite = self.inbox.register("Баг", "5", reserve=True)
        self.assertNotIn("line_key", invite)
        call = await self.talk()
        self.line.finish(call)
        with self.assertRaises(RouteError):
            self.inbox.admin("5", "release")
        self.inbox.save_preferences("F1", 0.95, 2)
        self.inbox.move("5", "8")
        await self.line.shutdown()
        self.open()
        self.assertEqual(self.line.preferences["pause"], 2)
        self.assertEqual(self.line.preferences["voice"], "F1")
        self.assertTrue(self.inbox.directory()[0]["unpaired"])
        self.assertNotIn(invite["code"], json.dumps(self.line.snapshot()))
        owner = self.inbox.claim(invite["code"].lower())
        self.assertNotIn(owner["line_key"], json.dumps(self.line.snapshot()))
        self.assertEqual(owner["number"], "8")
        with self.assertRaises(RouteError):
            self.inbox.claim(invite["code"])
        with self.assertRaises(RouteError):
            self.inbox.invite(invite["id"])
        key = owner["line_key"]
        msg = await self.inbox.receive(key)
        self.assertEqual(msg["text"], "Перезвони")
        self.assertEqual(self.inbox.directory()[0]["delivered"], 1)
        self.assertEqual(await self.inbox.receive(key), msg)
        result = self.line.acknowledge(key, msg["message_id"], "Сделаю.", end_call=True)
        self.assertFalse(result["live"])
        again = self.line.acknowledge(key, msg["message_id"], "Второй раз")
        self.assertTrue(again["already_acknowledged"])
        self.assertEqual((await self.inbox.receive(key))["status"], "empty")
        self.assertIsNone(self.inbox.db.execute("SELECT body FROM messages").fetchone()[0])
        call = self.line.dial("8")
        await call.task
        self.assertEqual(call.question, "Сделаю.")
        self.assertTrue(call.end_call)
        self.line.finish(call)
        call = self.line.dial("8")
        await call.task
        with self.assertRaises(Conflict):
            self.line.reply(call.id, "Случайная запись", "voice")
        self.line.shown(call.id, msg["message_id"])
        self.assertEqual(call.state, "received")
        self.assertFalse(self.inbox.directory()[0]["has_response"])
        self.inbox.admin("8", "release")
        with self.assertRaises(RouteError):
            self.inbox.owner(key)

    async def test_expiry_renewal_and_revocation(self):
        invite = self.inbox.register("Первая", "5", reserve=True)
        with (
            patch(
                "call_my_agent.inbox.time.time", return_value=invite["expires"] + PAIRING_SECONDS
            ),
            self.assertRaises(RouteError),
        ):
            self.inbox.claim(invite["code"])
        renewed = self.inbox.invite(invite["id"])
        with self.assertRaises(RouteError):
            self.inbox.claim(invite["code"])
        owner = self.inbox.claim(renewed["code"])
        self.assertFalse(self.inbox.directory()[0]["unpaired"])
        waiting = asyncio.create_task(self.inbox.receive(owner["line_key"], 3))
        await asyncio.sleep(0)
        self.inbox.admin("5", "rotate")
        with self.assertRaises(RouteError):
            await waiting
        self.assertFalse(self.inbox.waiters)

    async def test_line_swap_during_call_and_receive(self):
        key = self.inbox.register("Один", "5")["line_key"]
        other = self.inbox.register("Два", "6")["line_key"]
        with self.assertRaises(RouteError):
            self.inbox.register("Три", "6")
        task = asyncio.create_task(self.inbox.receive(key, 3))
        await asyncio.sleep(0)
        with self.assertRaises(RouteError):
            await self.inbox.receive(key)
        call = self.line.dial("5")
        await call.task
        self.inbox.move("5", "6")
        with self.assertRaises(RouteError):
            self.line.dial("5", expected_id=call.line_id)
        self.line.reply(call.id, "Только для первого", "text")
        msg = await task
        self.assertEqual(msg["number"], "6")
        self.assertEqual(msg["text"], "Только для первого")
        self.assertEqual((await self.inbox.receive(other))["status"], "empty")
        with self.assertRaises(RouteError):
            self.line.acknowledge(other, msg["message_id"])

    async def test_backlog_in_order_and_cancelled_listener(self):
        key = self.inbox.register("Общий чат", "5")["line_key"]
        wait = asyncio.create_task(self.inbox.receive(key, 60))
        await asyncio.sleep(0)
        self.assertTrue(self.inbox.directory()[0]["waiting"])
        wait.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await wait
        self.assertFalse(self.inbox.directory()[0]["waiting"])
        for value in ["первое", "второе"]:
            self.line.finish(await self.talk(words=value))
        for value in ["первое", "второе"]:
            item = await self.inbox.receive(key)
            self.assertEqual(item["text"], value)
            self.line.acknowledge(key, item["message_id"])

    async def test_mcp_timeout_while_person_is_still_talking(self):
        key = self.inbox.register("Чат", "5")["line_key"]
        task = asyncio.create_task(self.line.ask("Что делаем?", "Агент", "0", 0.08, key))
        await asyncio.sleep(0)
        call = self.line.call
        await call.task
        self.line.pickup(call.id)
        self.assertIsNone(call.timeout)
        self.assertEqual((await task)["status"], "listening")
        words = "длинная реплика " * 4000
        self.line.reply(call.id, words, "voice")
        self.assertEqual((await self.inbox.receive(key))["text"], words)
        self.line.acknowledge(key, call.message_id, "Продолжим?")
        await call.speaking
        self.line.shown(call.id, call.message_id)
        self.line.reply(call.id, "Нет.", "voice")
        self.line.acknowledge(key, call.message_id, "Пока!", True)
        await call.speaking
        self.assertEqual(call.state, "connected")
        self.assertTrue(call.end_call)
        self.line.shown(call.id, call.message_id)
        self.assertEqual(call.state, "received")

    async def test_agent_call_yields_first_answer_and_hangs_up_on_ack(self):
        key = self.inbox.register("Чат", "5")["line_key"]
        task = asyncio.create_task(self.line.ask("Который?", "Агент", "0", 3, key))
        await asyncio.sleep(0)
        call = self.line.call
        await call.task
        self.line.pickup(call.id)
        self.line.reply(call.id, "5", "keypad")
        first = await task
        self.assertTrue(self.line.snapshot()["call"]["delivered"])
        self.assertEqual(first["reply"], "5")
        self.assertEqual(first["status"], "answered")
        self.assertEqual(call.state, "waiting")
        self.line.acknowledge(key, first["message_id"])
        self.assertEqual(call.state, "received")

    async def test_web_creation_and_stale_commands(self):
        app = create_app()
        self.addAsyncCleanup(app.state.line.shutdown)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://localhost:8765"
        ) as web:
            fields = {"number": "7", "label": "Тест"}
            url = "/api/lines/"
            reply = await web.post(url + "create", json=fields)
            self.assertEqual(reply.status_code, 201)
            self.assertNotIn("line_key", reply.json())
            self.assertEqual((await web.post(url + "create", json=fields)).status_code, 400)
            self.assertEqual((await web.post(url + "release", json=fields)).status_code, 400)
            fields["line_id"] = reply.json()["id"]
            await web.post("/api/dial", json=fields)
            self.assertEqual((await web.post(url + "release", json=fields)).status_code, 409)


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_desk_boundaries(self):
        self.assertEqual(
            merge("Скажи ещё раз", "Ещё раз, пожалуйста", True), "Скажи ещё раз пожалуйста"
        )
        turn = Turn(1)
        for _ in range(45):
            self.assertFalse(await turn.push(bytes(3200), None))
        self.assertLessEqual(len(turn.audio), 16000)
        for _ in range(30):
            self.assertFalse(await turn.push(b"\x80\x07" * 1600, None))
        self.assertTrue(turn.started)
        for _ in range(9):
            self.assertFalse(await turn.push(bytes(3200), None))
        self.assertTrue(await turn.push(bytes(3200), None))

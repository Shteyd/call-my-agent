"""Network-free line and HTTP tests. No model files or SIP library needed."""

import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx2

from call_my_agent.desk import private_address
from call_my_agent.inbox import RouteError
from call_my_agent.line import Conflict, Line
from call_my_agent.server import create_app


def start(line, **kwargs):
    return line.start(
        question="Куда сохранить отчёт?",
        agent="Тест",
        source="demo",
        number="1",
        timeout=10,
        **kwargs,
    )


class LineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.line = Line(None)
        self.addAsyncCleanup(self.line.shutdown)

    async def test_busy_and_old_commands(self):
        first = start(self.line)
        await first.task
        with self.assertRaises(Conflict):
            start(self.line)
        self.line.finish(first)
        self.assertEqual(first.state, "declined")
        second = start(self.line)
        await second.task
        with self.assertRaises(Conflict):
            self.line.pickup(first.id)
        self.assertEqual(second.state, "ringing")

    async def test_late_transcript_after_hangup(self):
        ready = asyncio.Event()
        unlock = threading.Event()
        loop = asyncio.get_running_loop()

        def slow(_):
            loop.call_soon_threadsafe(ready.set)
            unlock.wait(2)
            return "Да"

        self.line.speech = Mock(synthesize=lambda _: b"wav", recognize=slow)
        first = start(self.line, outgoing=True)
        await first.task
        work = asyncio.create_task(self.line.transcribe(first.id, b"aa"))
        await asyncio.wait_for(ready.wait(), 1)
        self.assertEqual(first.state, "transcribing")
        self.line.finish(first)
        second = start(self.line)
        unlock.set()
        await second.task
        with self.assertRaises(Conflict):
            await work
        self.assertEqual(first.state, "hung_up")
        self.assertIsNone(first.reply)
        self.assertIs(self.line.call, second)
        self.assertEqual(second.state, "ringing")

    async def test_desk_and_browser_cannot_both_reply(self):
        call = start(self.line)
        await call.task
        self.line.pickup(call.id, "desk")
        with self.assertRaises(Conflict):
            self.line.pickup(call.id)
        with self.assertRaises(Conflict):
            self.line.reply(call.id, "1", "keypad")
        self.line.reply(call.id, "2", "keypad", device="desk")
        self.assertEqual(call.reply, "2")
        self.assertTrue(call.done.is_set())

    async def test_desk_digits_only_route_to_assigned_sessions(self):
        self.line.desk = Mock(ring=AsyncMock())
        self.line.speech = Mock()
        self.line._render = AsyncMock(return_value=b"wav")
        for number in "123456789":
            with self.subTest(number=number), self.assertRaises(RouteError):
                self.line.dial(number, desk_id="incoming")
        self.line._render.assert_not_awaited()
        self.assertIsNone(self.line.call)

        self.line.inbox.register("Проект", "9")
        route = self.line.inbox.by_number("9")
        with patch("call_my_agent.line.DESK_PICKUP_SECONDS", 0):
            call = self.line.dial("9", desk_id="incoming")
            await call.task
        self.assertEqual((call.source, call.line_id), ("inbox", route["id"]))
        self.line.desk.ring.assert_awaited_once_with(self.line, call)
        self.line.finish(call)

    async def test_desk_pickup_includes_greeting_preparation(self):
        self.line.inbox.register("Чат", "8")
        self.line.desk = Mock(ring=AsyncMock())
        self.line._render = AsyncMock(return_value=b"wav")
        self.line.speech = Mock()
        for number, preparation, expected in (("8", 0.13, 0.27), ("8", 0.55, 0), ("0", 0.01, 0)):
            with (
                self.subTest(number=number, preparation=preparation),
                patch("call_my_agent.line.time") as clock,
                patch("call_my_agent.line.asyncio.sleep") as sleep,
            ):
                clock.monotonic.side_effect = [10, 10 + preparation]
                call = self.line.dial(number, desk_id="i8")
                await call.task
                if expected:
                    sleep.assert_awaited_once()
                    self.assertAlmostEqual(sleep.await_args.args[0], expected)
                else:
                    sleep.assert_not_awaited()
                self.line.desk.ring.assert_awaited_with(self.line, call)
                self.line.finish(call)

    async def test_desk_hangup_during_pickup_delay(self):
        self.line.inbox.register("Чат", "8")
        self.line.desk = Mock(ring=AsyncMock())
        self.line.speech = Mock()
        self.line._render = AsyncMock(return_value=b"wav")
        call = self.line.dial("8", desk_id="i8")
        await asyncio.sleep(0)
        self.assertEqual(call.state, "ringing")
        self.line.finish(call, "hung_up")
        with self.assertRaises(asyncio.CancelledError):
            await call.task
        self.line.desk.ring.assert_not_awaited()
        self.assertIsNone(call.picked)

    async def test_web_cancels_parallel_dial(self):
        dialing = asyncio.Event()
        stopped = asyncio.Event()

        class WaitingPhone:
            async def ring(self, line, call):
                dialing.set()
                try:
                    await asyncio.Future()
                finally:
                    stopped.set()

        self.line.speech = Mock(synthesize=lambda _: b"wav")
        self.line.desk = WaitingPhone()
        call = start(self.line)
        await asyncio.wait_for(dialing.wait(), 1)
        self.line.pickup(call.id)
        await asyncio.wait_for(stopped.wait(), 1)
        self.assertEqual(call.device, "web")
        self.assertEqual(call.state, "connected")

    def test_explicit_lan_address(self):
        for addr in ["192.168.3.4", "10.2.3.1", "172.16.7.1", "127.0.0.1"]:
            self.assertEqual(private_address(addr), addr)
        for addr in [
            "0.0.0.0",
            "255.255.255.255",
            "8.8.8.8",
            "1.1.1.1",
            "example.com",
            "192.168.1.2;ls",
        ]:
            with self.subTest(addr=addr), self.assertRaises(ValueError):
                private_address(addr)


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.speech = Mock(
            synthesize=lambda x: b"RIFF" + x.encode(), recognize=lambda _: "Перезвони"
        )
        self.app = create_app(self.speech)
        self.addAsyncCleanup(self.app.state.line.shutdown)
        self.client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app), base_url="http://127.0.0.1:8765"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def post(self, route, data=None, status=200):
        response = await self.client.post(route, json=data or {})
        result = response.json()
        self.assertEqual(response.status_code, status, result)
        return result

    async def snapshot(self, since=""):
        response = await self.client.get("/api/state", params={"since": since})
        return response.json()

    async def wait_for(self, status):
        async with asyncio.timeout(2):
            snapshot = await self.snapshot()
            while (snapshot["call"] or {}).get("status") != status:
                snapshot = await self.snapshot(snapshot["revision"])
            return snapshot["call"]

    async def test_health_distinguishes_web_from_voice_readiness(self):
        ready = await self.client.get("/api/ready")
        self.assertEqual(ready.status_code, 200)
        self.assertTrue(ready.json()["speech"])
        self.assertEqual(ready.json()["runtime"], "native")
        app = create_app(docker=True)
        self.addAsyncCleanup(app.state.line.shutdown)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as client:
            health = await client.get("/api/health")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json()["runtime"], "docker")
            self.assertFalse(health.json()["speech"])
            self.assertEqual((await client.get("/api/ready")).status_code, 503)
            self.assertEqual((await client.get("/")).status_code, 200)

    async def test_complete_agent_request(self):
        waiter = asyncio.create_task(self.post("/api/ask", {"question": "Как дела?"}))
        call = await self.wait_for("ringing")
        url = "/api/calls/" + call["id"]
        await self.post("/api/calls", {"question": "Второй?"}, 409)
        await self.post(url + "/reply", {"reply": "Да"}, 409)
        await self.post(url + "/pickup")
        audio = await self.client.get(url + "/audio")
        self.assertEqual(audio.content, b"RIFF" + "Как дела?".encode())
        self.assertEqual(audio.headers["Cache-Control"], "no-store")
        transcript = await self.client.post(
            url + "/transcribe",
            content=b"\0\1" * 8200,
            headers={"content-type": "application/octet-stream"},
        )
        self.assertEqual((transcript.json())["text"], "Перезвони")
        self.assertFalse(waiter.done())
        await self.post(url + "/reply", {"reply": "Перезвони завтра.", "method": "text"})
        result = await waiter
        self.assertEqual(
            result,
            {
                "id": call["id"],
                "status": "answered",
                "device": "web",
                "reply": "Перезвони завтра.",
                "method": "text",
            },
        )
        await self.post(url + "/reply", {"reply": "Да"}, 409)
        self.assertEqual(self.app.state.line.call.audio, b"")

    async def test_hangup_no_answer(self):
        waiter = asyncio.create_task(self.post("/api/ask", {"question": "Готово?"}))
        call = await self.wait_for("ringing")
        await self.post(f"/api/calls/{call['id']}/hangup")
        result = await waiter
        self.assertEqual(result["status"], "declined")
        self.assertIsNone(result["reply"])
        self.assertIsNone(result["method"])

    async def test_timeout(self):
        result = await self.post("/api/ask", {"question": "Делать?", "timeout": 1})
        self.assertEqual(result["status"], "timeout")
        self.assertIsNone(result["reply"])
        await self.post("/api/calls", {"question": "Кто на линии?"}, 201)

    async def test_interrupted_caller(self):
        waiter = asyncio.create_task(self.post("/api/ask", {"question": "Куда?"}))
        await self.wait_for("ringing")
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertIsNone((await self.wait_for("cancelled"))["reply"])

    async def test_bad_inputs(self):
        for fields in [
            {"question": " "},
            {"question": "!!!"},
            {"question": "я" * 321},
            {"agent": "\x00"},
            {"number": "01#"},
            {"timeout": False},
            {"timeout": 0},
        ]:
            await self.post("/api/calls", {"question": "Проверка", **fields}, 400)
        await self.post("/api/calls", {"question": "Куда?", "outgoing": True}, 201)
        call = await self.wait_for("connected")
        url = "/api/calls/" + call["id"]
        for fields in [
            {"reply": " "},
            {"method": "keypad", "reply": "OK"},
            {"reply": "1", "method": "tts"},
        ]:
            await self.post(url + "/reply", fields, 400)
        for size, status in [(1, 400), (800002, 413)]:
            response = await self.client.post(
                url + "/transcribe",
                content=bytes(size),
                headers={"content-type": "application/octet-stream"},
            )
            self.assertEqual(response.status_code, status)
        self.assertEqual(self.app.state.line.call.state, "connected")

    async def test_local_origin_and_assets(self):
        for headers in [
            {},
            {"Origin": "http://127.0.0.1:8765", "X-Call-My-Agent": "desk"},
            {"Sec-Fetch-Site": "same-origin", "X-Call-My-Agent": "desk"},
        ]:
            result = await self.client.post("/api/desk", json={"address": "off"}, headers=headers)
            self.assertEqual(result.status_code, 403)
        for headers in [
            {"Host": "elsewhere.invalid"},
            {"Origin": "https://elsewhere.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
        ]:
            response = await self.client.post(
                "/api/calls", json={"question": "Куда?"}, headers=headers
            )
            self.assertEqual(response.status_code, 403)
        self.assertIsNone((await self.snapshot())["call"])
        for asset in ["/", "/app.js", "/handset.svg", "/fonts.css"]:
            response = await self.client.get(asset)
            self.assertEqual(response.status_code, 200)
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])

        self.assertEqual((await self.client.get("/server.py")).status_code, 404)


if __name__ == "__main__":
    unittest.main()

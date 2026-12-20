"""Dispatcher handoff and the browser boundary use the same live call."""

import unittest
from unittest.mock import Mock, patch

from call_my_agent.call import Call
from call_my_agent.dispatcher import Answer
from call_my_agent.dispatcher.transfer import Transfer
from call_my_agent.inbox import Inbox, RouteError
from call_my_agent.line import Line


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.box = Inbox()
        self.addCleanup(self.box.close)
        self.box.register("Проект", "2")
        self.route = self.box.by_number("2")["id"]
        self.answer = Answer("", route_id=self.route, route_number="2")
        self.call = Call("Личная фраза", "Диспетчер", "0", "dispatcher", None, dialogue=Mock())

    def test_recycled_or_renamed_button_blocks_a_delayed_transfer(self):
        target = Transfer.prepare(self.box, self.answer)
        target.check_current(self.box)
        self.box.rename(self.route, "Новое имя")
        with self.assertRaises(RouteError):
            target.check_current(self.box)
        self.box.move("2", "3")
        self.box.register("Проект", "2")
        with self.assertRaises(RouteError):
            target.check_current(self.box)
        with self.assertRaises(RouteError):
            Transfer.prepare(self.box, self.answer)

    def test_mailbox_requires_an_explicit_request(self):
        reserved = self.box.register("Будущая сессия", "5", reserve=True)
        answer = Answer("", route_id=reserved["id"], route_number="5")
        with self.assertRaises(RouteError):
            Transfer.prepare(self.box, answer)
        target = Transfer.prepare(
            self.box, Answer("", route_id=reserved["id"], route_number="5", mailbox=True)
        )
        self.assertIn("Оставьте сообщение", target.question)
        self.call.transfer(target)
        self.assertIsNone(self.call.dialogue)
        self.assertEqual(self.call.line_id, reserved["id"])
        self.assertEqual(self.call.turn, 1)

    def test_pending_response_keeps_its_identity_and_goodbye(self):
        result = {"response": "Ответ из почты", "id": "message", "end_call": 1}
        with patch.object(self.box, "response", return_value=result):
            target = Transfer.prepare(self.box, self.answer)
        self.assertEqual(target.question, result["response"])
        self.assertNotIn(result["response"], repr(target))
        self.call.transfer(target)
        self.assertEqual(self.call.response_id, result["id"])
        self.assertTrue(self.call.end_call)

    def test_only_the_connected_browser_sees_the_dispatcher_text(self):
        call = self.call
        call.browser, call.device, call.state = "owner", "web", "connected"
        self.assertEqual(call.public("owner")["question"], call.question)
        self.assertNotIn(call.question, repr(call))
        self.assertNotIn(call.question, repr(call.public("other")))
        self.assertNotIn(call.question, repr(call.public()))
        call.state = "preparing"
        self.assertNotIn(call.question, repr(call.public("owner")))
        call.state, call.device = "connected", "desk"
        self.assertNotIn(call.question, repr(call.public("owner")))

    def test_snapshot_reads_the_overrides_once(self):
        line = Line(None, inbox=self.box)
        line.call = Call("Тест", "Агент", "2", "inbox", None, line_id=self.route)
        with patch.object(line.library, "overrides", return_value={self.route: "piper"}) as read:
            self.assertEqual(line.snapshot()["active_voice"], "piper")
            read.assert_called_once_with()

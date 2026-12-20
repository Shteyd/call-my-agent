"""Only a stubbed local CLI. Never send test messages to an editor."""

import os
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch

from call_my_agent.harnesses import Orca

orca = Orca()

SESSION_ID = str(uuid.uuid4())
CHAT = f"orca_session_id:{SESSION_ID}"


class DirectTests(unittest.IsolatedAsyncioTestCase):
    def test_only_current_chat(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                orca.current_chat()
            os.environ["ORCA_AGENT_SESSION_ID"] = SESSION_ID
            self.assertEqual(orca.current_chat(), CHAT)
            os.environ["ORCA_AGENT_SESSION_ID"] = CHAT
            self.assertEqual(orca.current_chat(), CHAT)

    async def test_single_argument_no_secret_no_retry(self):
        proc = Mock(returncode=0, communicate=AsyncMock(return_value=(b'{"ok":true}', b"")))
        msg = {
            "message_id": "0123456789abcdef",
            "text": "Текст: $TEST; echo #.",
            "number": "5",
            "method": "voice",
            "line_key": "secret",
        }
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)) as send:
            await orca.deliver(CHAT, msg)
            args = send.call_args.args
            self.assertEqual(args[1:4], ("agent", "send", CHAT))
            self.assertTrue(args[4].endswith(msg["text"]))
            self.assertNotIn("secret", repr(args))
            self.assertIn("--now", args)
            self.assertIn("local", args)
            proc.returncode = 1
            with self.assertRaises(RuntimeError):
                await orca.deliver(CHAT, msg)
            self.assertEqual(send.await_count, 2)

    async def test_oversized_stays_in_inbox(self):
        with patch("asyncio.create_subprocess_exec", AsyncMock()) as send:
            with self.assertRaises(ValueError):
                await orca.deliver(
                    CHAT, {"message_id": "abcd", "reply": "я" * 64001, "method": "voice"}
                )
            send.assert_not_called()

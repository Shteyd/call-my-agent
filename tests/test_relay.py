"""Paired recognition, graceful fallback and per-line isolation without a GPU."""

import asyncio
import io
import json
import os
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock

from call_my_agent.dispatcher import Dispatcher, Profile
from call_my_agent.inbox import Inbox
from call_my_agent.speech import Speech, relay
from call_my_agent.speech.personal import PERSONAL, LineVoice


def frame(data):
    return struct.pack("!I", len(data)) + data


@unittest.skipUnless(hasattr(os, "getuid"), "Requires a local Unix socket")
class LineRelayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.directory = self.cache / "line-voice"
        self.directory.mkdir(mode=0o700)
        self.line = "only-this-route"
        self.service = Speech(self.cache, calls=False)
        self.addCleanup(self.service.close)
        self.service.personal = Mock()
        self.service.voice_id = PERSONAL
        self.service.prepare_voice = Mock()
        self.service._request = Mock(side_effect=[b"local reply", b""])
        self.received = []

    async def serve(self, reply, *, listen=False):
        async def handle(reader, writer):
            try:
                if listen:
                    (size,) = struct.unpack("!I", await reader.readexactly(4))
                    self.received.append(await reader.readexactly(size))
                else:
                    self.received.append(json.loads(await reader.readline()))
                if reply:
                    writer.write(reply)
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        path = relay.endpoint(self.cache, self.line, listen=listen)
        server = await asyncio.start_unix_server(handle, path)
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)

    async def request(self, line=None):
        return [b async for b in self.service.stream("Ау?", line_id=line or self.line)]

    async def test_uses_only_socket_for_exact_line_and_service(self):
        await self.serve(frame(b"aa") + frame(b"bb") + frame(b""))
        self.assertTrue(self.service.relayed(self.line))
        self.assertFalse(relay.active(self.cache, self.line, listen=True))
        self.assertFalse(self.service.relayed("other"))
        self.assertFalse(self.service.relayed(None))
        self.assertEqual(await self.request(), [b"aa", b"bb"])
        self.service._request.assert_not_called()
        self.assertEqual(await self.request("other"), [b"local reply"])
        self.assertEqual(self.received, ["Ау?"])
        self.service.voice_id = "piper"
        self.assertFalse(self.service.relayed(self.line))
        self.assertIs(self.service.for_line(self.line), self.service)

    async def test_refuses_public_directory_and_non_socket(self):
        await self.serve(None)
        self.directory.chmod(0o755)
        self.assertFalse(self.service.relayed(self.line))
        self.directory.chmod(0o700)
        relay.endpoint(self.cache, "other").touch()
        self.assertFalse(self.service.relayed("other"))

    async def test_rejected_before_audio_uses_local_model(self):
        await self.serve(frame(b""))
        with self.assertLogs("call_my_agent.speech.service", level="WARNING"):
            self.assertEqual(await self.request(), [b"local reply"])

    async def test_dispatcher_preview_sends_just_the_phrase_to_the_selected_socket(self):
        db = Inbox()
        self.addCleanup(db.close)
        key = db.register("Сборка", "8")["line_key"]
        db.attach("test-chat", key)
        self.line = db.by_number("8")["id"]
        profile = LineVoice("Тест", self.directory / "unused", {})
        self.service.personal = profile
        self.service.trained[PERSONAL] = profile
        service = Dispatcher(db)
        await self.serve(frame(b"ab" * 2048) + frame(b"cd" * 64) + frame(b""))
        settings = service.parse_profile(
            {
                "voice": PERSONAL,
                "tts_line": self.line,
                "name": "Агент",
                "role": "Приватная роль",
                "address": "Пользователь",
                "glossary": [{"term": "SIP", "say": "сип", "meaning": "локальная справка"}],
            },
            self.service,
            {},
        )
        audio = await service.render(self.service, settings, "Проверяю SIP.")
        with wave.open(io.BytesIO(audio)) as wav:
            self.assertEqual(wav.getframerate(), 16000)
            self.assertEqual(wav.readframes(3000), b"ab" * 2048 + b"cd" * 64)
        self.assertEqual(self.received, ["Проверяю сип."])
        self.assertEqual(service.profile, Profile())
        self.assertIsNone(db.peek(self.line))
        self.service._request.assert_not_called()

    async def test_network_drop_after_first_block_never_repeats_speech(self):
        await self.serve(frame(b"ok") + frame(b"cut!")[:-1])
        audio = self.service.stream("Ау?", line_id=self.line)
        self.assertEqual(await anext(audio), b"ok")
        with self.assertRaises((ValueError, OSError)):
            await anext(audio)
        self.service._request.assert_not_called()

    async def test_asr_receives_pcm_in_memory(self):
        await self.serve(frame("Восьмая линия".encode()), listen=True)
        source = self.service.for_line(self.line)
        self.assertEqual(await asyncio.to_thread(source.recognize, bytes(9600)), "Восьмая линия")
        self.assertEqual(self.received, [bytes(9600)])
        self.assertFalse(self.service.relayed(self.line))
        self.service._request.assert_not_called()
        for invalid in [bytes(7998), bytes(8001), bytes(800002)]:
            self.assertEqual(source.recognize(invalid), "")
        self.assertEqual(len(self.received), 1)

    async def test_asr_incomplete_transcript_falls_back(self):
        await self.serve(frame(b"short")[:-2], listen=True)
        source = self.service.for_line(self.line)
        with self.assertLogs("call_my_agent.speech.relay", level="WARNING"):
            self.assertEqual(await asyncio.to_thread(source.recognize, bytes(9600)), "local reply")
        self.service._request.assert_called_once_with("recognize", bytes(9600))

    async def test_prewarm_does_not_start_mac_worker_when_both_connected(self):
        await self.serve(None)
        await self.serve(None, listen=True)
        await asyncio.to_thread(self.service.warm_line, self.line)
        self.service._request.assert_not_called()

"""Installed adapters stay separate from the built-in and studio model catalogs."""

import asyncio
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from call_my_agent.desk import Desk, reply_tail
from call_my_agent.inbox import Inbox
from call_my_agent.line import Line
from call_my_agent.speech import Speech
from call_my_agent.speech.backends import DISPATCHER_MODELS, REFERENCE_MODELS
from call_my_agent.speech.engine import Engine
from call_my_agent.speech.personal import PERSONAL, LineVoice
from call_my_agent.speech.stream import resample
from call_my_agent.speech.voices import CATALOG


class PersonalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        self.data = self.cache / "line-voice"
        self.data.mkdir()
        self.welcome = b"RIFF" + bytes(80)
        (self.data / "8.wav").write_bytes(self.welcome)
        (self.data / "voice.safetensors").write_bytes(b"example")
        manifest = {
            "name": "Локальный",
            "sha256": hashlib.sha256(b"example").hexdigest(),
            "greetings": {"8": hashlib.sha256(self.welcome).hexdigest()},
        }
        (self.data / "profile.json").write_text(json.dumps(manifest))

    def service(self, available=True):
        with (
            patch("call_my_agent.speech.service.fetch_files"),
            patch.object(Speech, "available", return_value=available),
            patch.object(Speech, "cached", return_value=True),
        ):
            speech = Speech(self.cache)
        self.addCleanup(speech.close)
        return speech

    def test_greeting_is_checked_and_does_not_start_heavy_worker(self):
        s = self.service()
        self.assertEqual(s.line_voices[PERSONAL], "Локальный")
        self.assertNotIn(PERSONAL, CATALOG)
        self.assertNotIn(PERSONAL, DISPATCHER_MODELS)
        self.assertNotIn(PERSONAL, REFERENCE_MODELS)
        s.voice_id = PERSONAL
        self.assertEqual(s.synthesize("Линия 8. Говорите."), self.welcome)
        self.assertIsNone(s.worker_pid)
        self.assertIsNone(s.personal.greeting("Линия 8. Говорите. Ещё фраза."))
        self.assertIsNone(s.personal.greeting("Линия 0. Говорите."))
        (self.data / "8.wav").write_bytes(self.welcome + b"changed")
        self.assertIsNone(s.personal.greeting("Линия 8. Говорите."))
        s.speed = 1.1
        self.assertFalse(s.streams_line)

    async def test_preferences_survive_missing_platform_and_bad_local_files(self):
        db = Inbox()
        db.save_preferences(PERSONAL, 1.0, 1.2, False)
        line = Line(self.service(False), inbox=db)
        self.addAsyncCleanup(line.shutdown)
        self.assertEqual(line.preferences["voice"], "piper")
        self.assertEqual(db.preferences("piper")["voice"], PERSONAL)
        self.assertNotIn(PERSONAL, line.snapshot()["voices"])
        (self.data / "voice.safetensors").write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            LineVoice.read(self.cache)
        with self.assertLogs("call_my_agent.speech", level="WARNING"):
            self.assertNotIn(PERSONAL, self.service().line_voices)

    def test_failure_of_selected_voice_does_not_drop_greeting(self):
        s = self.service()
        s.voice_id = PERSONAL
        with (
            patch.object(s, "prepare_voice", side_effect=RuntimeError),
            patch.object(s, "_request", return_value=b"ok") as worker,
            self.assertLogs("call_my_agent.speech", level="WARNING"),
        ):
            self.assertEqual(s.synthesize("Здравствуйте!"), b"ok")
            worker.assert_called_once_with("speak", text="Здравствуйте!", voice="piper", speed=1.0)
        self.assertEqual(s.voice_id, PERSONAL)

    def test_late_cancellation_cannot_discard_next_turn(self):
        engine = Engine(self.cache)
        engine.select_backend = Mock()
        with patch(
            "call_my_agent.speech.stream.line_pcm",
            side_effect=lambda *_: (block for block in (b"a", b"b")),
        ):
            self.assertEqual(engine._part("first", ["Да"]), b"a")
            self.assertEqual(engine._part("next", ["Новая"]), b"a")
            engine._part("first", cancel=True)
            self.assertEqual(engine._part("next"), b"b")
            self.assertEqual(engine._part("next"), b"")
            self.assertIsNone(engine.stream)

    def test_english_line_does_not_rewrite_numbers_or_product_names_in_russian(self):
        engine = Engine(self.cache)
        engine.select_backend = Mock()
        with patch(
            "call_my_agent.speech.stream.line_pcm", side_effect=lambda *_: (x for x in ())
        ) as out:
            engine._part("english", ["GitHub 9"], language="en")
            self.assertEqual(out.call_args.args[1], ["GitHub 9"])
            engine._part("russian", ["GitHub 9"])
            self.assertEqual(out.call_args.args[1], ["Гитхаб девять"])

    async def test_english_stream_uses_local_adapter_without_changing_russian_defaults(self):
        speech = self.service()
        with (
            patch.object(speech, "prepare_voice"),
            patch.object(speech, "relayed", return_value=True) as remote,
            patch.object(speech, "_request", side_effect=[b"sample", b""]) as worker,
        ):
            blocks = speech.stream("Call 9", voice=PERSONAL, language="en")
            self.assertEqual([block async for block in blocks], [b"sample"])
            remote.assert_not_called()
            first = worker.call_args_list[0].kwargs
            self.assertEqual(first["language"], "en")
            self.assertEqual(first["profile"], PERSONAL)
            self.assertEqual(first["sentences"], ["Call 9"])
            self.assertEqual(speech.voice_id, "piper")

    async def test_contiguous_frames_and_hangup_guard(self):
        desk = object.__new__(Desk)
        call = Mock(turn=1, end_call=True)
        desk.current = call
        desk.tag = "t"
        desk.events = asyncio.Queue()
        desk.process = Mock()
        desk.process.stdin.drain = AsyncMock()
        desk._send = Mock()

        async def other():
            yield b"second"
            yield b"third"

        await desk.play_stream(call, b"first", other())
        sent = [item.args for item in desk._send.call_args_list]
        self.assertEqual([op for op, *_ in sent], ["STREAM", "CHUNK", "CHUNK", "LAST"])
        self.assertEqual(sent[-1][-1], reply_tail(goodbye=True))
        desk._send.reset_mock()

        async def interrupted():
            desk.current = None
            yield b"must not play"

        await desk.play_stream(call, b"first", interrupted())
        desk._send.assert_called_once_with("STREAM", "t", 5, b"first")

    @unittest.skipUnless(importlib.util.find_spec("scipy"), "optional MLX dependencies")
    def test_chunk_boundaries_are_sample_continuous(self):
        import numpy as np
        from scipy.signal import resample_poly

        signal = np.random.default_rng(7).normal(0, 0.1, 76543).astype("f")
        blocks = np.split(signal, [7, 581, 1800, 6144, 12288, 54055, 76542])
        result = np.concatenate(list(resample(blocks)))
        np.testing.assert_allclose(result, resample_poly(signal, 160, 441), atol=1e-6)

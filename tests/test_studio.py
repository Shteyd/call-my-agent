"""Studio isolation, reference input, model selection and worker boundaries."""

import base64
import inspect
import io
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from typing import ClassVar
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import numpy as np

from call_my_agent.inbox import RouteError
from call_my_agent.server import create_app
from call_my_agent.speech import Speech
from call_my_agent.speech.backends import BACKENDS, REFERENCE_MODELS
from call_my_agent.speech.backends.base import Synthesizer
from call_my_agent.speech.backends.qwen import Qwen, QwenLarge
from call_my_agent.speech.engine import Engine, change_tempo
from call_my_agent.speech.studio import RATE, Sample
from call_my_agent.speech.voices import CATALOG
from tests.voice_fixtures import local_presets

HEADER = {"X-Call-My-Agent": "studio"}
CLIP = b"\x00\x00\x00\x10" * (RATE * 2)
BODY = {
    "text": "Новая фраза.",
    "engine": "qwen",
    "voice": "custom",
    "transcript": "Исходные слова.",
    "pcm": base64.b64encode(CLIP).decode(),
}


class VoiceTests(unittest.TestCase):
    def test_only_concrete_backends_with_verified_files(self):
        self.enterContext(local_presets())
        self.assertTrue(inspect.isabstract(Synthesizer))
        self.assertTrue(issubclass(QwenLarge, Qwen))
        for backend in BACKENDS.values():
            self.assertTrue(issubclass(backend, Synthesizer))
            self.assertFalse(inspect.isabstract(backend))
            for path, (url, sha) in backend.files.items():
                self.assertNotIn("..", path)
                self.assertFalse(Path(path).is_absolute())
                self.assertRegex(url, r"/resolve/[a-f0-9]{40}")
                self.assertRegex(sha, "^[a-f0-9]{64}$")
        for voice in CATALOG.values():
            self.assertIn(voice.engine, BACKENDS)
            if voice.reference:
                self.assertIn(voice.engine, REFERENCE_MODELS)
                path, _ = voice.reference
                with wave.open(str(path)) as audio:
                    self.assertEqual(
                        (audio.getnchannels(), audio.getframerate(), audio.getsampwidth()),
                        (1, RATE, 2),
                    )

    def test_switch_releases_larger_subclass_and_reuses_same_weights(self):
        class Local:
            mlx_extra = None

            def __init__(self, cache):
                pass

        class Larger(Local):
            pass

        e = Engine(None)
        e.select_backend(Larger)
        first = e.backend
        e.select_backend(Larger)
        self.assertIs(e.backend, first)
        e.select_backend(Local)
        self.assertIs(type(e.backend), Local)

    def test_new_backend_only_needs_registration(self):
        class Demo(Synthesizer):
            title = "Local"
            size = "0"
            folder = ""
            files: ClassVar[dict] = {}

            def __init__(self, cache):
                pass

            def synthesize(self, voice, text, speed):
                return np.ones(2400, dtype=np.float32) * 0.31, RATE

        with (
            patch.dict(BACKENDS, demo=Demo),
            patch.dict(CATALOG, demo=Mock(engine="demo", language="de")),
        ):
            engine = Engine(None)
            with wave.open(io.BytesIO(engine.speak("Hallo!", "demo", 1))) as audio:
                self.assertEqual(audio.getframerate(), RATE)
                self.assertEqual(audio.getnframes(), 2400)

    def test_reference_format_rejects_empty_or_unbounded_input(self):
        for value in (b"", CLIP + b"x", bytes(len(CLIP)), CLIP[: RATE * 6 - 2], CLIP * 3):
            with self.assertRaises(RouteError):
                Sample.parse({**BODY, "pcm": base64.b64encode(value).decode()})
        self.assertEqual(Sample.parse(BODY).pcm, CLIP)
        self.assertNotIn(BODY["transcript"], repr(Sample.parse(BODY)))

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is optional")
    def test_tempo_preserves_pitch(self):
        rate = 44100
        samples = np.sin(2 * np.pi * 190 * np.arange(3 * rate) / rate) * 0.3
        faster = change_tempo(samples, rate, 1.16)
        self.assertAlmostEqual(len(faster) / rate, 3 / 1.16, delta=0.03)
        pitch = np.abs(np.fft.rfft(faster)).argmax() * rate / len(faster)
        self.assertAlmostEqual(pitch, 190, delta=1.0)

    def test_engine_loads_only_requested_model_and_verifies_once(self):
        with (
            local_presets(),
            tempfile.TemporaryDirectory() as folder,
            patch("call_my_agent.speech.service.fetch_files") as fetch,
        ):
            speech = Speech(cache=Path(folder), calls=False)
            self.addCleanup(speech.close)
            with patch.object(speech, "available", return_value=True):
                speech.prepare_engine("qwen-large")
                speech.prepare_engine("qwen-large")
                fetch.assert_called_once_with(Path(folder) / QwenLarge.folder, QwenLarge.files)
                speech.prepare_voice("mia")
                speech.prepare_voice("anya")
                self.assertEqual(fetch.call_count, 2)
                fetch.assert_called_with(Path(folder) / Qwen.folder, Qwen.files)

    def test_missing_preset_does_not_download_or_start_a_voice_model(self):
        with (
            local_presets(installed=False) as folder,
            patch.object(Speech, "available", return_value=True),
            patch("call_my_agent.speech.service.fetch_files") as fetch,
        ):
            speech = Speech(cache=folder, calls=False)
            self.addCleanup(speech.close)
            speech._request = Mock(return_value=b"RIFF")
            self.assertNotIn("mia", speech.line_voices)
            self.assertIn("F5", speech.line_voices)
            speech.warm("mia", engine="qwen")
            speech._request.assert_called_once_with("warm")
            with self.assertRaises(RuntimeError):
                speech.synthesize_as("Привет.", "mia", "qwen")
            with self.assertRaises(RuntimeError):
                speech.prepare_voice("mia")
            fetch.assert_not_called()


class StudioApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(local_presets())
        self.speech = Mock(supertonic_cached=True)
        self.speech.reference.return_value = b"RIFF"
        self.speech.recognize.return_value = BODY["transcript"]
        app = create_app(speech=self.speech)
        self.line = app.state.line
        self.line.dispatcher.provider.answer = AsyncMock()
        self.addAsyncCleanup(self.line.shutdown)
        self.http = await self.enterAsyncContext(
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
            )
        )

    async def test_local_audio_no_storage_no_agent_or_phone(self):
        for path in ("/studio", "/studio.js", "/studio.css", "/voice-source.js"):
            self.assertEqual((await self.http.get(path)).status_code, 200)
        config = (await self.http.get("/api/studio")).json()
        self.assertEqual({m["id"] for m in config["models"]}, set(REFERENCE_MODELS))
        self.speech.prepare_engine.assert_not_called()
        self.assertEqual((await self.http.get("/mia.wav")).status_code, 404)
        state = (await self.http.get("/api/dispatcher")).json()
        r = await self.http.post(
            "/api/studio/recognize",
            content=CLIP,
            headers={**HEADER, "Content-Type": "application/octet-stream"},
        )
        self.assertEqual(r.json()["text"], BODY["transcript"])
        self.speech.recognize.assert_called_once_with(CLIP)
        for engine in REFERENCE_MODELS:
            r = await self.http.post(
                "/api/studio/render", headers=HEADER, json={**BODY, "engine": engine}
            )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.content, b"RIFF")
            self.assertEqual(r.headers["cache-control"], "no-store")
            self.speech.reference.assert_called_with(
                engine, BODY["text"], "custom", CLIP, BODY["transcript"], tempo=1.0
            )
        self.assertEqual((await self.http.get("/api/dispatcher")).json(), state)
        self.assertIsNone(self.line.call)
        self.line.dispatcher.provider.answer.assert_not_awaited()
        self.assertNotIn(BODY["transcript"], "".join(self.line.inbox.db.iterdump()))

    async def test_trial_styles_are_scoped_to_fish_and_leave_the_phone_untouched(self):
        config = (await self.http.get("/api/dispatcher")).json()
        self.assertNotIn("fish-s2-pro", {m["id"] for m in config["voice_models"]})
        profile = await self.http.post(
            "/api/dispatcher/profile",
            headers={"X-Call-My-Agent": "dispatcher"},
            json={"voice": "mia", "voice_model": "fish-s2-pro"},
        )
        self.assertEqual(profile.status_code, 400)
        path = "/api/studio/render"
        fish = {**BODY, "engine": "fish-s2-pro"}
        for bad in ([1], None, "other", 1, "brisk;extra"):
            res = await self.http.post(path, headers=HEADER, json={**fish, "style": bad})
            self.assertEqual(res.status_code, 400)
        res = await self.http.post(path, headers=HEADER, json={**BODY, "style": "cheerful"})
        self.assertEqual(res.status_code, 400)
        with patch("call_my_agent.speech.studio.shutil.which", return_value=None):
            res = await self.http.post(path, headers=HEADER, json={**fish, "style": "brisk"})
            self.assertEqual(res.status_code, 400)
            models = (await self.http.get("/api/studio")).json()["models"]
            entry = next(m for m in models if m["id"] == "fish-s2-pro")
            self.assertTrue(entry["studio_only"])
            self.assertEqual(set(entry["styles"]), {"cheerful"})
            self.speech.reference.assert_not_called()
            res = await self.http.post(path, headers=HEADER, json={**fish, "style": "cheerful"})
            self.assertEqual(res.status_code, 200)
            self.speech.reference.assert_called_with(
                "fish-s2-pro",
                "[cheerful] " + BODY["text"],
                "custom",
                CLIP,
                BODY["transcript"],
                tempo=1.0,
            )
        with patch("call_my_agent.speech.studio.shutil.which", return_value="/bin/ffmpeg"):
            res = await self.http.post(
                path,
                headers=HEADER,
                json={
                    "engine": "fish-s2-pro",
                    "text": BODY["text"],
                    "style": "brisk",
                    "voice": "mia",
                },
            )
            self.assertEqual(res.status_code, 200)
            self.speech.reference.assert_called_with(
                "fish-s2-pro",
                "[speaking quickly and cheerfully] " + BODY["text"],
                "mia",
                b"",
                "",
                tempo=1.16,
            )
        self.assertEqual((await self.http.get("/api/dispatcher")).json(), config)
        self.assertIsNone(self.line.call)

    async def test_require_local_user_and_prevent_paths_and_active_call(self):
        url = "/api/studio/render"
        for headers in ({}, {**HEADER, "Origin": "https://example.org"}):
            r = await self.http.post(url, headers=headers, json=BODY)
            self.assertEqual(r.status_code, 403)
        for fields in (
            {"engine": "../file"},
            {"voice": "path"},
            {"voice": []},
            {"engine": "piper"},
            {"voice": "mia"},
            {"text": " "},
            {"pcm": "//bad"},
            {"transcript": ""},
            {"transcript": True},
        ):
            r = await self.http.post(url, headers=HEADER, json={**BODY, **fields})
            self.assertEqual(r.status_code, 400)
            self.assertNotIn(BODY["transcript"], r.text)
        self.line.call = Mock(state="connected")
        try:
            r = await self.http.post(url, headers=HEADER, json=BODY)
            self.assertEqual(r.status_code, 409)
        finally:
            self.line.call = None
        self.speech.reference.assert_not_called()

    async def test_voxcpm_can_speak_without_transcript(self):
        r = await self.http.post(
            "/api/studio/render",
            headers=HEADER,
            json={**BODY, "engine": "voxcpm2", "transcript": ""},
        )
        self.assertEqual(r.status_code, 200)
        self.speech.reference.assert_called_once_with(
            "voxcpm2", BODY["text"], "custom", CLIP, "", tempo=1.0
        )

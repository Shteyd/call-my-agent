"""Cold start without a speech cache, a connected account, or a specific desktop OS."""

import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError

import httpx2
from mcp.server.mcpserver.exceptions import ToolError

from call_my_agent import cli, fonts, paths
from call_my_agent.harnesses.mcp_tools import ensure_service
from call_my_agent.server import web_assets
from call_my_agent.speech import generate, models
from tests.voice_fixtures import local_presets


class Installation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.enterContext(contextlib.chdir(self.home))
        self.enterContext(
            patch.dict(
                os.environ,
                CMA_SPEECH_DIR="model cache",
                CMA_DATA_DIR="my data",
                CMA_SECRETS_DIR="private settings",
                DEEPSEEK_API_KEY="unused-for-this-check",
            )
        )

    def test_doctor_has_no_side_effects(self):
        with patch("subprocess.run") as run, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["doctor", "--json"]), 1)
        result = json.loads(out.getvalue())
        self.assertEqual(
            result["checks"], {"web": True, "data": True, "gigaam": False, "piper": False}
        )
        self.assertEqual(Path(result["speech_dir"]), self.home / "model cache")
        self.assertNotIn(os.environ["DEEPSEEK_API_KEY"], out.getvalue())
        self.assertEqual(os.environ["DEEPSEEK_API_KEY"], "unused-for-this-check")
        run.assert_not_called()
        self.assertFalse(list(self.home.iterdir()))

    def test_doctor_detects_a_file_in_place_of_a_writable_directory(self):
        (self.home / "my data").touch()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["doctor", "--json"]), 1)
        self.assertFalse(json.loads(out.getvalue())["checks"]["data"])

    def test_verified_model_repair_is_opt_in_and_atomic(self):
        data = b"expected model"
        manifest = {"example": ("https://example.invalid", hashlib.sha256(data).hexdigest())}
        target = self.home / "example"
        target.write_bytes(b"old")
        with patch("subprocess.run") as run:
            with self.assertRaises(ValueError):
                models.fetch_files(self.home, manifest)
            run.assert_not_called()

            def download(cmd, *, check):
                self.assertTrue(check)
                self.assertEqual(cmd[0:2], ["curl", "-q"])
                self.assertEqual(cmd[cmd.index("--proto-redir") + 1], "=https")
                Path(cmd[-1]).write_bytes(payload)

            run.side_effect = download
            payload = b"bad replacement"
            with self.assertRaises(ValueError):
                models.fetch_files(self.home, manifest, repair=True)
            self.assertEqual(target.read_bytes(), b"old")
            payload = data
            models.fetch_files(self.home, manifest, repair=True)
            models.fetch_files(self.home, manifest, download=False)
            self.assertEqual(run.call_count, 2)
        self.assertEqual(list(self.home.iterdir()), [target])
        self.assertEqual(target.read_bytes(), data)

    def test_environment_port_and_command_line_precedence(self):
        with (
            patch.dict(os.environ, CMA_PORT="17865", CMA_TEXT_ONLY="1"),
            patch.object(cli, "serve") as serve,
        ):
            cli.main([])
            serve.assert_called_once_with(17865, True, None, 5060, 5060)
            cli.main(["serve", "--port", "8976"])
            serve.assert_called_with(8976, True, None, 5060, 5060)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.main(["serve", "--port", "65536"])

    def test_launch_resolves_relative_directories_without_altering_environment(self):
        child = paths.service_env()
        for name in ["CMA_DATA_DIR", "CMA_SPEECH_DIR", "CMA_SECRETS_DIR"]:
            self.assertEqual(child[name], str(self.home / os.environ[name]))
            self.assertFalse(Path(os.environ[name]).is_absolute())

    def test_default_audio_uses_a_locally_available_engine(self):
        for mlx, source, expected in [
            (False, True, "piper"),
            (True, False, "piper"),
            (True, True, "mia"),
        ]:
            with (
                self.subTest(mlx=mlx, source=source),
                local_presets(installed=source),
                patch.object(generate, "Speech") as speech,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                speech.available.return_value = mlx
                speech.return_value.synthesize_as.return_value = b"example"
                self.assertEqual(
                    cli.main(["audio", "Привет", "-o", f"result-{mlx}-{source}.wav"]), 0
                )
                speech.return_value.synthesize_as.assert_called_once_with("Привет", expected)
                speech.return_value.close.assert_called_once()

    def test_cli_handles_a_non_json_error_from_another_server(self):
        response = HTTPError("http://127.0.0.1", 503, "Error", {}, io.BytesIO(b"<html>"))
        with patch("call_my_agent.cli.request.build_opener") as opener:
            opener.return_value.open.side_effect = response
            with self.assertRaisesRegex(cli.PhoneError, "HTTP 503"):
                cli.post(8765, "stop", {}, timeout=1)

    def test_fonts_offline_or_incomplete_use_system_fallback(self):
        cache = paths.speech_dir() / "fonts"
        with patch("subprocess.run") as run:
            self.assertEqual(web_assets(docker=False)["fonts.css"], b"")
            run.assert_not_called()
            self.assertFalse(cache.exists())
            for failure in [subprocess.TimeoutExpired("curl", 5), FileNotFoundError("curl"), None]:
                run.side_effect = failure
                with self.assertLogs(fonts.__name__, level="WARNING"):
                    assets = web_assets(docker=True, download_fonts=True)
                self.assertEqual(assets["fonts.css"], b"")
                self.assertTrue(fonts.FILES.keys().isdisjoint(assets))
                self.assertFalse(list(cache.iterdir()))

    def test_browser_gets_only_verified_fonts_and_reuses_the_cache(self):
        cache = paths.speech_dir() / "fonts"
        data = {name: name.encode() for name in fonts.FILES}
        manifest = {
            name: (path, hashlib.sha256(data[name]).hexdigest())
            for name, (path, _) in fonts.FILES.items()
        }
        requests = []

        def fetch(cmd, *, cwd, timeout, check):
            self.assertTrue(check and timeout > 0)
            for index, arg in enumerate(cmd):
                if arg == "-o":
                    name, url = cmd[index + 1 : index + 3]
                    self.assertEqual(url, "https://fonts.gstatic.com/s/" + manifest[name][0])
                    requests.append(name)
                    (Path(cwd) / name).write_bytes(data[name])

        with patch.object(fonts, "FILES", manifest), patch("subprocess.run", side_effect=fetch):
            first = web_assets(docker=False, download_fonts=True)
            self.assertCountEqual(requests, manifest)
            urls = re.findall(r"url\(([^)]+)\)", first["fonts.css"].decode())
            self.assertCountEqual(urls, ["/" + name for name in manifest])
            for name, expected in data.items():
                self.assertEqual(first[name], expected)
            requests.clear()
            (cache / "private.woff2").write_bytes(b"unrelated")
            self.assertEqual(web_assets(docker=False, download_fonts=True), first)
            self.assertEqual(web_assets(docker=False), first)
            self.assertFalse(requests)
            bad = "onest-latin.woff2"
            (cache / bad).write_bytes(b"corrupt")
            self.assertEqual(web_assets(docker=False)["fonts.css"], b"")
            self.assertEqual(web_assets(docker=False, download_fonts=True), first)
            self.assertEqual(requests, [bad])

    def test_browser_uses_the_service_host_and_includes_the_keypad(self):
        for system, docker, label in [
            ("linux", False, b"Linux"),
            ("darwin", False, b"Mac"),
            ("linux", True, b"Docker"),
        ]:
            with self.subTest(label=label), patch("call_my_agent.server.sys.platform", system):
                files = web_assets(docker=docker)
                for page in ("index", "admin", "dispatcher", "voices"):
                    self.assertIn(b'data-host="' + label + b'"', files[page + ".html"])
                for page in ("index", "admin"):
                    self.assertNotIn(b"<!-- desk-phone -->", files[page + ".html"])
                self.assertIn("runtime.js", files)


class ServiceStart(unittest.IsolatedAsyncioTestCase):
    async def test_port_used_by_another_service(self):
        with patch("httpx2.AsyncClient") as http, patch("subprocess.Popen") as spawn:
            get = http.return_value.__aenter__.return_value.get
            for response in [httpx2.Response(200, content=b"hello"), httpx2.Response(200, json=[])]:
                get.return_value = response
                with self.assertRaisesRegex(ToolError, "Порт занят"):
                    await ensure_service("http://127.0.0.1:8765")
            spawn.assert_not_called()

    async def test_early_process_exit_does_not_retry_for_minutes(self):
        with patch("httpx2.AsyncClient") as http, patch("subprocess.Popen") as spawn:
            client = http.return_value.__aenter__.return_value
            client.get = AsyncMock(side_effect=httpx2.ConnectError("refused"))
            spawn.return_value = Mock()
            spawn.return_value.poll.return_value = 1
            with self.assertRaisesRegex(ToolError, "cma serve"):
                await ensure_service("http://127.0.0.1:8765", wait_seconds=2)
            spawn.assert_called_once()
            self.assertEqual(client.get.call_count, 2)

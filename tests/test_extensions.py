"""Contributors can add a provider and a direct client without changing the phone."""

import argparse
import asyncio
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx2

from call_my_agent.config import Credential
from call_my_agent.harnesses import MCP, DirectHarness, Harness, HarnessRegistry, Orca
from call_my_agent.inbox import RouteError
from call_my_agent.llm import PROVIDERS, Completion, DeepSeek, Provider, create_provider
from call_my_agent.server import create_app


class Offline(Provider):
    model = "offline"

    async def answer(self, messages, search):
        self.request = (messages, search)
        return Completion("Соедини с третьей линией. Запомни это.", remember_turn=True)


class Mailbox(DirectHarness):
    command = "mailbox"
    scheme = "mailbox_id"

    def __init__(self):
        self.incoming = []

    def session_id(self, raw):
        user = raw.removeprefix(self.scheme + ":")
        if not re.fullmatch(r"[a-z]{1,20}", user):
            raise ValueError("Invalid address")
        return f"{self.scheme}:{user}"

    async def deliver(self, session, message):
        self.incoming.append((session, message))

    def run(self, args):
        return args.port


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def test_concrete_classes_required(self):
        for cls in (Provider, Harness, DirectHarness):
            with self.assertRaises(TypeError):
                cls()
        self.assertIsInstance(DeepSeek(), Provider)
        self.assertIsInstance(MCP(), Harness)
        self.assertIsInstance(Orca(), DirectHarness)
        with self.assertRaises(ValueError):
            create_provider("not-installed")

    async def test_alternative_provider_has_no_authority_over_calls_or_notes(self):
        with patch.dict(PROVIDERS, offline=Offline):
            provider = create_provider("offline")
        self.assertTrue(provider.ready)
        self.assertFalse(provider.supports_search)
        with self.assertRaises(RouteError):
            provider.set_key("not-a-real-key")
        app = create_app(provider=provider)
        line = app.state.line
        self.addAsyncCleanup(line.shutdown)
        line.inbox.register("Задача", "3")
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://localhost"
        ) as http:
            cfg = (await http.get("/api/dispatcher")).json()
            self.assertEqual(cfg["model"], "offline")
            self.assertIsNone(cfg["key_variable"])
            self.assertFalse(cfg["supports_search"])
            self.assertTrue(cfg["ready"])
        dialog = line.dispatcher.begin()
        weather = await dialog.plan("Какая погода в Париже?")
        self.assertIn("нет веб-поиска", weather.text)
        self.assertFalse(hasattr(provider, "request"))
        result = await dialog.plan("Как дела?")
        self.assertFalse(provider.request[1])
        self.assertEqual(provider.request[0][-1]["content"], "Как дела?")
        self.assertIsNone(result.route_id)
        dialog.accept("Как дела?", result)
        self.assertFalse(line.dispatcher.notes())
        self.assertEqual(len(dialog.history), 2)
        self.assertFalse(line.dispatcher.begin().history)

    def test_all_providers_share_limits_for_speech_and_links(self):
        answer = Completion(
            "Ответ. [1] https://example.org/ " + "долго " * 200,
            sources=[{"url": "javascript:alert(1)"}] + [{"url": "https://example.org"}] * 10,
        )
        self.assertNotIn("https", answer.text)
        self.assertNotIn("[1]", answer.text)
        self.assertLessEqual(len(answer.text), 320)
        self.assertEqual(len(answer.sources), 5)
        self.assertTrue(all(i["url"].startswith("https://") for i in answer.sources))
        with self.assertRaises(ValueError):
            Completion("  ")


class CredentialTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / ".env"
        self.enterContext(patch.dict(os.environ, {"CMA_SECRETS_DIR": str(self.folder)}, clear=True))

    def write(self, key):
        self.path.write_text(f"DEEPSEEK_API_KEY={key}\nIGNORED_VAR=not-exported\n")
        self.path.chmod(0o600)

    def test_restart_reads_only_selected_secret_and_preserves_literals(self):
        self.assertFalse(create_provider(load_key=True).ready)
        self.write("sk-test-${LITERAL}")
        self.assertFalse(create_provider().ready)
        first = create_provider(load_key=True)
        self.assertEqual(first._credential, Credential("sk-test-${LITERAL}", "file"))
        self.assertNotIn("sk-test", repr(first._credential))
        self.assertNotIn("IGNORED_VAR", os.environ)
        first.set_key("only-in-memory")
        self.assertEqual(first.key_source, "session")
        self.assertNotIn("only-in-memory", self.path.read_text())
        first.set_key("")
        self.assertFalse(first.ready)
        self.assertEqual(create_provider(load_key=True).key_source, "file")

    def test_environment_precedes_file_and_does_not_reach_workers(self):
        self.write("fake-from-file")
        os.environ["DEEPSEEK_API_KEY"] = "fake-from-environment"
        self.assertEqual(create_provider(load_key=True).key_source, "environment")
        self.assertNotIn("DEEPSEEK_API_KEY", os.environ)
        self.assertEqual(create_provider(load_key=True).key_source, "file")
        with patch.dict(PROVIDERS, offline=Offline):
            os.environ["DEEPSEEK_API_KEY"] = "fake-from-environment"
            self.assertEqual(create_provider("offline", load_key=True).key_source, "")
            self.assertNotIn("DEEPSEEK_API_KEY", os.environ)

    async def test_disk_secret_stays_out_of_api_and_database(self):
        self.write("sk-dummy-sensitive")
        app = create_app(provider=create_provider(load_key=True))
        line = app.state.line
        self.addAsyncCleanup(line.shutdown)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://localhost"
        ) as http:
            for path in ("/api/dispatcher", "/api/health", "/api/state", "/dispatcher"):
                response = await http.get(path)
                self.assertNotIn("sk-dummy", response.text)
                if path == "/api/dispatcher":
                    self.assertEqual(response.json()["key_source"], "file")
            for path in ("/.env", "/secrets/.env", "/mia.wav"):
                self.assertEqual((await http.get(path)).status_code, 404)
        self.assertNotIn("sk-dummy", "\n".join(line.inbox.db.iterdump()))

    def test_invalid_file_or_symlink_leaves_local_commands_available(self):
        self.write("invalid-key with spaces")
        with self.assertLogs("call_my_agent.config") as logs:
            self.assertFalse(create_provider(load_key=True).ready)
        self.assertNotIn("invalid-key", " ".join(logs.output))
        self.write("sk-dummy-sensitive")
        self.path.rename(self.folder / "private")
        self.path.symlink_to("private")
        with self.assertLogs("call_my_agent.config"):
            self.assertFalse(create_provider(load_key=True).ready)


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_add_a_second_client_from_cli_through_pairing_and_delivery(self):
        mailbox = Mailbox()
        registry = HarnessRegistry(MCP(), Orca(), mailbox)
        cli = argparse.ArgumentParser()
        registry.register_cli(cli.add_subparsers(dest="cmd"), 8765)
        args = cli.parse_args(["mailbox", "--port", "9001"])
        self.assertIs(args.harness, mailbox)
        self.assertEqual(args.harness.run(args), 9001)
        app = create_app(harnesses=registry)
        line = app.state.line
        self.addAsyncCleanup(line.shutdown)
        key = line.inbox.register("Проект", "1")["line_key"]
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://localhost"
        ) as http:

            async def attach(session, command="mailbox"):
                return await http.post(
                    "/api/mailbox",
                    headers={"X-Call-My-Agent": command},
                    json={"session": session, "action": "attach", "line_key": key},
                )

            self.assertEqual((await attach("bob", "orca")).status_code, 403)
            self.assertEqual((await attach("orca_session_id:abc")).status_code, 400)
            response = await attach("bob")
            self.assertEqual(response.json()["number"], "1")
            self.assertNotIn(key, response.text)
        call = line.dial("1")
        await call.task
        line.reply(call.id, "Проверка", "voice")
        await asyncio.gather(*line.tasks)
        self.assertEqual(len(mailbox.incoming), 1)
        session, message = mailbox.incoming[0]
        self.assertEqual(session, "mailbox_id:bob")
        self.assertEqual(message["text"], "Проверка")
        self.assertNotIn(key, repr(message))
        self.assertTrue(line.inbox.delivered(call.message_id))

    async def test_mismatched_address_or_missing_client_cannot_redirect(self):
        first, second = Mailbox(), Mailbox()
        with self.assertRaises(ValueError):
            HarnessRegistry(first, second)
        second.command = "other"
        with self.assertRaises(ValueError):
            HarnessRegistry(first, second)
        with self.assertRaises(ValueError):
            await HarnessRegistry(first).deliver("unregistered:bob", {})
        with (
            patch.object(first, "session_id", return_value="other:alice"),
            self.assertRaises(ValueError),
        ):
            first.address("bob")
        self.assertEqual(first.incoming, [])

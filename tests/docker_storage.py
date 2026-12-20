"""One real Docker bind mount. No browser, handset or personal database."""

import asyncio
import os
import secrets
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx2
from mcp import Client
from smoke import HOST, ROOT, port

sys.path.insert(0, str(ROOT))
from call_my_agent.inbox import DatabaseInUse, Inbox
from call_my_agent.line import Line


async def exercise(folder):
    project = "cma-storage-" + secrets.token_hex(5)
    number = port()
    marker = folder / ".phone.active"
    keys = folder.parent / "keys"
    keys.mkdir(mode=0o700)
    sample = "sk-docker-test-" + secrets.token_hex(12)
    secret = keys / ".env"
    secret.write_text(f"DEEPSEEK_API_KEY={sample}\n")
    secret.chmod(0o600)

    async def verify_settings():
        async with httpx2.AsyncClient(
            base_url=f"http://{HOST}:{number}", trust_env=False, timeout=30
        ) as http:
            res = await http.get("/api/dispatcher")
            res.raise_for_status()
            state = res.json()
            assert state["ready"] and state["key_source"] == "file"
            assert sample not in res.text
            voices = {v["id"]: v for v in state["voices"]}
            assert "mia" not in voices and not voices["caramel-2-female"]["available"]
            assert not any(v["sample"] for v in voices.values())
            assert voices["kokoro-heart"]["available"]
            studio = (await http.get("/api/studio")).json()
            assert studio["models"] and not any(m["available"] for m in studio["models"])
            assert (await http.get("/studio")).status_code == 200
            assert (await http.get("/mia.mp3")).status_code == 404
            headers = {"X-Call-My-Agent": "dispatcher"}
            if voices["kokoro-heart"]["cached"]:
                wav = await http.post(
                    "/api/dispatcher/audio",
                    json={"voice": "kokoro-heart", "text": "This is a test."},
                    headers=headers,
                )
                wav.raise_for_status()
                assert wav.content.startswith(b"RIFF")
            muted = await http.post("/api/dispatcher/key", json={"key": ""}, headers=headers)
            assert not muted.json()["ready"]
        compose(
            "exec",
            "-T",
            "phone",
            "python",
            "-c",
            "import os, pathlib; assert 'DEEPSEEK_API_KEY' not in os.environ; "
            "assert not pathlib.Path('/app/secrets/.env').exists(); "
            "assert os.statvfs(os.environ['CMA_SECRETS_DIR']).f_flag & os.ST_RDONLY",
        )

    def compose(*args, blocked=False):
        result = subprocess.run(
            ["docker", "compose", "-p", project, *args],
            cwd=ROOT,
            env={
                **os.environ,
                "CMA_PORT": str(number),
                "CMA_DATA_DIR": str(folder),
                "CMA_SECRETS_DIR": str(keys),
                "CMA_LLM_PROVIDER": "deepseek",
            },
            timeout=15 if blocked else 120,
            capture_output=blocked,
            text=True,
            check=not blocked,
        )
        if blocked:
            assert result.returncode != 0 and "Базу линий" in result.stderr, result.stderr

    try:
        with closing(Inbox.open_local(docker=False)) as box:
            key = box.register("Тест", "5")["line_key"]
            line = Line(None, inbox=box)
            call = line.dial("5")
            await call.task
            line.reply(call.id, "Тест очереди", "text")
            line.finish(call)
            wal = (folder / "lines.sqlite3-wal").stat()
            compose("run", "--rm", "--no-deps", "-T", "phone", "serve", "--text-only", blocked=True)
            assert (folder / "lines.sqlite3-wal").stat().st_ino == wal.st_ino
            assert box.directory()[0]["pending"] == 1
            await line.shutdown()
        assert not marker.exists()
        compose("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "90")
        await verify_settings()
        compose(
            "up",
            "-d",
            "--force-recreate",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "90",
        )
        await verify_settings()
        try:
            with closing(Inbox.open_local(docker=False)):
                raise AssertionError("macOS opened the database while Docker owned it")
        except DatabaseInUse:
            pass
        async with Client(f"http://{HOST}:{number}/mcp") as client:
            result = await client.call_tool("receive_message", {"line_key": key, "wait_seconds": 0})
            msg = result.structured_content
            assert msg["text"] == "Тест очереди"
            ack = await client.call_tool(
                "acknowledge_message", {"line_key": key, "message_id": msg["message_id"]}
            )
            assert not ack.is_error
        compose("stop")
        assert not marker.exists()
        with closing(Inbox.open_local(docker=False)) as box:
            assert box.owner(key)["number"] == "5" and not box.directory()[0]["pending"]
            assert box.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        print("Native → Docker → native, both conflicting opens blocked, message acknowledged")
    finally:
        compose("down")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        data = Path(temp) / "data"
        data.mkdir(mode=0o700)
        with patch.dict(os.environ, CMA_DATA_DIR=str(data)):
            asyncio.run(exercise(data))

"""Exercise the built image in its own Compose project with a blank inbox."""

import asyncio
import os
import secrets
import subprocess
import tempfile
from pathlib import Path

import httpx2
import mcp_transports
import web_phone
from mcp import Client, StdioServerParameters
from playwright.async_api import async_playwright, expect
from smoke import HOST, ROOT, port


async def check_restart(url, compose):
    async with (
        httpx2.AsyncClient(base_url=url, trust_env=False) as http,
        async_playwright() as pw,
    ):
        assert (await http.get("/api/ready")).json()["runtime"] == "docker"
        assert (await http.get("/", headers={"Host": "example.org"})).status_code == 403
        assert not (await http.get("/api/state")).json()["lines"]
        for op in ("stop", "desk"):
            res = await http.post("/api/" + op, json={}, headers={"X-Call-My-Agent": op})
            assert res.status_code == 409
            assert any(word in res.json()["error"] for word in ("Docker", "контейнер"))
        prefs = {"voice": "piper", "speed": 1.05, "pause": 1.2, "adaptive": False}
        (await http.post("/api/preferences", json=prefs)).raise_for_status()
        browser = await pw.chromium.launch(
            channel="chrome",
            args=["--mute-audio", "--use-fake-device-for-media-stream"],
        )
        page = await browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.add_init_script("""
            window.notes = [];
            const start = OscillatorNode.prototype.start;
            OscillatorNode.prototype.start = function(...args) {
              notes.push(this.frequency.value);
              return start.apply(this, args);
            };
        """)
        await page.goto(url)
        await page.click("#enable-ring")
        async with asyncio.timeout(5):
            while 660 not in await page.evaluate("window.notes"):
                await asyncio.sleep(0.04)
        assert 880 in await page.evaluate("window.notes")
        await expect(page.locator("#enable-ring")).to_be_hidden()
        async with Client(url + "/mcp") as agent:
            bind = await agent.call_tool("bind_line", {"label": "Тест", "button": 9})
            key = bind.structured_content["line_key"]
            incoming = asyncio.create_task(
                agent.call_tool("call_user", {"question": "Когда?", "line_key": key})
            )
            async with asyncio.timeout(6):
                while (await page.evaluate("window.notes")).count(440) < 2:
                    await asyncio.sleep(0.04)
            await page.uncheck("#in-auto")
            await page.click("#pickup")
            await page.fill("#reply", "Завтра")
            await page.click("#send")
            msg = (await incoming).structured_content
            assert msg["reply"] == "Завтра"
            await page.click("#end")
            await page.wait_for_selector("#done")
        before = (await http.get("/api/state")).json()
        assert before["lines"][0]["pending"] == 1
        await asyncio.to_thread(compose, "stop")
        await page.wait_for_selector("#connection.error")
        await asyncio.to_thread(compose, "up", "-d", "--no-build", "--force-recreate", "--wait")
        await page.wait_for_selector("#connection.online")
        await expect(page.locator("#note")).to_be_hidden()
        await expect(page.locator("#enable-ring")).to_be_hidden()
        after = (await http.get("/api/state")).json()
        assert before["revision"] != after["revision"]
        assert before["lines"] == after["lines"] and after["preferences"] == prefs
        assert not after["call"]
        async with Client(url + "/mcp") as agent:
            params = {"line_key": key, "wait_seconds": 0}
            result = await agent.call_tool("receive_message", params)
            saved = result.structured_content
            assert saved["message_id"] == msg["message_id"] and saved["text"] == "Завтра"
            ack = {"line_key": key, "message_id": saved["message_id"]}
            assert not (await agent.call_tool("acknowledge_message", ack)).is_error
            assert (await agent.call_tool("receive_message", params)).structured_content[
                "status"
            ] == "empty"
        assert not errors, errors
        await browser.close()
        print("Browser bell, reconnect, line key, pending message and settings survived recreation")


def main(folder):
    number = str(port())
    url = f"http://{HOST}:{number}"
    project = "cma-test-" + secrets.token_hex(5)
    data = folder / "data"
    data.mkdir(mode=0o700)
    args = ["compose", "-f", str(ROOT / "compose.yaml"), "-p", project]
    keys = folder / "test-secrets"
    keys.mkdir(mode=0o700)
    env = {
        "CMA_DATA_DIR": str(data),
        "CMA_PORT": number,
        "CMA_SECRETS_DIR": str(keys),
        "CMA_LLM_PROVIDER": "deepseek",
    }

    def compose(*cmd):
        subprocess.run(["docker", *args, *cmd], check=True, env={**os.environ, **env})

    try:
        compose("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "360")
        asyncio.run(check_restart(url, compose))
        assert (data / "lines.sqlite3").is_file()
        local = StdioServerParameters(
            command="docker",
            args=[
                *args,
                "exec",
                "-T",
                "phone",
                "python",
                "-m",
                "call_my_agent",
                "mcp",
                "--port",
                number,
            ],
            env=env,
        )
        asyncio.run(mcp_transports.exercise(int(number), str(data), local))
        # Fresh test database for the full browser suite, including the synthetic microphone.
        compose("down")
        env["CMA_DATA_DIR"] = str(folder / "web")
        (folder / "web").mkdir(mode=0o700)
        compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "45")
        asyncio.run(web_phone.exercise(url, folder, long=False))
    finally:
        compose("down")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        main(Path(temp))

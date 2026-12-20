"""Exercise an untouched page, actual silent macOS playback, UI mute and pickup."""

import asyncio
import subprocess
import sys
import tempfile

from mcp import Client
from playwright.async_api import async_playwright, expect
from smoke import HOST, port, process, wait_for

# This test alone enables the native fallback. Keep both players silent.
SERVER = """
import os,sys
from call_my_agent import ringer
from call_my_agent.__main__ import main
ringer.VOLUME = "0"
os.environ["CMA_MAC_RING"] = "1"
sys.exit(main())
"""


def player(pid):
    return (
        subprocess.run(
            ["pgrep", "-P", str(pid), "-x", "afplay"], capture_output=True, check=False
        ).returncode
        == 0
    )


async def check(url, pid):
    async with Client(url + "/mcp") as agent, async_playwright() as pw:
        browser = await pw.chromium.launch(
            channel="chrome",
            args=[
                "--mute-audio",
                "--autoplay-policy=document-user-activation-required",
                "--disable-features=PreloadMediaEngagementData,MediaEngagementBypassAutoplayPolicies",
            ],
        )
        page = await browser.new_page()
        await page.add_init_script("""
            window.ringStarts = 0;
            const start = OscillatorNode.prototype.start;
            OscillatorNode.prototype.start = function(...args) {
              if (this.frequency.value === 440) ringStarts++;
              return start.apply(this,args);
            };
        """)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        await page.goto(url)
        await page.wait_for_selector("#connection.online")

        async def state():
            r = await page.request.get(url + "/api/state")
            return (await r.json())["call"]

        async def ring():
            return await agent.call_tool(
                "call_user", {"question": "Проверка звонка.", "timeout_seconds": 20}
            )

        async def until(mode):
            async with asyncio.timeout(5):
                while (await state())["ringer"] != mode:
                    await asyncio.sleep(0.05)

        # Some Chrome builds allow localhost playback before interaction.
        # Either player is valid on the first untouched call.
        call = asyncio.create_task(ring())
        await page.wait_for_selector("#pickup")
        await asyncio.sleep(0.75)
        mode = (await state())["ringer"]
        assert mode in {"browser", "mac"}, mode
        if mode == "browser":
            assert await page.evaluate("ringStarts") >= 2
        print("Fresh browser selected", mode)
        await page.click("#incoming .cancel")
        assert (await call).structured_content["status"] == "declined"
        await page.wait_for_selector("#done")

        # Force the other branch deterministically. The first real click
        # still unlocks the original context for subsequent browser checks.
        await page.add_init_script("""
          const Original = window.AudioContext;
          let locked = true;
          window.addEventListener('pointerdown', () => { locked = false; }, {capture:true, once:true});
          window.AudioContext = class extends Original {
            get state() { return locked ? 'suspended' : super.state; }
            resume() { return locked ? new Promise(() => {}) : super.resume(); }
          };
        """)
        await page.reload()
        await page.wait_for_selector("#connection.online")
        call = asyncio.create_task(ring())
        await page.wait_for_selector("#pickup")
        await until("mac")
        async with asyncio.timeout(4):
            while not player(pid):
                await asyncio.sleep(0.05)
        assert await page.evaluate("ringStarts") == 0
        await page.click("#sound")
        await until("muted")
        async with asyncio.timeout(2):
            while player(pid):
                await asyncio.sleep(0.05)
        await page.click("#sound")
        await until("browser")
        assert await page.evaluate("ringStarts") >= 2
        await page.uncheck("#in-auto")
        await page.click("#pickup")
        await page.wait_for_selector("#talk")
        assert not player(pid)
        await page.click("#end")
        assert (await call).structured_content["status"] == "hung_up"
        await page.click("#sound")
        await page.reload()
        await page.wait_for_selector("#connection.online")
        await expect(page.locator("#sound")).to_have_attribute("aria-label", "Включить звук")
        call = asyncio.create_task(ring())
        await page.wait_for_selector("#pickup")
        await asyncio.sleep(0.8)
        assert not player(pid) and await page.evaluate("ringStarts") == 0
        await page.click("#incoming .cancel")
        assert (await call).structured_content["status"] == "declined"
        assert not errors, errors
        print("Cold tab -> silent afplay -> mute -> browser -> pickup -> mute on reload OK")
        await browser.close()


if __name__ == "__main__":
    n = port()
    url = f"http://{HOST}:{n}"
    with (
        tempfile.TemporaryDirectory() as temp,
        process(sys.executable, "-c", SERVER, "serve", "--port", str(n), data_dir=temp) as server,
    ):
        wait_for(server, url)
        asyncio.run(check(url, server.pid))

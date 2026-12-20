"""Exercise the local admin panel with a private test server and a synthetic clip."""

import argparse
import asyncio
import socket
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import uvicorn
from playwright.async_api import async_playwright, expect
from voice_fixtures import local_presets

from call_my_agent.dispatcher import Profile
from call_my_agent.line import Call
from call_my_agent.server import create_app
from call_my_agent.speech import Speech
from call_my_agent.speech.personal import PERSONAL, LineVoice
from call_my_agent.speech.voices import DISPATCHER


async def exercise(url, line, shots=None):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            channel="chrome", headless=True, args=["--mute-audio", "--disable-gpu"]
        )
        page = await browser.new_page(viewport={"width": 1240, "height": 900})
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        async def check_layout(name):
            assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            if shots:
                await page.screenshot(path=shots / (name + ".png"))

        traffic = []
        page.on("request", lambda r: traffic.append(r.url.split("?")[0]))
        await page.goto(url + "/admin")
        await expect(page.locator("#title")).to_have_text("Codex · Этот чат")
        await expect(page.locator("#number")).to_have_text("8")
        await expect(page.locator(".voice-option.checked b")).to_have_text("Диктор")
        await check_layout("admin")
        target = line.inbox.by_number("8")["id"]
        await page.click("#guide")
        await expect(page.locator("#manual")).to_be_visible()
        await page.keyboard.press("Escape")
        await page.click("#speaker")
        await expect(page.locator("#speaker")).to_have_attribute("aria-pressed", "true")
        await page.click("#speaker")
        await page.keyboard.press("6")
        await expect(page.locator("#new-label")).to_be_visible()
        await page.click("#again")
        await expect(page.locator("#number")).to_have_text("8")

        # A handset preview plays in this browser only. Replaying is local.
        await page.click("#handset")
        await expect(page.locator("#device.preview")).to_be_visible()
        await expect(page.locator('[data-preview="personal"]')).to_have_attribute(
            "aria-busy", "false"
        )
        await page.click("#end")
        await expect(page.locator("#device.preview")).to_have_count(0)
        await page.click("#answer")
        await expect(page.locator("#device.preview")).to_be_visible()
        await page.click("#end")
        assert line.speech.preview.call_count == 1
        await page.click("#different")
        await page.click("#listen")
        await expect(page.locator("#device.preview")).to_be_visible()
        assert line.last_browser == 0
        line.call = Call("Входящий", "Чат", "8", "inbox", None, state="ringing", device="desk")
        line.notify()
        try:
            await expect(page.locator("#state-note")).to_contain_text("Идёт звонок")
            await expect(page.locator("#device.preview")).to_have_count(0)
            await expect(page.locator("#listen")).to_be_disabled()
            await page.click('[data-voice="mia"] label')
            await expect(page.locator("#apply")).to_be_disabled()
            assert line.call.state == "ringing" and line.last_browser == 0
            assert line.voice_for(target) == PERSONAL
        finally:
            line.call = None
            line.notify()
        await expect(page.locator("#apply")).to_be_enabled()
        await page.click('[data-key="7"]')
        await page.click("#cancel")
        await expect(page.locator("#number")).to_have_text("8")
        await page.click("#reset-voice")
        await expect(page.locator("#apply")).to_be_hidden()

        await page.click("#find")
        await page.fill("#search", "Мия")
        await page.click('[data-preview="mia"]')
        await expect(page.locator("#device.preview")).to_be_visible()
        await page.click("#end")
        assert line.voice_for(target) == PERSONAL
        await page.click('[data-voice="mia"] label')
        await page.click("#apply")
        await expect(page.locator("#apply")).to_be_hidden()
        assert line.voice_for(target) == "mia" and line.speech.voice_id == PERSONAL
        await page.reload()
        await expect(page.locator(".voice-option.checked b")).to_have_text("Мия")
        await page.click("#inherit")
        await page.click("#apply")
        await expect(page.locator("#apply")).to_be_hidden()
        assert line.voice_for(target) == PERSONAL and not line.library.overrides()
        await page.click('[data-key="#"]')
        await expect(page.locator("#routes button")).to_have_count(10)
        await check_layout("admin-directory")
        await page.click("#routes button:nth-child(5)")
        await page.fill("#new-label", "Проект")
        await page.click("#create-form button")
        await expect(page.locator("#pairing")).to_be_visible()
        previous = await page.locator("#code").text_content()
        await page.click("#pairing .secondary")
        await page.click('[data-page="line"]')
        await page.click("#invite")
        await page.click("#yes")
        await expect(page.locator("#pairing")).to_be_visible()
        code = await page.locator("#code").text_content()
        assert previous and code != previous
        assert line.inbox.claim(code)["number"] == "5"
        await expect(page.locator("#pairing")).to_be_hidden()
        await expect(page.locator("#code")).to_be_empty()
        await page.click('[data-page="line"]')
        await page.fill("#label", "Мой проект")
        await page.click("#rename")
        await expect(page.locator("#title")).to_have_text("Мой проект")
        await page.select_option("#swap", "8")
        await check_layout("admin-line")
        await page.click("#move")
        await page.click("#yes")
        await expect(page.locator("#number")).to_have_text("8")
        assert line.inbox.by_number("5")["id"] == target
        await page.click("#release")
        await page.click("#cancel")
        assert line.inbox.by_number("8")["label"] == "Мой проект"
        await page.click("#release")
        await page.click("#yes")
        await expect(page.locator("#new-label")).to_be_visible()
        assert line.inbox.by_number("8") is None
        await page.click('[data-key="0"]')
        await expect(page.locator("#model")).to_be_visible()
        await check_layout("admin-zero")
        await page.click('[data-voice="personal"] label')
        await expect(page.locator("#model")).to_be_hidden()
        await expect(page.locator("#gender")).to_be_visible()
        await expect(page.locator("#tts-line")).to_have_value("")
        await page.select_option("#gender", "male")
        await page.click("#listen")
        await expect(page.locator("#device.preview")).to_be_visible()
        await expect(page.locator('[data-preview="personal"]')).to_have_attribute(
            "aria-busy", "false"
        )
        assert line.speech.synthesize_as.call_args.args[1:] == (PERSONAL, PERSONAL)
        assert line.dispatcher.profile.voice == "mia"
        line.speech.stream_wav.assert_not_called()
        await page.click("#end")
        await page.select_option("#tts-line", target)
        await expect(page.locator("#voice-options")).to_contain_text("На ПК отправляется текст")
        await check_layout("admin-trained")
        await page.click("#listen")
        await expect(page.locator('[data-preview="personal"]')).to_have_attribute(
            "aria-busy", "false"
        )
        await expect(page.locator("#device.preview")).to_be_visible()
        assert line.speech.stream_wav.await_args.args[1:] == (target, PERSONAL)
        await page.click("#end")
        await page.click("#apply")
        await expect(page.locator("#apply")).to_be_hidden()
        assert line.dispatcher.profile.voice == PERSONAL
        assert line.dispatcher.profile.gender == "male"
        assert line.dispatcher.profile.tts_line == target
        assert line.dispatcher.profile.name == "Вера" and line.dispatcher.profile.role == "Моя роль"
        await page.goto(url + "/dispatcher")
        await expect(page.locator("#voice")).to_have_value(PERSONAL)
        await expect(page.locator("#gender")).to_have_value("male")
        await expect(page.locator("#tts-line")).to_have_value(target)
        await page.goto(url + "/voices?line=dispatcher")
        await expect(page.locator("#current")).to_have_text("Диктор")
        await page.goto(url + "/admin?line=0")
        await expect(page.locator("#host")).to_contain_text("ПК")
        await page.click('[data-voice="sofi"] label')
        await expect(page.locator("#tts-line")).to_be_hidden()
        await page.select_option("#gender", "auto")
        await page.select_option("#model", "omnivoice")
        await page.click("#listen")
        await expect(page.locator("#device.preview")).to_be_visible()
        await expect(page.locator('[data-preview="sofi"]')).to_have_attribute("aria-busy", "false")
        assert line.speech.synthesize_as.call_args.args[1:] == ("sofi", "omnivoice")
        await page.click("#end")
        assert line.dispatcher.profile.voice == PERSONAL
        await page.click("#apply")
        await expect(page.locator("#apply")).to_be_hidden()
        assert line.dispatcher.profile.voice == "sofi"
        assert not line.dispatcher.profile.tts_line
        assert line.dispatcher.profile.engine == "omnivoice"
        await page.click('[data-page="line"]')
        await page.fill("#dispatcher-name", "Лена")
        await page.click("#save-zero")
        await expect(page.locator("#status")).to_contain_text("Лена")
        assert line.dispatcher.profile.role == "Моя роль"
        await page.click('[data-key="*"]')
        await page.select_option("#default-voice", "piper")
        await page.click("#adaptive")
        await check_layout("admin-general")
        await page.click("#save-default")
        await expect(page.locator("#save-default")).to_be_disabled()
        await expect(page.locator("#state-note")).to_be_hidden()
        assert line.speech.voice_id == "piper"
        await page.click('[data-key="5"]')
        await page.set_viewport_size({"width": 375, "height": 812})
        await expect(page.locator("#number")).to_have_text("5")
        await check_layout("admin-small")
        await page.set_viewport_size({"width": 320, "height": 750})
        await check_layout("admin-tiny")
        await page.click('[data-voice="mia"] label')
        # A second tab can rename the same chat but cannot overwrite this draft.
        other = await browser.new_page()
        other.set_default_timeout(5000)
        await other.goto(url + "/admin?line=5")
        await expect(other.locator("#number")).to_have_text("5")
        await other.click('[data-page="line"]')
        await other.fill("#label", "Новое имя")
        await other.click("#rename")
        await expect(other.locator("#title")).to_have_text("Новое имя")
        await other.close()
        await page.bring_to_front()
        await expect(page.locator("#state-note")).to_contain_text("изменились")
        await expect(page.locator("#apply")).to_be_disabled()
        await expect(page.locator(".voice-option.checked b")).to_have_text("Мия")
        assert line.voice_for(target) == "piper"
        await page.click("#refresh")
        await page.click("#yes")
        await expect(page.locator("#title")).to_have_text("Новое имя")
        assert not any(x.endswith(("/api/dial", "/api/state", "/api/hangup")) for x in traffic)
        assert not errors, errors
        assert line.call is None
        await browser.close()
        print(
            "Admin preview, voice and line edits, pairing, swaps, dispatcher, settings, stale tab and layouts OK."
        )


async def check(shots):
    with (
        socket.socket() as sock,
        tempfile.TemporaryDirectory() as folder,
        local_presets(),
        patch.object(Speech, "available", return_value=True),
        patch("call_my_agent.speech.relay.active", return_value=True),
    ):
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        clip, words = DISPATCHER["mia"].reference
        speech = Speech(Path(folder), calls=False)
        speech.cached = Mock(return_value=True)
        speech.prepare_engine = Mock()
        speech.recognize = Mock(return_value=words)
        speech._request = Mock(return_value=clip.read_bytes())
        speech.personal = LineVoice("Диктор", Path("unused"), {})
        speech.trained[PERSONAL] = speech.personal
        speech.set_saved({})
        speech.voice_id = PERSONAL
        speech.prepare_voice = Mock()
        speech.preview = Mock(return_value=clip.read_bytes())
        speech.synthesize_as = Mock(return_value=clip.read_bytes())
        speech.stream_wav = AsyncMock(return_value=clip.read_bytes())
        app = create_app(speech=speech, port=port)
        line = app.state.line
        info = line.inbox.register("Codex · Этот чат", "8")
        line.inbox.attach("test-chat", info["line_key"])
        line.dispatcher.save(Profile(enabled=True, voice="mia", role="Моя роль"))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        worker = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(4):
                while not server.started:
                    if worker.done():
                        await worker
                        raise RuntimeError("No test server")
                    await asyncio.sleep(0.01)
            await exercise(f"http://127.0.0.1:{port}", line, shots)
        finally:
            server.should_exit = True
            await worker


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shots", type=Path, help="Existing folder for test screenshots")
    asyncio.run(check(parser.parse_args().shots))

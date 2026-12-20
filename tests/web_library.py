"""Exercise the local voice UI with a private test server and a synthetic clip."""

import argparse
import asyncio
import socket
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import uvicorn
from playwright.async_api import async_playwright, expect
from voice_fixtures import local_presets, write_tone

from call_my_agent.server import create_app
from call_my_agent.speech import Speech
from call_my_agent.speech.personal import PERSONAL, LineVoice


async def exercise(url, line, clip, shots=None):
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

        await page.goto(url + "/studio")
        await expect(page.locator("#own")).to_be_visible()
        await expect(page.locator("#preset")).to_be_hidden()
        await page.set_input_files("#file", clip)
        await page.wait_for_selector("#clip")
        await page.fill("#clip-name", "Алексей")
        await page.select_option("#clip-model", "fish-s2-pro")
        await page.select_option("#clip-style", "cheerful")
        assert not line.library.saved
        await page.click("#save-clip")
        await page.wait_for_selector("#clip-saved")
        key = next(iter(line.library.saved))
        assert line.library.saved[key].style == "cheerful"
        assert line.library.saved[key].transcript == "Тестовый фрагмент."
        assert line.speech.voice_id == "piper"
        await page.click("#open-clip")
        await expect(page.locator("#list .voice").first).to_contain_text("Алексей")
        await expect(page.locator("#list .voice").first).to_contain_text("Озвучка на Mac")
        await check_layout("library")
        await page.fill("#text", "Проверяю голос.")
        await page.click(".recent .play")
        await expect(page.locator(".recent .play")).to_have_attribute("aria-pressed", "true")
        await page.click(".recent .play")
        await page.click('[data-filter="mine"]')
        await expect(page.locator("#list .voice")).to_have_count(1)
        await page.fill("#query", "Нет такого имени")
        await expect(page.locator("#empty")).to_be_visible()
        await page.fill("#query", "")
        target = line.inbox.by_number("8")["id"]
        await page.select_option("#target", target)
        await page.click(".voice .pick")
        await expect(page.locator("#current")).to_have_text("Алексей")
        await expect(page.locator("#processing")).to_be_visible()
        await expect(page.locator("#voice-host")).to_have_text("Mac")
        await expect(page.locator("#mic-host")).to_have_text("ПК")
        assert line.voice_for(target) == key and line.speech.voice_id == "piper"
        await page.reload()
        await page.select_option("#target", target)
        await expect(page.locator("#current")).to_have_text("Алексей")
        await page.click(".current .edit")
        await expect(page.locator("#delete")).to_be_disabled()
        await page.fill("#name", "Тестовое имя для длинного голоса")
        await page.click('#edit [type="submit"]')
        await expect(page.locator("#current")).to_contain_text("Тестовое имя")
        await page.set_viewport_size({"width": 375, "height": 812})
        await check_layout("library-small")
        await page.click("#inherit")
        await expect(page.locator("#current")).to_have_text("Дмитрий")
        await page.select_option("#target", "dispatcher")
        await page.click(".mine .pick")
        await expect(page.locator("#voice")).to_have_value(key)
        assert line.dispatcher.profile.voice == "F5"
        await page.goto(url + "/voices")
        await page.click(".mine .edit")
        page.once("dialog", lambda dialog: asyncio.create_task(dialog.accept()))
        await page.click("#delete")
        await expect(page.locator(".mine")).to_have_count(0)
        assert not line.library.saved
        line.speech.personal = LineVoice("Проверка ПК", Path("unused"), {})
        line.speech.trained[PERSONAL] = line.speech.personal
        line.speech.set_saved({})
        await page.reload()
        await page.select_option("#target", target)
        await page.click(".mine .pick")
        await expect(page.locator("#voice-host")).to_have_text("ПК")
        await expect(page.locator("#mic-host")).to_have_text("ПК")
        await check_layout("paired")
        await page.click("#inherit")
        await expect(page.locator("#voice-host")).to_have_text("Mac")
        await page.set_viewport_size({"width": 1240, "height": 900})
        await page.goto(url + "/dispatcher")
        await page.wait_for_selector("#controls")
        await expect(page.locator("#voices")).to_be_hidden()
        await expect(page.locator("#samples audio")).to_have_count(0)
        await expect(page.locator("#listen")).to_be_enabled()
        await page.click("label.switch")
        await page.click("#save")
        await expect(page.locator("#state")).to_have_text("Сохранено")
        assert line.dispatcher.profile.enabled
        await page.fill("#question", "Создай линию 4 с названием Клиент")
        await page.click("#test button")
        await expect(page.locator("#answer")).to_contain_text("В режиме проверки линии не меняются")
        assert not line.inbox.by_number("4")
        await check_layout("directory")
        await page.evaluate("localStorage.setItem('cma-muted','1')")
        await page.click("#call-zero")
        await expect(page.locator("#selected-name")).to_have_text("Вера")
        await page.click("#lift-selected")
        await expect(page.locator("#question")).to_contain_text("Слушаю")

        async def ask(text, answer):
            await page.fill("#reply", text)
            await page.click("#send")
            await expect(page.locator("#question")).to_contain_text(answer)

        await ask("Какие у нас есть линии?", "Проект")
        await ask("Создай линию четыре с названием Клиент", "Скажи да или нет")
        await ask("Да", "создана")
        assert line.inbox.by_number("4")["label"] == "Клиент"
        await page.click('[data-key="8"]')
        await expect(page.locator("#talk-name")).to_have_text("Проект")
        await page.click("#back-to-dispatcher")
        await expect(page.locator("#question")).to_contain_text("Слушаю")
        await page.click('[data-key="#"]')
        await expect(page.locator("#done-title")).to_have_text("Звонок завершён")
        assert line.call.state == "received" and not line.call.dialogue
        await page.goto(url + "/dispatcher")
        await page.click("#directory li:first-child a")
        await expect(page.locator("#editor-title")).to_have_text("Линия 4")
        await page.click("#editor-code")
        await expect(page.locator("#invite-code")).to_be_visible()
        code = await page.locator("#invite-code").text_content()
        assert line.inbox.claim(code)["number"] == "4"
        await expect(page.locator("#line-editor")).to_be_hidden()
        await page.click("#check-line")
        await expect(page.locator("#talk-name")).to_have_text("Проверка связи")
        await page.click("#end")
        print(
            "Voice commands preview, web zero, actual creation, transfer and return, hangup, MCP pairing and echo OK."
        )
        assert not errors, errors
        await browser.close()
        print(
            "Import, speech, comparison, assignment, reload, rename, transfer to profile, deletion and responsive layouts OK."
        )


async def check(shots):
    with (
        socket.socket() as sock,
        tempfile.TemporaryDirectory() as folder,
        local_presets(installed=False),
        patch.object(Speech, "available", return_value=True),
        patch("call_my_agent.speech.relay.active", return_value=True),
    ):
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        clip = write_tone(Path(folder) / "upload.wav")
        speech = Speech(Path(folder), calls=False)
        speech.cached = Mock(return_value=True)
        speech.prepare_engine = Mock()
        speech.recognize = Mock(return_value="Тестовый фрагмент.")
        speech._request = Mock(return_value=clip.read_bytes())
        app = create_app(speech=speech, port=port)
        line = app.state.line
        line.inbox.register("Проект", "8")
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        worker = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(4):
                while not server.started:
                    if worker.done():
                        await worker
                        raise RuntimeError("No test server")
                    await asyncio.sleep(0.01)
            await exercise(f"http://127.0.0.1:{port}", line, clip, shots)
        finally:
            server.should_exit = True
            await worker


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shots", type=Path, help="Existing folder for test screenshots")
    asyncio.run(check(parser.parse_args().shots))

"""Exercise the phone UI, persistent lines and a real MCP client on an isolated port."""

import argparse
import asyncio
import subprocess
import tempfile
import wave
from pathlib import Path

from mcp import Client
from playwright.async_api import async_playwright, expect
from smoke import HOST, fixture, port, process, wait_for


def sample(folder, long):
    if not long:
        return fixture(folder, 48000, 0.45)
    text = (
        "В самом начале мы решили поехать на море. Взяли с собой палатку и купили билеты. "
        "Мы успели на первый поезд. За окном тянулись зелёные поля, вдалеке виднелись горы. "
        "Сначала мы решили выпить по чашке горячего чая, а затем немного отдохнуть. "
        "Вскоре в окно стало видно море. По выходе из вагона мы купили в магазине свежие "
        "фрукты, овощи и бутылку воды. К вечеру мы поставили палатку на берегу и стали "
        "смотреть на закат. В самом конце мы увидели красный маяк."
    )
    path = folder / "long.wav"
    subprocess.run(
        [
            "say",
            "-v",
            "Milena",
            "-o",
            path,
            "--file-format=WAVE",
            "--data-format=LEI16@48000",
            text,
        ],
        check=True,
    )
    with wave.open(str(path)) as source:
        params = source.getparams()
        assert params.nframes > params.framerate * 25
        audio = source.readframes(params.nframes)
    with wave.open(str(path), "wb") as out:
        out.setparams(params)
        out.writeframes(audio + bytes(params.framerate * 6))
    return path


async def exercise(url, folder, long):
    mic = sample(folder, long)
    async with Client(url + "/mcp", read_timeout_seconds=110) as agent, async_playwright() as pw:

        async def tool(name, **fields):
            r = await agent.call_tool(name, fields)
            if r.is_error:
                raise RuntimeError(r.content[0].text)
            return r.structured_content

        browser = await pw.chromium.launch(
            channel="chrome",
            args=[
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                "--use-file-for-fake-audio-capture=" + str(mic),
                "--mute-audio",
            ],
        )
        context = await browser.new_context(viewport={"width": 1280, "height": 780})
        page = await context.new_page()
        page.set_default_timeout(16000)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        await page.add_init_script("""
          const RealContext = window.AudioContext;
          window.AudioContext = class extends RealContext {
            constructor(...args) { super(...args); window.phoneAudio = this; }
          };
        """)
        recognition = []
        page.on(
            "request",
            lambda req: (
                recognition.append(req.url)
                if req.url.endswith(("/warm", "/chunk", "/probe"))
                else None
            ),
        )
        click = page.click
        wait = page.wait_for_selector

        async def press(key):
            await page.click(f'[data-key="{key}"]')

        async def wait_audio(expected):
            async with asyncio.timeout(6):
                while await page.evaluate("window.phoneAudio?.state") != expected:
                    await asyncio.sleep(0.05)

        await page.goto(url)
        await wait("#connection.online")
        for digit in range(10):
            await press(digit)
            await expect(page.locator("#dial-title")).to_have_text(f"Линия {digit}")
        await press("*")
        await click("#sound")
        await click("#speaker")
        await click("#help")
        await click("#close")
        await click("#voices")
        choices = await page.locator(".sample input").evaluate_all(
            "items => items.map(i => i.value)"
        )
        assert {"M2", "M4", "F1", "F5", "piper"} <= set(choices)
        assert len(choices) == len(set(choices))
        piper = page.locator(".sample").filter(has=page.locator('input[value="piper"]'))
        async with page.expect_response("**/api/preview") as preview:
            await piper.locator("button").click()
        wav = await (await preview.value).body()
        assert wav.startswith(b"RIFF") and len(wav) > 32000
        await piper.locator("label").click()
        await expect(page.locator("#adaptive")).to_be_checked()
        await page.uncheck("#adaptive")
        await page.locator("#pause").press("ArrowRight")
        await click("#voice-save")
        await expect(page.locator("#voice-name")).to_have_text("Дмитрий")
        await page.reload()
        await click("#voices")
        assert await page.input_value("#pause") == "1.1"
        await expect(page.locator("#adaptive")).not_to_be_checked()
        await page.check("#adaptive")
        await click("#voice-save")
        await wait("#voice-picker", state="hidden")
        other = await page.context.new_page()
        other.on("pageerror", lambda err: errors.append(str(err)))
        other_audio = []
        other.on(
            "request",
            lambda req: other_audio.append(req.url) if req.url.endswith("/audio") else None,
        )
        await other.goto(url)
        await other.click("#help")
        await other.click("#close")
        await page.bring_to_front()
        await click("#trigger")
        await click("#pickup")
        await other.wait_for_selector("#take-over")
        assert not other_audio, "Another tab played the call"
        await other.click("#take-over")
        await wait("#take-over")
        await expect(other.locator("#reply")).to_be_visible()
        await other.fill("#reply", "Ответ со второй вкладки")
        await other.click("#send")
        await wait("#done")
        await expect(page.locator("#done-reply")).to_have_text("Ответ со второй вкладки")
        await other.close()
        await page.bring_to_front()
        await click("#reset")
        print("Two browser tabs, one audio path and explicit transfer OK")
        await click("#check-line")
        await wait("#talk")
        for key in "12*3#":
            await press(key)
        await wait("#done")
        await expect(page.locator("#done-reply")).to_have_text("13")
        assert not recognition, "Keyboard use loaded the recognizer"
        await click("#reset")
        print("All digits, echo, keypad and voice settings OK")

        await click("#lines-tab")
        await click("#new-line")
        await page.check('#slot-list input[value="5"]')
        await page.fill("#line-name", "Тест")
        await click("#editor-save")
        await wait("#invite-code")
        code = await page.inner_text("#invite-code")
        await click("#invite-done")
        await wait('[data-key="5"].available')
        await press(5)
        await click("#handset")
        await wait("#meter")
        await press(8)
        await press("#")
        await wait("#awaiting")
        await wait_audio("suspended")
        await click("#end")
        await wait("#done")
        await click("#lines-tab")
        await page.select_option(".route select", "6")
        await wait('[data-key="6"].available')
        owner = await tool("claim_line", code=code)
        key = owner["line_key"]
        assert owner["number"] == "6"
        assert (await agent.call_tool("claim_line", {"code": code})).is_error
        msg = await tool("receive_message", line_key=key, wait_seconds=0)
        assert msg["text"] == "8"
        ack = await tool(
            "acknowledge_message",
            line_key=key,
            message_id=msg["message_id"],
            response="Принято. До связи!",
            end_call=True,
        )
        assert not ack["live"]
        await click("#main-tab")
        await click("#pending-reply")
        await wait("#talk")
        await wait("#done")
        await wait_audio("suspended")
        print(
            "Created a line, interrupted recording with a digit, moved and paired, played stored reply"
        )

        task = asyncio.create_task(
            tool("call_user", line_key=key, question="Привет! Как меня слышно?", timeout_seconds=85)
        )
        await wait("#pickup")
        await wait_audio("running")
        if not long:
            # Simulate switching away while the greeting plays. The hidden tab
            # must not open the microphone and must not silently lose its turn.
            await page.evaluate(
                "Object.defineProperty(document, 'hidden', {configurable:true, value:true}); void 0"
            )
        await click("#pickup")
        if not long:
            await expect(page.locator("#listen span")).to_have_text("Остановить")
            await expect(page.locator("#listen span")).to_have_text("Повторить")
            await expect(page.locator("#meter")).not_to_be_visible()
            await page.evaluate(
                "delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))"
            )
        await wait("#meter")
        if long:
            await page.wait_for_selector("#partial", timeout=27000)
        msg = await task
        assert msg["status"] == "answered" and msg["method"] == "voice", msg
        assert any(item.endswith("/warm") for item in recognition)
        if not long:
            assert len([item for item in recognition if item.endswith("/probe")]) <= 1
        transcript = msg["reply"].lower()
        if long:
            assert "начале" in transcript and "маяк" in transcript and len(transcript) > 400, (
                transcript
            )
        else:
            assert "черновик" in transcript
        await wait("#awaiting")
        await wait_audio("suspended")
        progress = {
            "line_key": key,
            "message_id": msg["message_id"],
            "text": "Сейчас проверю погоду.",
        }
        async with page.expect_response("**/audio?progress=*") as sound:
            assert (await tool("speak_progress", **progress))["status"] == "accepted"
        assert (await sound.value).ok
        await wait_audio("running")
        async with asyncio.timeout(7):
            while True:
                snapshot = await (await page.request.get(url + "/api/state")).json()
                if snapshot["call"]["progress_playback"] == "finished":
                    break
                await asyncio.sleep(0.05)
        await expect(page.locator("#wait-note")).to_have_text(progress["text"])
        assert (await tool("speak_progress", **progress))["status"] == "already_sent"
        await expect(page.locator("#meter")).not_to_be_visible()
        await expect(page.locator("#callback")).to_be_visible()
        ack = await tool(
            "acknowledge_message",
            line_key=key,
            message_id=msg["message_id"],
            response="Хорошо, а сколько минут?",
            end_call=False,
        )
        assert ack["live"]
        await wait("#meter")
        await press(7)
        await click("#answer")
        msg = await tool("receive_message", line_key=key, wait_seconds=3)
        assert msg["text"] == "7"
        await tool(
            "acknowledge_message",
            line_key=key,
            message_id=msg["message_id"],
            response="Принято, пока!",
            end_call=True,
        )
        await expect(page.locator("#question")).to_have_text("Принято, пока!")
        await expect(page.locator("#meter")).not_to_be_visible()
        await wait("#done")
        print(
            "MCP caller, automatic microphone,",
            len(transcript),
            "chars, second turn, automatic goodbye",
        )

        await click("#again")
        await wait("#talk")
        await press("4")
        await press("#")
        await wait("#callback")
        msg = await tool("receive_message", line_key=key, wait_seconds=3)
        assert msg["text"] == "4"
        await click("#callback")
        await wait("#done")
        await expect(page.locator("#done-title")).to_have_text("Ждём обратного звонка")
        await wait_audio("suspended")
        phrase = (
            "Все четыре проверки прошли. Можно продолжать работу в этой ветке. "
            "Я оставил подробности в чате. До связи!"
        )
        callback = await tool(
            "acknowledge_message",
            line_key=key,
            message_id=msg["message_id"],
            response=phrase,
            end_call=True,
        )
        assert callback["callback"] and not callback["live"]
        parts = []
        page.on("response", lambda res: parts.append(res.status) if "part=" in res.url else None)
        await wait_audio("running")
        await click("#pickup")
        await expect(page.locator("#question")).to_have_text(phrase)
        await page.wait_for_selector("#done", timeout=25000)
        assert len(parts) >= 2 and set(parts) == {200}, parts
        print("Requested callback with multi-part audio and automatic goodbye OK")
        await click("#history-tab")
        await click("#clear")
        await wait("#empty")
        await click("#back")
        await click("#lines-tab")
        await click(".edit-line")
        await page.fill("#line-name", "Переименовано")
        await click("#editor-save")
        await wait('select[aria-label="Кнопка для Переименовано"]')
        await click(".edit-line")
        await click("#editor-release")
        await click("#release-now")
        await page.wait_for_selector('[data-key="6"].available', state="detached")
        assert not errors, errors
        print("Redial, history, rename, release OK")
        await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--long", action="store_true")
    args = parser.parse_args()
    number = port()
    base = f"http://{HOST}:{number}"
    with (
        tempfile.TemporaryDirectory() as temp,
        process("./cma", "serve", "--port", str(number), data_dir=temp) as server,
    ):
        wait_for(server, base)
        asyncio.run(exercise(base, Path(temp), args.long))

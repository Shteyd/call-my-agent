"""End-to-end checks on macOS. Only synthetic audio and loopback sockets."""

import argparse
import contextlib
import json
import os
import socket
import subprocess
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PHONE = ROOT / ".local" / "pjsua-test"
HOST = "127.0.0.1"


def port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def process(*args, data_dir=None, **kwargs):
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("DEEPSEEK_API_KEY", None)
    env["CMA_LLM_PROVIDER"] = "deepseek"
    if data_dir:
        env["CMA_SECRETS_DIR"] = str(Path(data_dir) / "test-secrets")
    env["CMA_MAC_RING"] = "0"  # Synthetic calls must never make the user's Mac ring.
    if data_dir:
        env["CMA_DATA_DIR"] = str(data_dir)
    child = subprocess.Popen(args, cwd=ROOT, env=env, **kwargs)
    try:
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def fixture(folder, rate, delay, phrase="Подготовь черновик и позвони позже."):
    path = folder / "reply.wav"
    subprocess.run(
        [
            "say",
            "-v",
            "Milena",
            phrase,
            "-o",
            path,
            "--file-format=WAVE",
            f"--data-format=LEI16@{rate}",
        ],
        check=True,
    )
    with wave.open(str(path)) as source:
        frames = source.readframes(source.getnframes())
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        output.writeframes(bytes(round(delay * rate) * 2) + frames + bytes(6 * rate))
    return path


def wait_for(server, url, status=None):
    for _ in range(150):
        if server.poll() is not None:
            raise RuntimeError("Сервер остановился")
        try:
            with urllib.request.urlopen(url + "/api/state", timeout=2) as response:
                state = json.load(response)
            if not state["speech"]:
                raise RuntimeError("Для теста нужны модели речи")
            if not status or (state["call"] or {}).get("status") == status:
                return state
        except OSError:
            pass
        time.sleep(0.08)
    raise TimeoutError(status)


def caller(web_port):
    return process(
        "./cma",
        "ask",
        "Когда мне перезвонить?",
        "--port",
        str(web_port),
        "--timeout",
        "25",
        stdout=subprocess.PIPE,
    )


def result(child, method, device):
    response = json.loads(child.communicate(timeout=10)[0])
    assert response["method"] == method and response["device"] == device, response
    if method == "voice":
        assert "черновик" in response["reply"].lower(), response
    else:
        assert response["reply"] == "13", response
    print(response)


def browser_test(folder, url, web_port):
    from playwright.sync_api import expect, sync_playwright

    wav = fixture(folder, 48000, 0.4)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome",
            args=[
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                "--use-file-for-fake-audio-capture=" + str(wav),
                "--mute-audio",
            ],
        )
        page = browser.new_page(viewport={"width": 1280, "height": 760})
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url)
        page.click("#trigger")
        page.wait_for_selector("#device.ringing")
        page.click("#handset")
        expect(page.locator("#listen")).to_have_text("Остановить")
        for key in "12*3#":
            page.click(f'[data-key="{key}"]')
        expect(page.locator("#done-reply")).to_have_text("13")
        page.click("#reset")
        with caller(web_port) as client:
            page.wait_for_selector("#device.ringing")
            page.uncheck("#in-auto")
            page.click("#pickup")
            page.click("#record")
            expect(page.locator("#rec-time")).to_have_text("00:03")
            page.click("#record")
            expect(page.locator("#send")).to_be_enabled()
            page.click("#send")
            result(client, "voice", "web")
        page.click("#history-tab")
        expect(page.locator("details")).to_have_count(2)
        page.click("#back")
        page.click("#reset")
        page.set_viewport_size({"width": 390, "height": 844})
        page.click("#handset")
        page.keyboard.press("3")
        expect(page.locator("#talk-name")).to_have_text("Редактор")
        page.reload()
        page.wait_for_selector("#talk")
        page.keyboard.press("Escape")
        expect(page.locator("#done-title")).to_have_text("Звонок завершён")
        assert not errors, errors
        browser.close()


def desk_test(folder, server, url, web_port, sip_port):
    wav = fixture(folder, 16000, 3.1)
    for keys, method in [("#", "voice"), ("12*3#", "keypad")]:
        log = folder / f"{method}.log"
        with (
            log.open("wb") as out,
            process(
                PHONE,
                "--null-audio",
                "--no-color",
                "--no-tcp",
                "--ip-addr=" + HOST,
                "--bound-addr=" + HOST,
                "--id=sip:101@" + HOST,
                f"--local-port={sip_port}",
                "--clock-rate=16000",
                "--auto-answer=200",
                "--auto-play",
                "--no-vad",
                "--play-file=" + str(wav),
                "--no-tones",
                "--rtp-port=0",
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=subprocess.STDOUT,
            ) as phone,
        ):
            time.sleep(0.4)
            assert phone.poll() is None, log.read_text()[-600:]
            with caller(web_port) as client:
                state = wait_for(server, url, "connected")
                assert state["call"]["device"] == "desk"
                time.sleep(5.9 if method == "voice" else 0.5)
                phone.stdin.write(f"#\n{keys}\n".encode())
                phone.stdin.flush()
                result(client, method, "desk")
            phone.stdin.write(b"q\n")
            phone.stdin.flush()
            phone.wait(5)
        assert "G722" in log.read_text()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--sip", action="store_true", help="Use a simulated direct IP phone")
    args = cli.parse_args()
    web_port, sip_port = port(), port(socket.SOCK_DGRAM)
    url = f"http://{HOST}:{web_port}"
    flags = []
    if args.sip:
        if not PHONE.exists():
            subprocess.run([ROOT / "sip/build.sh", "--test-phone"], check=True)
        flags = [
            "--desk",
            HOST,
            "--sip-port",
            str(sip_port),
            "--listen-port",
            str(port(socket.SOCK_DGRAM)),
        ]
    with (
        tempfile.TemporaryDirectory() as temp,
        process(
            "./cma",
            "serve",
            "--port",
            str(web_port),
            *flags,
            data_dir=temp,
        ) as server,
    ):
        wait_for(server, url)
        if args.sip:
            desk_test(Path(temp), server, url, web_port, sip_port)
        else:
            browser_test(Path(temp), url, web_port)


if __name__ == "__main__":
    main()

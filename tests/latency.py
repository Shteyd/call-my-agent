"""Measure a local phone round trip with Chrome, synthetic speech and an immediate MCP reply."""

import argparse
import asyncio
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

from mcp import Client
from playwright.async_api import async_playwright
from smoke import HOST, fixture, port, process, wait_for

# One monotonic clock, from the last sufficiently loud mic frame to WebAudio scheduling.
# Ignore oscillators (keypad, chime), offline resamplers and leading silence in the WAV.
PROBE = """
window.trace = {};
const Node = window.AudioWorkletNode;
window.AudioWorkletNode = class extends Node {
  constructor(...args) {
    super(...args);
    this.port.addEventListener('message', ({data}) => {
      if (!ArrayBuffer.isView(data) || trace.sent) return;
      let power = 0;
      for (const x of data) power += x*x;
      if (power/data.length > 0.008**2) trace.voice = performance.now();
    });
  }
};
const start = AudioBufferSourceNode.prototype.start;
AudioBufferSourceNode.prototype.start = function(when, ...args) {
  if (trace.sent && this.context instanceof AudioContext && !trace.audio &&
       document.querySelector('#question')?.textContent.startsWith('Получилось')) {
    const sample = this.buffer.getChannelData(0).findIndex(x => Math.abs(x) > .01);
    if (sample >= 0) trace.audio = performance.now() +
      1000 * (Math.max(0, (when||0)-this.context.currentTime) + sample/this.buffer.sampleRate);
  }
  return start.call(this, when, ...args);
};
const request = window.fetch;
window.fetch = async function(url, options) {
  if (url.endsWith('/reply')) {
    trace.sent = performance.now();
    trace.wall = performance.timeOrigin + trace.sent;
  }
  if (url.endsWith('/chunk') || url.endsWith('/probe')) trace.decode = performance.now();
  return request.call(this,url,options);
};
"""


async def cpu_samples(pid, browser, done):
    """Measure only the isolated phone server, speech worker and test Chrome instance."""
    import psutil

    cores = os.cpu_count()
    parent = psutil.Process(pid)
    session = await browser.new_browser_cdp_session()
    rows = []
    children = []
    while not done.is_set():
        if not children or not children[0].is_running():
            children = parent.children()
        info = await session.send("SystemInfo.getProcessInfo")
        app = sum(sum(p.cpu_times()[:2]) for p in (parent, *children))
        chrome = sum(p["cpuTime"] for p in info["processInfo"])
        rows.append((time.monotonic(), app, app + chrome))
        await asyncio.sleep(0.024)
    await session.detach()
    for window in (0.1, 0.25, 1.0):
        i = 0
        peak = [0.0, 0.0]
        for row in rows:
            while row[0] - rows[i + 1][0] >= window:
                i += 1
            duration = row[0] - rows[i][0]
            if duration >= window:
                for k in (1, 2):
                    pct = 100 * (row[k] - rows[i][k]) / (duration * cores)
                    peak[k - 1] = max(peak[k - 1], pct)
        print(
            f"Peak CPU / {cores} cores, {window:g}s, phone {peak[0]:.1f}%, with Chrome {peak[1]:.1f}%"
        )


async def measure(url, folder, args, pid):
    if args.dictation:
        mic = fixture(
            folder,
            48000,
            0.45,
            "Я хотел бы обсудить с тобой, как нам лучше передавать голос в текущую сессию, "
            "чтобы мне не приходилось ждать ответа двадцать секунд. Подготовь черновик и позвони позже.",
        )
    elif args.yes:
        mic = fixture(folder, 48000, 0.45, "Да.")
    else:
        mic = fixture(folder, 48000, 0.45)
    async with Client(url + "/mcp", read_timeout_seconds=40) as agent, async_playwright() as pw:

        async def tool(name, **kw):
            r = await agent.call_tool(name, kw)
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
        key = (await tool("bind_line", label="Тест", button=4))["line_key"]
        page = await browser.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        await page.add_init_script(PROBE)
        await page.request.post(
            url + "/api/preferences",
            data={"voice": args.voice, "speed": 1.0, "pause": 1.0, "adaptive": not args.fixed},
        )
        await page.goto(url)
        await page.wait_for_selector("#connection.online")
        done = asyncio.Event()
        profile = asyncio.create_task(cpu_samples(pid, browser, done)) if args.cpu else None
        samples = []
        for _ in range(args.samples):
            await page.evaluate("window.trace = {}")
            if args.outgoing:
                first = asyncio.create_task(tool("receive_message", line_key=key, wait_seconds=35))
                await page.click('[data-key="4"]')
                await page.click("#handset")
            else:
                first = asyncio.create_task(tool("call_user", line_key=key, question="Говорите."))
                await page.click("#pickup")
            msg = await first
            received = time.time_ns() / 1_000_000
            needle = "да" if args.yes else "черновик"
            transcript = (msg.get("reply") or msg.get("text") or "").lower()
            assert needle in transcript, msg
            if args.dictation:
                assert "обсудить" in transcript and "позвони" in transcript, msg
            answer = "Получилось. Сейчас всё работает."
            if args.long:
                answer += (
                    " Я проверил последние изменения. Теперь можно позвонить с любой "
                    "из девяти кнопок, перенести разговор на другую линию и вернуться к нему позже. "
                    "Если никто не ответит, я оставлю сообщение в голосовой почте."
                )
            await tool(
                "acknowledge_message", line_key=key, message_id=msg["message_id"], response=answer
            )
            async with asyncio.timeout(8):
                while not await page.evaluate("window.trace.audio > 0"):
                    await asyncio.sleep(0.02)
            times = await page.evaluate("window.trace")
            # Web Audio uses a monotonic clock. Cross into host time only for client receipt.
            times["client"] = times["sent"] + (received - times["wall"])
            row = [
                round(times[b] - times[a])
                for a, b in (
                    ("voice", "decode"),
                    ("voice", "sent"),
                    ("sent", "audio"),
                    ("voice", "audio"),
                    ("sent", "client"),
                    ("voice", "client"),
                )
            ]
            assert all(t >= 0 for t in row), row
            samples.append(row)
            print("ms", *row, flush=True)
            await page.click("#end")
            await page.wait_for_selector("#done")
            if args.outgoing:
                await page.click("#reset")
        assert not errors, errors
        print(
            "Median ms (end to ASR start, end to send, send to audio, end to audio, send to MCP, end to MCP)",
            *map(statistics.median, zip(*samples, strict=True)),
        )
        if profile:
            done.set()
            await profile
        await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--long", action="store_true")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--yes", action="store_true")
    source.add_argument("--dictation", action="store_true")
    parser.add_argument("--fixed", action="store_true")
    parser.add_argument("--outgoing", action="store_true", help="Dial a listening MCP client")
    parser.add_argument("--cpu", action="store_true", help="Measure CPU windows (requires psutil)")
    parser.add_argument("--voice", default="piper")
    args = parser.parse_args()
    n = port()
    base = f"http://{HOST}:{n}"
    with (
        tempfile.TemporaryDirectory() as temp,
        process(
            sys.executable, "-m", "call_my_agent", "serve", "--port", str(n), data_dir=temp
        ) as server,
    ):
        wait_for(server, base)
        asyncio.run(measure(base, Path(temp), args, server.pid))

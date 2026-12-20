"""macOS smoke test for lazy start, resource release and a second cold call."""

import argparse
import json
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from urllib import request

from smoke import HOST, fixture, port, process, wait_for


def sample(pid):
    children = subprocess.run(
        ["pgrep", "-P", str(pid)], capture_output=True, text=True, check=False
    )
    ids = [str(pid), *children.stdout.split()]
    rows = subprocess.check_output(["ps", "-p", ",".join(ids), "-o", "pid=,rss=,time="], text=True)
    processes = {}
    for row in rows.splitlines():
        proc, kib, cpu = row.split()
        minutes, seconds = cpu.split(":")
        processes[int(proc)] = [round(int(kib) / 1024, 1), int(minutes) * 60 + float(seconds)]
    return processes


def exercise(server, url, folder, voice):
    def call(endpoint, data):
        raw = isinstance(data, bytes)
        req = request.Request(
            url + "/api/" + endpoint,
            data=data if raw else json.dumps(data).encode(),
            headers={"Content-Type": "application/octet-stream" if raw else "application/json"},
        )
        with request.urlopen(req, timeout=15) as res:
            return json.load(res)

    with wave.open(str(fixture(folder, 16000, 0.3))) as wav:
        pcm = wav.readframes(wav.getnframes())
    call("preferences", {"voice": voice, "speed": 1.0, "pause": 1.0})
    start = sample(server.pid)
    print("Idle [RSS MiB, cumulative CPU seconds]", start, flush=True)
    assert len(start) == 1
    for cycle in (1, 2):
        begin = time.monotonic()
        call("dial", {"number": "0"})
        active = wait_for(server, url, "connected")["call"]
        prefix = f"calls/{active['id']}/"
        greeting = time.monotonic() - begin
        text = call(prefix + "chunk", pcm)["text"]
        assert "черновик" in text
        call(prefix + "reply", {"method": "voice", "reply": text})
        result = wait_for(server, url, "connected")["call"]
        assert result["end_call"] and result["audio"]
        call(prefix + "shown", {"response_id": result["response_id"]})
        current = sample(server.pid)
        print(
            "Round",
            cycle,
            "greeting ready ms",
            round(greeting * 1000),
            "after echo",
            current,
            flush=True,
        )
        assert len(current) == 2
        if cycle == 2:
            break
        end = time.monotonic()
        while len(current) > 1 and time.monotonic() - end < 40:
            time.sleep(1)
            current = sample(server.pid)
        print("After idle s", round(time.monotonic() - end, 2), current, flush=True)
        assert len(current) == 1
        assert current[server.pid][0] < start[server.pid][0] + 60


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--voice", default="piper")
    args = parser.parse_args()
    number = port()
    base = f"http://{HOST}:{number}"
    with (
        tempfile.TemporaryDirectory() as temp,
        process(
            sys.executable, "-m", "call_my_agent", "serve", "--port", str(number), data_dir=temp
        ) as child,
    ):
        wait_for(child, base)
        exercise(child, base, Path(temp), args.voice)

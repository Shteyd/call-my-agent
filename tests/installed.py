"""Run with the Python from a clean venv after installing the wheel or sdist."""

import argparse
import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

from call_my_agent import __version__, paths


def check(directory: Path, *, source: bool) -> None:
    assert paths.INSTALLED != source, "Use --source for an editable checkout"
    assert version("call-my-agent") == __version__
    assert all(
        (paths.SIP_SOURCES / name).is_file() for name in ("desk.cpp", "Makefile", "build.sh")
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    url = f"http://127.0.0.1:{port}"
    client = build_opener(ProxyHandler({}))
    cma = paths.ROOT / "cma" if source else Path(sys.executable).with_name("cma")
    # A different project may contain a module under the same name as the phone.
    (directory / "call_my_agent.py").write_text('raise RuntimeError("Wrong project")')
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(directory),
        "CMA_PORT": port,
        "CMA_MAC_RING": "0",
        "CMA_TEXT_ONLY": "1",
        "CMA_DATA_DIR": "test data",
        "CMA_SPEECH_DIR": "empty cache",
        "CMA_SECRETS_DIR": "empty secrets",
    }

    def run(*args, expect=0):
        result = subprocess.run(
            [cma, *args],
            cwd=directory,
            env=env,
            timeout=30,
            text=True,
            capture_output=True,
        )
        assert result.returncode == expect, (args, result.stdout, result.stderr)
        return result.stdout

    def get(route):
        with client.open(url + route, timeout=5) as response:
            return response.read()

    assert run("--version").strip() == f"cma {__version__}"
    diagnosis = json.loads(run("doctor", "--json", expect=1))
    assert diagnosis["python"] == platform.python_version()
    assert diagnosis["checks"] == {"web": True, "data": True, "piper": False, "gigaam": False}
    assert Path(diagnosis["data_dir"]) == directory / "test data"
    assert Path(diagnosis["speech_dir"]) == directory / "empty cache"
    assert not (directory / "test data").exists()
    active = directory / "test data" / ".phone.active"
    try:
        assert url in run("start")
        assert active.is_file() and (active.parent / "lines.sqlite3").is_file()
        health = json.loads(get("/api/health"))
        assert health["version"] == __version__ and health["speech"] is False
        assert url in run("start"), "An existing server should be reused"
        for route in ("/", "/voices", "/dispatcher", "/admin", "/studio"):
            assert b"<html" in get(route)
        for route in ("/app.js", "/style.css", "/runtime.js"):
            assert get(route)
        assert get("/fonts.css") == b""
        unavailable = {
            "/api/ready": 503,
            "/secrets/.env": 404,
            "/device.html": 404,
            "/onest-latin.woff2": 404,
        }
        if not source:
            assert not any(v["sample"] for v in json.loads(get("/api/dispatcher"))["voices"])
            assert json.loads(get("/api/studio"))["voices"] == []
            unavailable.update({"/mia.mp3": 404, "/ira.mp3": 404})
        for route, code in unavailable.items():
            try:
                get(route)
            except HTTPError as exc:
                with exc:
                    assert exc.code == code, (route, exc.code)
            else:
                raise AssertionError(route)
        assert not (directory / "empty cache").exists()
    finally:
        if active.exists():
            run("stop")
            for _ in range(100):
                if not active.exists():
                    break
                time.sleep(0.05)
            assert not active.exists(), "Phone did not release the database"
    kind = "Checkout" if source else "Installed"
    print(f"{kind} cma {__version__}: offline doctor, start, browser assets, status and stop OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true", help="Check the editable launcher")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cma install ") as tmp:
        check(Path(tmp).resolve(), source=args.source)

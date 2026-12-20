"""Use the real Docker matcher with synthetic files only. No production data or images."""

import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = {
    "pyproject.toml",
    "uv.lock",
    "LICENSE",
    "call_my_agent/web/fonts.css",
    "call_my_agent/__init__.py",
    "call_my_agent/api/calls.py",
    "call_my_agent/web/index.html",
    "call_my_agent/web/runtime.js",
    "call_my_agent/speech/kokoro.json",
}
PRIVATE = {
    "call_my_agent/web/onest-latin.woff2",
    "call_my_agent/web/jetbrains-mono-cyrillic.woff2",
    ".git/config",
    "secrets/.env",
    ".local/settings.py",
    "recordings/session.wav",
    "research/agent-ru.mp3",
    "call_my_agent/.local/private.py",
    "call_my_agent/web/mia.mp3",
    "call_my_agent/web/generated.MP3",
    "call_my_agent/web/private.mp3",
    "call_my_agent/speech/voices/anya.wav",
    "call_my_agent/speech/voices/other.wav",
    "call_my_agent/speech/other.json",
    "call_my_agent/speech/line-voice/settings.py",
    "call_my_agent/speech/recordings/data.py",
    "call_my_agent/engine/audio.cpp-tools.py",
    "call_my_agent/speech/__pycache__/test.pyc",
    "call_my_agent/engine/changes.patch",
    "research/radeon/worker.py",
}


def check(folder: Path) -> None:
    context, result = folder / "context", folder / "export"
    for name in PUBLIC | PRIVATE:
        path = context / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text("synthetic")
    shutil.copyfile(ROOT / ".dockerignore", context / ".dockerignore")
    subprocess.run(
        [
            "docker",
            "buildx",
            "build",
            "--file",
            "-",
            "--network=none",
            "--output",
            f"type=local,dest={result}",
            str(context),
        ],
        input=b"FROM scratch\nCOPY . /\n",
        check=True,
    )
    found = {file.relative_to(result).as_posix() for file in result.rglob("*") if file.is_file()}
    assert found == PUBLIC, {"unexpected": found - PUBLIC, "missing": PUBLIC - found}
    print("Docker context excludes private files and includes the bundled assets")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        check(Path(temp))

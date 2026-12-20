"""Offline first-run checks. No server, database, microphone or provider credentials."""

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

from . import __version__
from .fonts import load_fonts
from .paths import PACKAGE, data_dir, speech_dir
from .speech.models import GIGA_FILES, PIPER_FILES, fetch_files


def writable(directory: Path) -> bool:
    """Check the nearest existing parent without creating state on disk."""
    for parent in (directory, *directory.parents):
        if parent.exists():
            return parent.is_dir() and os.access(parent, os.W_OK | os.X_OK)
    return False


def diagnose(*, download: bool = False) -> dict:
    cache, data = speech_dir(), data_dir()
    checks = {
        "web": all(
            (PACKAGE / "web" / name).is_file()
            for name in ("index.html", "device.html", "app.js", "admin.html", "style.css")
        ),
        "data": writable(data),
    }
    issues = []
    for name, folder, manifest in (
        ("piper", cache, PIPER_FILES),
        ("gigaam", cache / "gigaam", GIGA_FILES),
    ):
        try:
            fetch_files(folder, manifest, download=download, repair=download)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            issues.append(str(exc))
            checks[name] = False
        else:
            checks[name] = True
    if download:
        load_fonts(cache, download=True)
    return {
        "version": __version__,
        "python": platform.python_version(),
        "system": platform.system(),
        "data_dir": str(data),
        "speech_dir": str(cache),
        "checks": checks,
        "curl": bool(shutil.which("curl")),
        "issues": issues,
    }


def doctor(*, download: bool, as_json: bool) -> int:
    result = diagnose(download=download)
    checks = result["checks"]
    if as_json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(f"Call My Agent {result['version']} · Python {result['python']} · {result['system']}")
        print(f"База линий — {result['data_dir']}")
        print(f"Модели — {result['speech_dir']}")
        for name, state in checks.items():
            print(f"{name} — {'OK' if state else 'проверьте'}")
        for issue in result["issues"]:
            print(issue)
        if not checks["data"]:
            print("Укажите доступную для записи папку в CMA_DATA_DIR.")
        if not checks["piper"] or not checks["gigaam"]:
            if not result["curl"]:
                print("Для загрузки моделей нужен curl.")
            print("Загрузите базовые модели через cma doctor --download.")
            print("Для запуска без речи используйте cma serve --text-only.")
    return 0 if all(checks.values()) else 1

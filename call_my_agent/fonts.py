"""Optional Google Fonts subsets. Only verified, cached bytes reach the local UI."""

import hashlib
import logging
import subprocess
import tempfile
from pathlib import Path

# Pinned Latin and Cyrillic subsets from Google Fonts CSS2. Never load remote CSS.
BASE = "https://fonts.gstatic.com/s/"
FILES = {
    "onest-latin.woff2": (
        "onest/v11/gNMKW3F-SZuj7xmf-HYoEoey.woff2",
        "cc61cbd632bb677cd55f0eec9ebdd3e1525c5f30904cbf0769e2ac50d0fba992",
    ),
    "onest-cyrillic.woff2": (
        "onest/v11/gNMKW3F-SZuj7xmb-HYoEoeyxMI.woff2",
        "c3f4223046fb9623a0e92414d2834745cbebb260742e049aff103018b991fd47",
    ),
    "jetbrains-mono-latin.woff2": (
        "jetbrainsmono/v24/tDbV2o-flEEny0FZhsfKu5WU4xD7OwGtT0rU.woff2",
        "1e06740a02a443fb7f3eeda8fcaa685a0f6c620e3f01e6666e847295469ce3ad",
    ),
    "jetbrains-mono-cyrillic.woff2": (
        "jetbrainsmono/v24/tDbV2o-flEEny0FZhsfKu5WU4xD_OwGtT0rU3BE.woff2",
        "af7486955880be1c2b972e9c766acffb776768d669b6576ed9a0919ce72e7ca6",
    ),
}
MAX_SIZE = 128 * 1024


def _verified(path: Path) -> bytes | None:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_SIZE:
        return None
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() == FILES[path.name][1]:
        return data
    return None


def load_fonts(cache: Path, *, download: bool = False) -> dict[str, bytes]:
    """Use system fonts if the set is incomplete. One timeout covers the entire batch."""
    folder = cache / "fonts"
    try:
        if folder.is_symlink():
            return {}
        ready = {name: data for name in FILES if (data := _verified(folder / name))}
        missing = FILES.keys() - ready.keys()
        if not missing:
            return ready
        if not download:
            return {}
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            cmd = [
                "curl",
                "-q",
                "-fs",
                "--fail-early",
                "--proto",
                "=https",
                "--max-filesize",
                str(MAX_SIZE),
            ]
            for name in sorted(missing):
                cmd.extend(["-o", name, BASE + FILES[name][0]])
            subprocess.run(cmd, cwd=tmp, timeout=5, check=True)
            for name in missing:
                data = _verified(Path(tmp) / name)
                if data is None:
                    raise ValueError("Invalid font")
                ready[name] = data
            for name in missing:
                (Path(tmp) / name).replace(folder / name)
        return ready
    except (OSError, ValueError, subprocess.SubprocessError):
        logging.getLogger(__name__).warning("Google Fonts unavailable, using system fonts")
        return {}

"""Pinned model downloads, shared with the optional speech benchmark."""

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

HF = "https://huggingface.co"
PIPER = f"{HF}/rhasspy/piper-voices/resolve/58a8b9408e89ae616f72cdef2df05ebce43aa58d/ru/ru_RU/dmitri/medium"
GIGA = f"{HF}/ai-babai/gigaam-v4-onnx/resolve/d39e2a200f596315acef7003d246b65a73e9a327/ctc-e2e"
VOICE = "ru_RU-dmitri-medium.onnx"
PIPER_FILES = {
    VOICE: (PIPER, "9ed9941bac7373f2ec1be36627e0e71a349a59ca5522d4363fd50701db05193a"),
    VOICE + ".json": (PIPER, "c3741c9c1558fc38e902fd80d39155c32a7d019d7d17e3a43eac66b7bd3fbe09"),
}
GIGA_FILES = {
    "preprocessor.onnx": (GIGA, "16766f24ee0b35f680854a1798e65dfc011fe818094b3e29c9fc3a86871d3a7b"),
    "model.int8.onnx": (GIGA, "0f61ec8ca69517cb68e24531c5000053b80ab84cf7071cc294571edfae493462"),
    "tokens.txt": (GIGA, "c6a37fab667d53c37e66835c90083808daa116c3993c5e93ce518b5a3896de6e"),
}


def verify(path: Path, sha: str) -> None:
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != sha:
            raise ValueError(f"SHA-256 mismatch: {path}")


def _download(path: Path, url: str, sha: str) -> None:
    """Keep interrupted or invalid downloads out of the live model cache."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        part = Path(tmp) / "download"
        subprocess.run(
            [
                "curl",
                "-q",
                "-fsSL",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--connect-timeout",
                "15",
                "--retry",
                "2",
                "--max-time",
                "300",
                url,
                "-o",
                str(part),
            ],
            check=True,
        )
        verify(part, sha)
        part.replace(path)


def fetch_files(
    folder: Path, files: dict[str, tuple[str, str]], download: bool = True, *, repair: bool = False
) -> None:
    """Only an explicit repair request can replace mismatched files."""
    for name, (base, sha) in files.items():
        path = folder / name
        if path.is_file():
            try:
                verify(path, sha)
            except ValueError:
                if not (download and repair):
                    raise
            else:
                continue
        if not download:
            raise FileNotFoundError(f"Missing {path}. Run with --download first.")
        _download(path, f"{base}/{name}", sha)


SUPERTONIC = f"{HF}/Supertone/supertonic-3/resolve/3cadd1ee6394adea1bd021217a0e650ede09a323"
SUPERTONIC_FILES = {
    name: (SUPERTONIC, sha)
    for name, sha in json.loads(Path(__file__).with_name("supertonic.json").read_text()).items()
}

QWEN_DIR = "Qwen3-TTS-12Hz-0.6B-Base-4bit"
QWEN = f"{HF}/mlx-community/{QWEN_DIR}/resolve/0d6bb6fe33f92d47a507e23b9148940e8366ab5b"
QWEN_FILES = {
    name: (QWEN, sha)
    for name, sha in json.loads(Path(__file__).with_name("qwen.json").read_text()).items()
}

CARAMEL_DIR = "caramel-2"
CARAMEL = f"{HF}/naklecha/caramel-2/resolve/c9d3330b16626cbbf49339387c67386326aed792"
CARAMEL_FILES = {
    name: (CARAMEL, sha)
    for name, sha in json.loads(Path(__file__).with_name("caramel.json").read_text()).items()
}

KOKORO_DIR = "kokoro-82m"
KOKORO = (
    f"{HF}/onnx-community/Kokoro-82M-v1.0-ONNX/resolve/1939ad2a8e416c0acfeecc08a694d14ef25f2231"
)
KOKORO_FILES = {
    name: (KOKORO, sha)
    for name, sha in json.loads(Path(__file__).with_name("kokoro.json").read_text()).items()
}


def studio_weights(key):
    """Use pinned data files only. Model implementations come from the MLX extra."""
    spec = json.loads(Path(__file__).with_name("studio.json").read_text())[key]
    repo = spec["repo"]
    url = f"{HF}/{repo}/resolve/{spec['revision']}"
    return repo.split("/")[-1], {name: (url, sha) for name, sha in spec["files"].items()}

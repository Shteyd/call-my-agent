"""Validate the public source tree and optionally export exactly the bytes checked."""

import argparse
import hashlib
import os
import re
import stat
import subprocess
import sys
import tomllib
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "scripts/public-assets.sha256"
# Hashes verify reviewed bytes. They cannot authorize any other binary type.
PUBLIC_ASSET = "docs/phone.jpg"
PRIVATE_NAMES = {"compare_asr.py", "speech_pc.py", "test_ordered.py"}
PRIVATE_DIRS = {
    ".git",
    ".local",
    ".venv",
    ".cache",
    "recordings",
    "line-voice",
    "radeon",
    "secrets",
}
TEXT = {
    ".py",
    ".js",
    ".mjs",
    ".sh",
    ".command",
    ".md",
    ".json",
    ".yaml",
    ".yml",
    ".html",
    ".css",
    ".svg",
    ".txt",
    ".toml",
    ".lock",
    ".sha256",
}
PLAIN = {
    ".dockerignore",
    ".editorconfig",
    ".gitignore",
    ".gitattributes",
    ".python-version",
    "LICENSE",
    "NOTICE",
    "Makefile",
    "Dockerfile",
    "cma",
    "skills/call-my-agent/scripts/phone",
    "sip/desk.cpp",
}
SENSITIVE = re.compile(
    rb"(?m)^(?:--- a/|\+\+\+ b/|diff --git |-----BEGIN (?:[\w ]+ )?PRIVATE KEY-----)"
    rb"|(?:include|src)/engine/models/fish_audio/|ordered-vulkan\.patch"
    rb"|(?i:data:\s*(?:audio|video)/)"
    rb"|\b(?:sk-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{20,}"
)


def git_names(root: Path, *args: str) -> set[str]:
    output = subprocess.check_output(["git", *args, "-z"], cwd=root)
    return {os.fsdecode(name) for name in output.split(b"\0") if name}


def public_paths(root: Path) -> list[str]:
    names = git_names(root, "ls-files", "--cached", "--others", "--exclude-standard")
    blocked = git_names(root, "ls-files", "--cached", "--ignored", "--exclude-standard")
    # The working copy may be safe while the index still contains a previous private version.
    staged = git_names(root, "diff", "--cached", "--name-only")
    blocked |= staged & git_names(root, "diff", "--name-only")
    if blocked:
        raise ValueError(f"Ignored or partially staged file in index: {min(blocked)}")
    return sorted(names)


def asset_hashes() -> dict[str, str]:
    return {
        path: digest
        for digest, path in (line.split("  ", 1) for line in ASSETS.read_text().splitlines())
    }


def validate(root: Path, name: str, hashes: dict[str, str]) -> tuple[bytes, int]:
    path = root / name
    parts = PurePosixPath(name.lower()).parts
    example = name == "secrets/.env.example"
    if (
        not parts
        or ".." in parts
        or "\\" in name
        or PurePosixPath(name).is_absolute()
        or parts[-1] in PRIVATE_NAMES
        or re.search(r"audio[._-]?cpp", name, re.I)
        or (not example and PRIVATE_DIRS.intersection(parts))
        or (not example and any(p.startswith(".env") for p in parts))
    ):
        raise ValueError(f"Private path: {name}")
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or path.resolve() != path:
        raise ValueError(f"Expected a regular file: {name}")
    if meta.st_size > 2 * 1024 * 1024:
        raise ValueError(f"Unexpected large file: {name}")
    data = path.read_bytes()
    if name in hashes:
        if name != PUBLIC_ASSET:
            raise ValueError(f"Disallowed asset: {name}")
        if not data.startswith(b"\xff\xd8\xff"):
            raise ValueError(f"Unexpected asset format: {name}")
        if hashlib.sha256(data).hexdigest() != hashes[name]:
            raise ValueError(f"Bundled asset has changed: {name}")
    else:
        if example:
            lines = [s.strip() for s in data.splitlines() if s.strip() and not s.startswith(b"#")]
            if lines != [b"DEEPSEEK_API_KEY="]:
                raise ValueError(f"Expected an empty example key: {name}")
        elif name not in PLAIN and path.name not in PLAIN and path.suffix not in TEXT:
            raise ValueError(f"Unreviewed file type: {name}")
        if b"\0" in data or SENSITIVE.search(data):
            raise ValueError(f"Possible binary, embedded media, patch or credential: {name}")
        data.decode("utf-8")
    mode = 0o755 if meta.st_mode & stat.S_IXUSR else 0o644
    return data, mode


def collect(root: Path) -> dict[str, tuple[bytes, int]]:
    hashes = asset_hashes()
    paths = public_paths(root)
    required = set(hashes) | {
        "LICENSE",
        "call_my_agent/speech/vendor/caramel2/LICENSE",
        "call_my_agent/speech/vendor/caramel2/NOTICE",
        "call_my_agent/web/fonts.css",
        "README.md",
        "pyproject.toml",
        "uv.lock",
        "cma",
        "Dockerfile",
        "compose.yaml",
        "compose.portable.yaml",
        "secrets/.env.example",
        "call_my_agent/__main__.py",
        "call_my_agent/web/index.html",
        "scripts/public-assets.sha256",
    }
    if missing := required.difference(paths):
        raise ValueError(f"Missing public file: {min(missing)}")
    return {name: validate(root, name, hashes) for name in paths}


def export(files: dict[str, tuple[bytes, int]], output: Path) -> None:
    version = tomllib.loads(files["pyproject.toml"][0].decode())["project"]["version"]
    if not re.fullmatch(r"[0-9a-zA-Z.+-]+", version) or output.suffix != ".zip":
        raise ValueError("Expected a package version and a .zip output path")
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "x") as archive:
        for name, (data, mode) in files.items():
            info = ZipInfo(f"call-my-agent-{version}/{name}")
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Create a new source .zip without Git history")
    args = parser.parse_args()
    try:
        files = collect(ROOT)
        if args.output:
            export(files, args.output)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Release check failed: {exc}", file=sys.stderr)
        return 1
    print(f"Checked {len(files)} public files" + (f" → {args.output}" if args.output else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Read installed S2 Pro adapters. Never accept a model or a path via HTTP."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .models import verify

PERSONAL = "personal"
TRAINED = re.compile(r"trained_([a-z0-9][a-z0-9_-]{0,31})")


def trained_id(key):
    return key == PERSONAL or bool(TRAINED.fullmatch(key))


@dataclass(frozen=True)
class LineVoice:
    name: str
    weights: Path
    greetings: dict[str, str]

    @classmethod
    def read(cls, cache, key=PERSONAL):
        folder = cache / "line-voice"
        if key != PERSONAL:
            match = TRAINED.fullmatch(key)
            if not match:
                raise ValueError("Invalid installed voice id")
            folder = folder / "installed" / match[1]
            if folder.is_symlink() or folder.parent.is_symlink():
                raise ValueError("Invalid installed voice directory")
        info = folder / "profile.json"
        if info.stat().st_size > 4096:
            raise ValueError("Invalid voice profile size")
        data = json.loads(info.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError("Invalid voice profile")
        name = data.get("name")
        if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name.strip()) <= 32:
            raise ValueError("Invalid voice name")
        weights = folder / "voice.safetensors"
        if not 0 < weights.stat().st_size < 64 * 1024**2:
            raise ValueError("Invalid voice weight size")
        verify(weights, data.get("sha256"))
        greetings = data.get("greetings", {})
        if not isinstance(greetings, dict):
            raise TypeError("Invalid greeting manifest")
        return cls(name.strip(), weights, greetings)

    @classmethod
    def installed(cls, cache):
        folder = cache / "line-voice" / "installed"
        if not folder.is_dir() or folder.is_symlink():
            return {}
        result = {}
        for entry in sorted(folder.iterdir()):
            key = "trained_" + entry.name
            if entry.is_dir() and trained_id(key):
                try:
                    result[key] = cls.read(cache, key)
                except (OSError, TypeError, ValueError):
                    continue
        return result

    def greeting(self, text):
        match = re.fullmatch(r"Линия ([1-9])\. Говорите\.", text)
        if match and (digest := self.greetings.get(match[1])):
            path = self.weights.parent / f"{match[1]}.wav"
            try:
                if path.stat().st_size <= 1024**2:
                    data = path.read_bytes()
                    if data.startswith(b"RIFF") and hashlib.sha256(data).hexdigest() == digest:
                        return data
            except OSError:
                pass
        return None

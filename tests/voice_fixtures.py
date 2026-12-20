"""Test the local-only presets without reading, distributing or recording speech."""

import math
import tempfile
import wave
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from struct import pack
from unittest.mock import patch

from call_my_agent.speech import voices
from call_my_agent.speech.studio import RATE


def write_tone(path: Path) -> Path:
    """Short non-speech input for a browser with muted playback and a mock recognizer."""
    cycle = b"".join(pack("<h", round(4000 * math.sin(math.tau * i / 60))) for i in range(60))
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, RATE, 0, "NONE", ""))
        stream.writeframes(cycle * (5 * RATE // 60))
    return path


@contextmanager
def local_presets(*, installed=True):
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        clip = folder / "preset.wav"
        if installed:
            write_tone(clip)
        presets = {
            key: replace(v, reference=(clip, "Тестовый фрагмент."))
            for key, v in voices.DISPATCHER.items()
            if v.reference
        }
        with (
            patch.dict(voices.CATALOG, presets),
            patch.dict(voices.DISPATCHER, presets),
            patch.object(voices, "SAMPLE_DIR", folder),
        ):
            yield folder

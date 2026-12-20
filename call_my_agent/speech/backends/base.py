"""Inference libraries belong in the subprocess. Keep class metadata cheap to import."""

import importlib.util
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar


@dataclass(frozen=True)
class Style:
    name: str
    prefix: str
    tempo: float = 1.0


class Synthesizer(ABC):
    title: str
    size: str
    folder: str
    files: dict[str, tuple[str, str]]
    mlx_extra: str | None = None
    prewarm = False

    @classmethod
    def available(cls) -> bool:
        return cls.mlx_extra is None or (
            sys.platform == "darwin"
            and importlib.util.find_spec("mlx") is not None
            and importlib.util.find_spec(cls.mlx_extra) is not None
        )

    @abstractmethod
    def __init__(self, cache: Path):
        """Load verified local weights once per active backend."""

    @abstractmethod
    def synthesize(self, voice: str, text: str, speed: float):
        """Return mono float or signed 16-bit samples and a sample rate in Hz."""


class ReferenceSynthesizer(Synthesizer):
    """A fixed local reference or in-memory mono 24 kHz samples supplied by the owner."""

    mlx_extra = "mlx_audio"
    prewarm = True
    needs_transcript = True
    studio_only = False
    styles: ClassVar[dict[str, Style]] = {}
    sample_rate = 24000

    def synthesize(self, voice, text, speed):
        from ..voices import CATALOG

        audio, prompt = CATALOG[voice].reference
        return self.clone(str(audio), prompt, text, speed)

    @abstractmethod
    def clone(self, audio, prompt: str, text: str, speed: float = 1.0):
        """The worker constructs paths exclusively from trusted local presets."""

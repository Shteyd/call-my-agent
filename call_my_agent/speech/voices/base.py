"""Static, local voice metadata. Models are loaded only by the speech worker."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Voice:
    name: str
    engine: str
    language: str = "ru"
    reference: tuple[Path, str] | None = None
    speaker: str = ""
    sample: str = ""
    description: str = ""

    @property
    def has_source(self) -> bool:
        """A preset can require a local clip in addition to its model weights."""
        if self.reference is None:
            return True
        path, _ = self.reference
        return path.is_file() and not path.is_symlink()

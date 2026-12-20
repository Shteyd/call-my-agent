"""Keep call and generator choices distinct, with stable IDs in stored profiles."""

from pathlib import Path

from ...paths import PACKAGE
from .base import Voice
from .english import GENERATOR
from .russian import DISPATCHER, LINES

CATALOG = LINES | DISPATCHER | GENERATOR
SAMPLES = frozenset(v.sample for v in DISPATCHER.values() if v.sample)
SAMPLE_DIR = PACKAGE / "web"


def sample_file(name: str) -> Path | None:
    """Serve only known, locally present previews, never arbitrary recordings."""
    if name not in SAMPLES:
        return None
    path = SAMPLE_DIR / name
    return path if path.is_file() and not path.is_symlink() else None


def references() -> dict[str, Voice]:
    return {key: v for key, v in DISPATCHER.items() if v.reference and v.has_source}


__all__ = ["CATALOG", "DISPATCHER", "LINES", "SAMPLES", "Voice", "references", "sample_file"]

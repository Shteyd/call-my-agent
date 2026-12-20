"""Resolve assets relative to the installation and keep mutable files outside the package."""

import os
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parent
# A wheel carries the SIP sources inside the package. A checkout (including
# editable installs) keeps them at the top level and retains its existing paths.
INSTALLED = (PACKAGE / "_sip").is_dir()
SIP_SOURCES = PACKAGE / "_sip" if INSTALLED else ROOT / "sip"
APP_CACHE = Path.home() / ".cache" / "call-my-agent"
APP_CONFIG = Path.home() / ".config" / "call-my-agent"
DEFAULT_DATA = Path.home() / ".local" / "share" / "call-my-agent"
DEFAULT_SECRETS = (APP_CONFIG if INSTALLED else ROOT) / "secrets"
LOCAL = APP_CACHE if INSTALLED else ROOT / ".local"


def directory(variable: str, default: Path) -> Path:
    """Resolve relative overrides before workers change their working directory."""
    return Path(os.environ.get(variable) or default).expanduser().absolute()


def data_dir() -> Path:
    return directory("CMA_DATA_DIR", DEFAULT_DATA)


def speech_dir() -> Path:
    return directory("CMA_SPEECH_DIR", APP_CACHE / "speech")


def secrets_dir() -> Path:
    return directory("CMA_SECRETS_DIR", DEFAULT_SECRETS)


def service_env() -> dict[str, str]:
    """Keep path overrides relative to the caller when launching a background phone."""
    env = os.environ.copy()
    for name, resolve in (
        ("CMA_DATA_DIR", data_dir),
        ("CMA_SPEECH_DIR", speech_dir),
        ("CMA_SECRETS_DIR", secrets_dir),
    ):
        if env.get(name):
            env[name] = str(resolve())
    return env

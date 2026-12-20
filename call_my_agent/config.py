"""Read only the provider's credential. Never source a shell file or export .env."""

import logging
import os
import re
import stat
from dataclasses import dataclass, field

from dotenv import dotenv_values

from .paths import secrets_dir

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Credential:
    value: str = field(default="", repr=False)
    source: str = ""

    def __post_init__(self):
        if not isinstance(self.value, str) or (
            self.value and not re.fullmatch(r"[!-~]{12,256}", self.value)
        ):
            raise ValueError("Проверьте формат ключа.")


def take_credential(variable: str) -> Credential:
    """Call once in the phone server, before spawning any speech, SIP or CLI processes."""
    supplied = os.environ.pop(variable, "").strip()
    try:
        if supplied:
            return Credential(supplied, "environment")
        path = secrets_dir() / ".env"
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode):
            raise ValueError("Expected a regular file")
        if mode & 0o077:
            log.warning("Ограничьте доступ к secrets/.env командой chmod 600 secrets/.env.")
        with path.open(encoding="utf-8-sig") as stream:
            key = (dotenv_values(stream=stream, interpolate=False).get(variable) or "").strip()
        return Credential(key, "file") if key else Credential()
    except FileNotFoundError:
        return Credential()
    except (OSError, ValueError):
        log.warning("Не удалось прочитать %s. Проверьте переменную и secrets/.env.", variable)
        return Credential()

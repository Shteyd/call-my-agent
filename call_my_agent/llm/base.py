"""The provider boundary is text-only. Only the dispatcher owns the call and memory."""

import ipaddress
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ..config import Credential
from ..inbox import RouteError


def speech_text(raw: str) -> str:
    """Keep citations on screen and bound what can be read aloud."""
    raw = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", raw)
    raw = re.sub(r"https?://\S+|\[(?:citation:\s*)?\d+\]|[\x00-\x1f`*_#]", " ", raw)
    raw = " ".join(raw.split())
    if len(raw) > 320:
        end = max(raw.rfind(c, 0, 320) for c in ".!?")
        raw = raw[: end + 1] if end >= 50 else raw[:319].rsplit(" ", 1)[0] + "…"
    return raw


def public_link(url):
    """Display ordinary public web links only. The phone never fetches these URLs."""
    if (
        not isinstance(url, str)
        or len(url) > 2048
        or not url.isprintable()
        or re.search(r"[\s\\]", url)
    ):
        return False
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        if (
            parts.scheme not in {"http", "https"}
            or parts.username is not None
            or parts.password is not None
            or not host
            or parts.port not in {None, 80, 443}
            or host.endswith((".local", ".localhost", ".internal", ".home.arpa"))
        ):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            labels = host.encode("idna").decode().split(".")
            return (
                len(labels) > 1
                and labels[-1][0:1].isalpha()
                and all(
                    re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels
                )
            )
    except (ValueError, UnicodeError):
        return False


@dataclass(frozen=True)
class Completion:
    text: str
    remember_turn: bool = False
    sources: list[dict[str, str]] = field(default_factory=list)

    def __post_init__(self):
        text = speech_text(self.text)
        if not text:
            raise ValueError("Пустой ответ модели.")
        links = []
        for ref in self.sources:
            if not isinstance(ref, dict):
                continue
            url = ref.get("url", "")
            if public_link(url):
                title = "".join(c for c in str(ref.get("title") or url)[:160] if c.isprintable())
                item = {"title": title or url[:160], "url": url}
                if ref.get("kind") == "search":
                    item["kind"] = "search"
                links.append(item)
            if len(links) == 5:
                break
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "sources", links)


class Provider(ABC):
    """Implement answer() and model. Local models need no credential or search support."""

    key_variable: str | None = None
    supports_search = False

    def __init__(self, credential: Credential | None = None):
        self._credential = credential or Credential()

    @property
    @abstractmethod
    def model(self) -> str:
        """Provider's model identifier. A constant class attribute works, too."""

    @property
    def name(self) -> str:
        return self.model

    @property
    def key_source(self) -> str:
        return self._credential.source

    @property
    def ready(self) -> bool:
        return self.key_variable is None or bool(self._credential.value)

    def set_key(self, value: str) -> None:
        if not self.key_variable:
            raise RouteError("Этой модели не нужен ключ.")
        try:
            self._credential = Credential(value, "session" if value else "")
        except ValueError as exc:
            raise RouteError(f"Проверьте ключ {self.name}.") from exc

    @abstractmethod
    async def answer(self, messages: list[dict[str, str]], search: bool) -> Completion:
        """Return a spoken reply. Let cancellation propagate when the caller continues."""

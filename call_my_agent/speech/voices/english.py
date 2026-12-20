"""Standalone generation. These voices are never used for Russian phone calls."""

from .base import Voice

GENERATOR = {
    "kokoro-heart": Voice("Харт", "kokoro", "en", speaker="af_heart"),
    "kokoro-bella": Voice("Белла", "kokoro", "en", speaker="af_bella"),
    "caramel-2-female": Voice("Женский", "caramel", "en"),
    "caramel-2-male": Voice("Мужской", "caramel", "en"),
}

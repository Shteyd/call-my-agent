"""Explicit provider registration. Configuration selects a name, never an import path."""

import os

from ..config import take_credential
from .base import Completion, Provider
from .deepseek import DeepSeek

__all__ = ["PROVIDERS", "Completion", "DeepSeek", "Provider", "create_provider"]

PROVIDERS: dict[str, type[Provider]] = {"deepseek": DeepSeek}
DEFAULT_PROVIDER = "deepseek"


def create_provider(name: str = DEFAULT_PROVIDER, *, load_key: bool = False) -> Provider:
    """Only the server entry point opts in to reading secrets."""
    try:
        cls = PROVIDERS[name]
    except KeyError:
        raise ValueError("Проверьте CMA_LLM_PROVIDER. Доступны " + ", ".join(PROVIDERS)) from None
    if load_key:
        for provider in PROVIDERS.values():
            if provider.key_variable and provider.key_variable != cls.key_variable:
                os.environ.pop(provider.key_variable, None)
        if cls.key_variable:
            return cls(take_credential(cls.key_variable))
    return cls()

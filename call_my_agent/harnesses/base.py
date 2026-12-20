"""Agent clients have CLI commands. Direct clients also accept one-way delivery."""

import argparse
import re
from abc import ABC, abstractmethod


class Harness(ABC):
    @property
    @abstractmethod
    def command(self) -> str:
        """Stable CLI name, also used in the local pairing endpoint."""

    @property
    def name(self) -> str:
        return self.command

    def parsers(self, commands):
        """Yield every command owned by this client. The registry adds --port."""
        yield commands.add_parser(self.command, help=self.name)

    @abstractmethod
    def run(self, args: argparse.Namespace) -> int | None:
        """Run one CLI invocation."""


class DirectHarness(Harness):
    @property
    @abstractmethod
    def scheme(self) -> str:
        """Stable prefix stored with the session in the inbox."""

    @abstractmethod
    def session_id(self, raw: str) -> str:
        """Validate and canonicalize a local chat address, including its prefix."""

    @abstractmethod
    async def deliver(self, session: str, message: dict) -> None:
        """Return only after acceptance. Raise on failure to retain the message."""

    def address(self, raw: str) -> str:
        normalized = self.session_id(raw)
        prefix, _, target = normalized.partition(":")
        if (
            prefix != self.scheme
            or not target
            or not normalized.isprintable()
            or len(normalized) > 128
        ):
            raise ValueError("Проверьте адрес сессии.")
        return normalized


class HarnessRegistry:
    """The CLI, local pairing routes and outbound delivery share one adapter list."""

    def __init__(self, *adapters: Harness):
        self.adapters = adapters
        self._direct: dict[str, DirectHarness] = {}
        commands = set()
        for adapter in adapters:
            command = adapter.command
            if not re.fullmatch("[a-z][a-z0-9_-]*", command) or command in commands:
                raise ValueError("Некорректная или повторная команда клиента.")
            commands.add(command)
            if isinstance(adapter, DirectHarness):
                scheme = adapter.scheme
                if not re.fullmatch("[a-z][a-z0-9_-]*", scheme) or scheme in self._direct:
                    raise ValueError("Некорректная или повторная схема адреса.")
                self._direct[scheme] = adapter

    @property
    def direct(self):
        return self._direct.values()

    def register_cli(self, commands, port: int) -> None:
        for adapter in self.adapters:
            for parser in adapter.parsers(commands):
                parser.add_argument("--port", default=port, type=int)
                parser.set_defaults(harness=adapter)

    async def deliver(self, session: str, message: dict) -> None:
        adapter = self._direct.get(session.partition(":")[0])
        if adapter is None or adapter.address(session) != session:
            raise ValueError("Неизвестный адрес сессии. Сообщение осталось на линии.")
        await adapter.deliver(session, message)

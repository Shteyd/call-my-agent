"""Resolve the recipient once and check it again after synthesizing the announcement."""

from dataclasses import dataclass, field
from typing import Self

from ..inbox import Inbox, RouteError
from .commands import Answer

CHANGED = "Назначение линии изменилось. Выберите её снова."


@dataclass(frozen=True)
class Transfer:
    line_id: str
    number: str
    label: str
    question: str = field(repr=False)
    response_id: str | None = None
    end_call: bool = False

    @classmethod
    def prepare(cls, inbox: Inbox, answer: Answer) -> Self | None:
        if not answer.route_id:
            return None
        # A caller may have selected the line by name or by its current digit.
        route = next((row for row in inbox.directory() if row["id"] == answer.route_id), None)
        if (
            not route
            or route["number"] != answer.route_number
            or (route["unpaired"] and not answer.mailbox)
        ):
            raise RouteError(CHANGED)

        line_id, number, label = route["id"], route["number"], route["label"]
        if pending := inbox.response(line_id):
            return cls(
                line_id,
                number,
                label,
                pending["response"],
                pending["id"],
                bool(pending["end_call"]),
            )
        prompt = "Оставьте сообщение после сигнала." if route["unpaired"] else "Говорите."
        return cls(line_id, number, label, f"Линия {number}. {label}. {prompt}")

    def check_current(self, inbox: Inbox) -> None:
        current = inbox.by_number(self.number)
        if not current or current["id"] != self.line_id or current["label"] != self.label:
            raise RouteError(CHANGED)

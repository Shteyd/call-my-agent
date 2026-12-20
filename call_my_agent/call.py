"""State of one conversation and the fields exposed to clients."""

import asyncio
import secrets
import time
from dataclasses import dataclass, field

from .dispatcher import Answer, Dialogue
from .dispatcher.transfer import Transfer
from .pairing import Pairing
from .turn import VoiceWindow


@dataclass(repr=False)
class Call:
    question: str
    agent: str
    number: str
    source: str
    timeout: int | None
    outgoing: bool = False
    line_id: str | None = None
    message_id: str | None = None
    queued_at: float | None = None
    response_id: str | None = None
    end_call: bool = False
    desk_id: str | None = None
    turn: int = 0
    id: str = field(default_factory=lambda: secrets.token_hex(8))
    state: str = "preparing"
    started: float = field(default_factory=time.time)
    picked: float | None = None
    ended: float | None = None
    device: str | None = None
    browser: str | None = None
    audio: bytes = b""
    phrases: list[str] = field(default_factory=list)
    parts: dict[int, asyncio.Task] = field(default_factory=dict)
    reply: str | None = None
    method: str | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    first: asyncio.Event = field(default_factory=asyncio.Event)
    submission: dict | None = None
    asking: bool = False
    pairing: Pairing | None = field(default=None, repr=False)
    delivery_failed: bool = False
    task: asyncio.Task | None = None
    speaking: asyncio.Task | None = None
    voice_window: VoiceWindow | None = field(default=None, repr=False)
    dialogue: Dialogue | None = field(default=None, repr=False)
    transferred: bool = False
    progress: str | None = None
    progress_audio: bytes = b""
    progress_task: asyncio.Task | None = None
    progress_until: float = 0
    progress_playback: str | None = None
    bell: asyncio.Task | None = None
    ringer: str | None = None
    timer: asyncio.TimerHandle | None = None

    def __repr__(self) -> str:
        # Keep transcripts, user-supplied labels and audio out of logs and tracebacks.
        return f"Call(id={self.id!r}, state={self.state!r}, turn={self.turn})"

    def accept_answer(self, text: str, answer: Answer) -> None:
        """Commit once, when the first audio block or the full text is ready."""
        assert self.dialogue is not None
        self.dialogue.accept(text, answer)
        self.end_call = answer.end
        self.response_id = self.id if answer.end else None
        self.turn += 1

    def transfer(self, target: Transfer) -> None:
        """Only the next utterance belongs to the destination."""
        self.dialogue = None
        self.transferred = True
        self.source, self.number = "inbox", target.number
        self.agent, self.line_id = target.label, target.line_id
        self.response_id, self.end_call = target.response_id, target.end_call
        self.turn += 1

    def clear_audio(self):
        self.audio = b""
        self.progress = None
        self.progress_audio = b""
        if self.progress_task:
            self.progress_task.cancel()
            self.progress_task = None
        for task in self.parts.values():
            task.cancel()
        self.parts.clear()
        self.phrases.clear()

    def result(self):
        return {
            "id": self.id,
            "status": self.state,
            "reply": self.reply,
            "method": self.method,
            "device": self.device,
            **({"message_id": self.message_id} if self.message_id else {}),
        }

    def public(self, browser: str | None = None) -> dict:
        show_dialogue = (
            browser
            and self.browser == browser
            and self.device == "web"
            and self.state == "connected"
        )
        return {
            **self.result(),
            "source": self.source,
            "outgoing": self.outgoing,
            "agent": self.agent,
            "line_id": self.line_id,
            "browser": self.browser,
            "number": self.number,
            "question": "Разговор с диспетчером"
            if self.dialogue and not show_dialogue
            else self.question,
            "started": self.started,
            "picked": self.picked,
            "ended": self.ended,
            "expires": self.started + self.timeout if self.timeout else None,
            "audio": bool(self.audio),
            "audio_parts": len(self.phrases),
            "progress": self.progress,
            "progress_audio": bool(self.progress_audio),
            "progress_playback": self.progress_playback,
            "ringer": self.ringer,
            "turn": self.turn,
            "response_id": self.response_id,
            "end_call": self.end_call,
            "transferred": self.transferred,
            "queued_at": self.queued_at,
            "delivery_failed": self.delivery_failed,
        }

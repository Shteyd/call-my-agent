"""User-owned profile and notes. Audio is cached only in memory."""

import asyncio
import json
import time
from dataclasses import asdict

from ..inbox import RouteError
from ..llm import Provider, create_provider
from ..speech import Speech, relay
from ..speech.personal import PERSONAL
from ..speech.voices import DISPATCHER
from .dialogue import Dialogue
from .profile import MAX_NOTES, Profile, clean, normalize, private


class Dispatcher:
    """The store contains a profile and short user notes, never call history or API keys."""

    def __init__(self, inbox, provider: Provider | None = None, *, saved=None):
        self.inbox = inbox
        self.provider = provider if provider is not None else create_provider()
        self._greeting = None
        self.db = inbox.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS dispatcher_profile (
                singleton INTEGER PRIMARY KEY CHECK (singleton=1), config TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dispatcher_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT UNIQUE NOT NULL,
                text TEXT NOT NULL, updated REAL NOT NULL
            );
        """)
        row = self.db.execute("SELECT config FROM dispatcher_profile WHERE singleton=1").fetchone()
        self.profile = (
            Profile.parse(json.loads(row["config"]), saved=saved, restoring=True)
            if row
            else Profile()
        )

    def _direct(self, line_id):
        return line_id and any(
            row["id"] == line_id and row["direct"] for row in self.inbox.directory()
        )

    def parse_profile(self, data, speech, saved):
        """Validate UI input against installed voices, never against a path from the client."""
        trained = speech.trained if isinstance(speech, Speech) else None
        profile = Profile.parse(data, saved=saved, trained=trained)
        if profile.voice in DISPATCHER and not DISPATCHER[profile.voice].has_source:
            raise RouteError("Нет локального образца этого голоса. Выберите другой голос.")
        key = profile.tts_line
        if (
            key
            and key != self.profile.tts_line
            and (not self._direct(key) or not relay.active(speech.cache, key))
        ):
            raise RouteError("Канал озвучки недоступен. Проверьте подключение ПК.")
        return profile

    def speech_route(self, speech, profile):
        """A deliberate choice of TTS transport doesn't route a call or its microphone."""
        if (
            profile.voice == PERSONAL
            and self._direct(profile.tts_line)
            and isinstance(speech, Speech)
            and speech.relayed(profile.tts_line, profile.voice)
        ):
            return profile.tts_line
        return None

    async def render(self, speech, profile, text):
        text = profile.pronounce(text)
        if route := self.speech_route(speech, profile):
            return await speech.stream_wav(text, route, profile.voice)
        return await asyncio.to_thread(speech.synthesize_as, text, profile.voice, profile.engine)

    async def greeting_audio(self, speech, profile):
        """Reuse only this short, fixed greeting, even after the speech worker exits."""
        text = profile.pronounce(profile.greeting)
        key = (
            profile.voice,
            profile.engine,
            speech.speed,
            self.speech_route(speech, profile),
            text,
        )
        if self._greeting and self._greeting[0] == key:
            return self._greeting[1]
        audio = await self.render(speech, profile, profile.greeting)
        if audio:
            self._greeting = (key, audio)
        return audio

    def save(self, profile):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO dispatcher_profile VALUES(1,?)",
                (json.dumps(asdict(profile), ensure_ascii=False),),
            )
        self.profile = profile
        if not profile.enabled:
            self._greeting = None
        self.inbox.notify()

    def notes(self):
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT id,text FROM dispatcher_notes ORDER BY updated DESC,id DESC"
            )
        ]

    def remember(self, text):
        text = clean(text, 180)
        if not normalize(text) or private(text):
            raise RouteError("Не сохраняю пустые заметки, пароли, ключи и длинные номера.")
        if len(self.notes()) >= MAX_NOTES and not any(
            normalize(n["text"]) == normalize(text) for n in self.notes()
        ):
            raise RouteError("Память заполнена. Удалите ненужные заметки.")
        with self.db:
            self.db.execute(
                """INSERT INTO dispatcher_notes(label,text,updated) VALUES(?,?,?)
                ON CONFLICT(label) DO UPDATE SET text=excluded.text,updated=excluded.updated""",
                (normalize(text), text, time.time()),
            )

    def forget(self, note_id):
        if type(note_id) is not int or not 0 < note_id < 2**63:
            raise RouteError("Проверьте номер заметки.")
        with self.db:
            if not self.db.execute("DELETE FROM dispatcher_notes WHERE id=?", (note_id,)).rowcount:
                raise RouteError("Заметка уже удалена.")

    def begin(self):
        return Dialogue(self, self.profile)

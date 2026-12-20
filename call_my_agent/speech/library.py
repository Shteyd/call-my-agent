"""Explicitly saved speaker samples and stable per-session voice selections."""

import base64
import secrets
from dataclasses import dataclass, replace

from ..inbox import RouteError
from .backends import BACKENDS, REFERENCE_MODELS
from .personal import PERSONAL
from .studio import RATE, check_pcm, phrase, styles
from .voices import CATALOG, DISPATCHER

MAX_SAVED = 48


@dataclass(frozen=True, repr=False)
class SavedVoice:
    name: str
    engine: str
    pcm: bytes
    transcript: str
    style: str = ""

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict) or set(data) - {
            "name",
            "engine",
            "pcm",
            "transcript",
            "style",
        }:
            raise RouteError("Нужны имя, модель и фрагмент голоса.")
        engine = data.get("engine")
        if not isinstance(engine, str) or engine not in REFERENCE_MODELS:
            raise RouteError("Выберите модель для образца.")
        try:
            pcm = base64.b64decode(data.get("pcm"), validate=True)
        except (TypeError, ValueError) as exc:
            raise RouteError("Выберите фрагмент записи.") from exc
        check_pcm(pcm, RATE)
        text = data.get("transcript", "")
        if not text and REFERENCE_MODELS[engine].needs_transcript:
            raise RouteError("Распознайте запись или укажите, что в ней сказано.")
        if text:
            text = phrase(text, 400)
        if not isinstance(text, str):
            raise RouteError("Проверьте расшифровку.")
        style = data.get("style", "")
        if not isinstance(style, str) or (style and style not in styles(REFERENCE_MODELS[engine])):
            raise RouteError("Проверьте интонацию выбранной модели.")
        return cls(phrase(data.get("name"), 32), engine, pcm, text, style)


class VoiceLibrary:
    """The event loop owns writes. Workers receive only one selected clip, in memory."""

    def __init__(self, db, trained=None):
        self.db = db
        self.reserved = {s.name.casefold() for s in [*CATALOG.values(), *(trained or {}).values()]}
        db.executescript("""
            CREATE TABLE IF NOT EXISTS saved_voices (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, engine TEXT NOT NULL,
                pcm BLOB NOT NULL, transcript TEXT NOT NULL, style TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS line_voices (
                line_id TEXT PRIMARY KEY REFERENCES lines(id), voice TEXT NOT NULL
            );
        """)
        self.saved = {
            row["id"]: SavedVoice(
                row["name"], row["engine"], row["pcm"], row["transcript"], row["style"]
            )
            for row in db.execute("SELECT * FROM saved_voices ORDER BY rowid")
            if row["engine"] in REFERENCE_MODELS
        }

    def check_name(self, name, exclude=None):
        value = phrase(name, 32)
        other = [v.name for k, v in self.saved.items() if k != exclude]
        if value.casefold() in self.reserved or any(
            label.casefold() == value.casefold() for label in other
        ):
            raise RouteError("Это имя уже есть в библиотеке. Уточните имя или модель.")
        return value

    def add(self, profile):
        if len(self.saved) >= MAX_SAVED:
            raise RouteError("Библиотека полна. Удалите ненужный образец.")
        self.check_name(profile.name)
        key = "v_" + secrets.token_hex(8)
        with self.db:
            self.db.execute(
                "INSERT INTO saved_voices VALUES(?,?,?,?,?,?)",
                (key, profile.name, profile.engine, profile.pcm, profile.transcript, profile.style),
            )
        self.saved[key] = profile
        return key

    def require(self, key):
        if not isinstance(key, str) or key not in self.saved:
            raise RouteError("Сохранённый голос не найден.")
        return self.saved[key]

    def rename(self, key, name):
        old = self.require(key)
        new = self.check_name(name, key)
        with self.db:
            self.db.execute("UPDATE saved_voices SET name=? WHERE id=?", (new, key))
        self.saved[key] = replace(old, name=new)

    def overrides(self):
        return dict(
            self.db.execute("""
             SELECT line_id, voice FROM line_voices JOIN lines ON lines.id=line_id
             WHERE lines.archived IS NULL
        """)
        )

    def select(self, line_id, voice):
        # Recheck the persistent route after any slow backend download.
        if (
            not isinstance(line_id, str)
            or not self.db.execute(
                "SELECT 1 FROM lines WHERE id=? AND archived IS NULL", (line_id,)
            ).fetchone()
        ):
            raise RouteError("Линия уже отключена. Обновите список.")
        with self.db:
            if voice:
                self.db.execute("INSERT OR REPLACE INTO line_voices VALUES(?,?)", (line_id, voice))
            else:
                self.db.execute("DELETE FROM line_voices WHERE line_id=?", (line_id,))

    def delete(self, key, dispatcher_voice):
        self.require(key)
        if (
            key == dispatcher_voice
            or key in self.overrides().values()
            or self.db.execute("SELECT 1 FROM preferences WHERE voice=?", (key,)).fetchone()
        ):
            raise RouteError("Сначала выберите другой голос для линий или диспетчера.")
        with self.db:
            self.db.execute("DELETE FROM line_voices WHERE voice=?", (key,))
            self.db.execute("DELETE FROM saved_voices WHERE id=?", (key,))
        del self.saved[key]

    def describe(self, speech):
        if not speech:
            return []
        rows = []
        names = speech.line_voices | {key: v.name for key, v in self.saved.items()}
        for key, name in names.items():
            saved = self.saved.get(key)
            engine = speech.engine_for(key)
            cls = BACKENDS[engine]
            trained = key in speech.trained
            style = cls.styles.get(saved.style) if saved else None
            rows.append(
                {
                    "id": key,
                    "name": name,
                    "engine": engine,
                    "model": cls.title,
                    "saved": bool(saved),
                    "trained": trained,
                    "available": speech.available(engine),
                    "cached": speech.cached(engine),
                    "size": cls.size,
                    "style": style.name if style else "",
                    "seconds": round(len(saved.pcm) / (2 * RATE), 1) if saved else None,
                    "dispatcher": key in DISPATCHER or bool(saved) or trained,
                    "uses_pc": key == PERSONAL,
                }
            )
        return rows

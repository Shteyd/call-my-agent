"""Stored settings and helpers for the user's dictionary and preferences."""

import re
from dataclasses import dataclass, field

from ..inbox import RouteError
from ..speech.backends import DISPATCHER_MODELS
from ..speech.personal import PERSONAL, trained_id
from ..speech.voices import DISPATCHER

MAX_NOTES = 50
MAX_WORDS = 32
DEFAULT_ROLE = "Ты дружелюбная личная помощница. Говори спокойно и отвечай по существу."


def clean(value, limit, *, optional=False):
    if not isinstance(value, str):
        raise RouteError("Ожидается строка.")
    value = value.strip()
    if (not optional and not value) or len(value) > limit or not value.isprintable():
        raise RouteError(f"Проверьте текст. Допустимо до {limit} печатных символов.")
    return value


def normalize(value):
    return " ".join(re.findall(r"\w+", value.casefold().replace("ё", "е")))


def mentions(text, term):
    return " " + normalize(term) + " " in " " + normalize(text) + " "


@dataclass(frozen=True)
class Profile:
    enabled: bool = False
    name: str = "Вера"
    voice: str = "F5"
    address: str = ""
    form: str = "ты"
    role: str = DEFAULT_ROLE
    search: bool = True
    memory: bool = True
    glossary: list[dict] = field(default_factory=list)
    voice_model: str = ""
    gender: str = "auto"
    tts_line: str = ""

    @property
    def engine(self):
        """Profiles saved before the model selector keep their original sound."""
        if trained_id(self.voice):
            return PERSONAL
        return self.voice_model or DISPATCHER[self.voice].engine

    @property
    def grammar(self):
        if self.gender != "auto":
            return self.gender
        # The built-in dispatcher voices are feminine. A user's own voice
        # carries no information about the requested grammatical form.
        return "female" if self.voice in DISPATCHER else "neutral"

    @classmethod
    def parse(cls, data, *, saved=None, trained=None, restoring=False):
        if not isinstance(data, dict) or set(data) - cls.__dataclass_fields__.keys():
            raise RouteError("Проверьте настройки диспетчера.")
        p = cls(**data)
        if not isinstance(p.voice, str) or not isinstance(p.voice_model, str):
            raise RouteError("Проверьте голос и модель диспетчера.")
        sample = (saved or {}).get(p.voice)
        fixed_engine = None
        if trained_id(p.voice):
            # A Mac-only adapter can be unavailable in Docker. Keep the
            # stored choice, but only accept installed voices on a new edit.
            if not restoring and p.voice not in (trained or {}):
                raise RouteError("Дообученный голос недоступен на этом компьютере.")
            fixed_engine = PERSONAL
        elif sample:
            fixed_engine = sample.engine
        elif p.voice not in DISPATCHER:
            raise RouteError("Неизвестный голос диспетчера.")
        if (
            (fixed_engine and p.voice_model not in {"", fixed_engine})
            or (
                not fixed_engine
                and p.voice_model
                and (not DISPATCHER[p.voice].reference or p.voice_model not in DISPATCHER_MODELS)
            )
            or p.gender not in ("auto", "male", "female")
            or not isinstance(p.tts_line, str)
            or (
                p.tts_line and (p.voice != PERSONAL or not re.fullmatch("[a-f0-9]{32}", p.tts_line))
            )
            or p.form not in ("ты", "вы")
            or any(type(x) is not bool for x in (p.enabled, p.search, p.memory))
            or not isinstance(p.glossary, list)
            or len(p.glossary) > MAX_WORDS
        ):
            raise RouteError("Проверьте голос, обращение и словарь диспетчера.")
        words, used = [], set()
        for row in p.glossary:
            if not isinstance(row, dict):
                raise RouteError("Проверьте словарь.")
            term = clean(row.get("term"), 50)
            label = normalize(term)
            if not label or label in used:
                raise RouteError("Слово должно быть уникальным и содержать буквы или цифры.")
            used.add(label)
            words.append(
                {
                    "term": term,
                    "meaning": clean(row.get("meaning"), 180),
                    "say": clean(row.get("say", ""), 60, optional=True),
                }
            )
        return cls(
            enabled=p.enabled,
            name=clean(p.name, 30),
            voice=p.voice,
            voice_model=fixed_engine or p.voice_model,
            gender=p.gender,
            tts_line=p.tts_line,
            address=clean(p.address, 40, optional=True),
            form=p.form,
            role=clean(" ".join(p.role.split()) if isinstance(p.role, str) else "", 500),
            search=p.search,
            memory=p.memory,
            glossary=words,
        )

    @property
    def greeting(self):
        who = f", {self.address}" if self.address else ""
        hello = "Привет" if self.form == "ты" else "Здравствуйте"
        return f"{hello}{who}! Это {self.name}. Слушаю."

    def pronounce(self, text):
        words = {row["term"].casefold(): row["say"] for row in self.glossary if row["say"]}
        if not words:
            return text
        names = "|".join(map(re.escape, sorted(words, key=len, reverse=True)))
        return re.sub(
            rf"(?<!\w)({names})(?!\w)",
            lambda m: words.get(m[0].casefold(), m[0]),
            text,
            flags=re.IGNORECASE,
        )[:1000]


def private(text):
    return bool(
        re.search(
            r"парол|секрет|токен|пин[ -]?код|код (?:из|подтверждения)|номер карт|ключ (?:api|доступа)|"
            r"sk-[\w-]{8,}|bearer |(?:\d[ .\-]*){6,}|[\w.+-]+@[\w.-]+",
            text,
            re.IGNORECASE,
        )
    )

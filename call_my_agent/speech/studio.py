"""Validate one local synthesis request. The studio never receives a file path or URL."""

import base64
import shutil
from array import array
from dataclasses import dataclass

from ..inbox import RouteError
from .backends import DISPATCHER_MODELS, REFERENCE_MODELS
from .backends.base import ReferenceSynthesizer
from .voices import references

MIN_SECONDS = 3
MAX_SECONDS = 10
RATE = ReferenceSynthesizer.sample_rate
MAX_REQUEST = 4 * ((MAX_SECONDS * RATE * 2 + 2) // 3) + 16384


def styles(cls):
    return {
        key: style
        for key, style in cls.styles.items()
        if style.tempo == 1 or shutil.which("ffmpeg")
    }


def models(speech, *, dispatcher=False):
    registry = DISPATCHER_MODELS if dispatcher else REFERENCE_MODELS
    return [
        {
            "id": key,
            "title": cls.title,
            "size": cls.size,
            "available": bool(speech and speech.available(key)),
            "cached": bool(speech and speech.cached(key)),
            "needs_transcript": cls.needs_transcript,
            "studio_only": cls.studio_only,
            "styles": {k: s.name for k, s in styles(cls).items()},
        }
        for key, cls in registry.items()
    ]


def catalog(speech):
    return {
        "voices": [{"id": key, "name": v.name} for key, v in references().items()],
        "models": models(speech),
    }


def check_pcm(pcm, rate):
    if len(pcm) % 2 or not MIN_SECONDS * rate * 2 <= len(pcm) <= MAX_SECONDS * rate * 2:
        raise RouteError("Выберите от 3 до 10 секунд речи.")
    samples = array("h", pcm)
    if max(samples) - min(samples) < 200:
        raise RouteError("В записи слишком тихо. Попробуйте говорить ближе к микрофону.")


def phrase(value, limit):
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        raise RouteError(f"Введите текст длиной до {limit} знаков.")
    text = " ".join(value.split())
    if not text.isprintable() or not any(c.isalnum() for c in text):
        raise RouteError("Добавьте слова для озвучки.")
    return text


@dataclass(frozen=True, repr=False)
class Sample:
    engine: str
    text: str
    voice: str
    pcm: bytes = b""
    transcript: str = ""
    tempo: float = 1.0

    @classmethod
    def parse(cls, data):
        key = data.get("engine")
        voice = data.get("voice")
        if not isinstance(key, str) or key not in REFERENCE_MODELS:
            raise RouteError("Неизвестная модель студии.")
        text = phrase(data.get("text"), 180)
        selected = data.get("style", "")
        allowed = styles(REFERENCE_MODELS[key])
        if not isinstance(selected, str) or (selected and selected not in allowed):
            raise RouteError("Проверьте интонацию выбранной модели.")
        style = allowed.get(selected)
        tempo = 1.0
        if style:
            text = style.prefix + text
            tempo = style.tempo
        if voice != "custom":
            if not isinstance(voice, str) or voice not in references() or "pcm" in data:
                raise RouteError("Выберите голос студии.")
            return cls(key, text, voice, tempo=tempo)
        try:
            pcm = base64.b64decode(data.get("pcm"), validate=True)
        except (ValueError, TypeError) as exc:
            raise RouteError("Нужен фрагмент записи.") from exc
        check_pcm(pcm, RATE)
        transcript = data.get("transcript")
        if REFERENCE_MODELS[key].needs_transcript and not transcript:
            raise RouteError("Распознайте образец или впишите, что в нём сказано.")
        return cls(key, text, voice, pcm, phrase(transcript, 400) if transcript else "", tempo)

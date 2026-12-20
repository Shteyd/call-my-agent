"""Expose safe display metadata without importing inference libraries or fetching models."""

from .backends import BACKENDS
from .personal import PERSONAL
from .voices import CATALOG, DISPATCHER, sample_file


def public_voices(speech):
    engines = {
        key: {
            "model": backend.title,
            "size": backend.size,
            "available": bool(speech and speech.available(key)),
            "cached": bool(speech and speech.cached(key)),
        }
        for key, backend in BACKENDS.items()
    }
    rows = [
        {
            "id": key,
            "name": voice.name,
            "engine": voice.engine,
            "reference": bool(voice.reference),
            "language": voice.language,
            "dispatcher": key in DISPATCHER,
            "sample": voice.sample if sample_file(voice.sample) else "",
            "description": voice.description,
            **engines[voice.engine],
        }
        for key, voice in (DISPATCHER | CATALOG).items()
        if voice.has_source
    ]
    saved = getattr(speech, "saved", None)
    if isinstance(saved, dict):
        rows.extend(
            {
                "id": key,
                "name": sample.name,
                "engine": sample.engine,
                "reference": False,
                "language": "ru",
                "dispatcher": True,
                "sample": "",
                "saved": True,
                "description": "Сохранённый образец",
                **engines[sample.engine],
            }
            for key, sample in saved.items()
        )
    trained = getattr(speech, "trained", None)
    if isinstance(trained, dict):
        rows.extend(
            {
                "id": key,
                "name": adapter.name,
                "engine": PERSONAL,
                "reference": False,
                "language": "ru",
                "dispatcher": True,
                "trained": True,
                "uses_pc": key == PERSONAL,
                "sample": "",
                "description": "Дообученный голос",
                **engines[PERSONAL],
            }
            for key, adapter in trained.items()
        )
    return rows

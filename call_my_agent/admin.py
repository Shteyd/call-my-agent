"""The local control panel observes the phone without becoming a call recipient."""

import hashlib
import json
from dataclasses import asdict

from .inbox import RouteError
from .line import ACTIVE, Conflict
from .speech import Speech, relay, studio

PROFILE_FIELDS = ("enabled", "name", "voice", "voice_model", "search", "gender", "tts_line")


def directory(line, *, compact=False):
    """Socket metadata only. Looking at the keypad must never wake the remote GPU."""
    speech = line.speech
    for row in line.inbox.directory():
        item = {k: row[k] for k in ("id", "label", "number")} if compact else row
        item["pc_voice"] = isinstance(speech, Speech) and relay.active(speech.cache, row["id"])
        item["pc_recognition"] = isinstance(speech, Speech) and relay.active(
            speech.cache, row["id"], listen=True
        )
        yield item


def profile_fields(profile):
    return {key: getattr(profile, key) for key in PROFILE_FIELDS}


def version(line):
    # Message delivery, a waiting MCP client or a heartbeat doesn't invalidate
    # the user's selection. Replacing, moving or pairing a line always does.
    settings = [
        [
            (r["id"], r["number"], r["label"], r["unpaired"], r["direct"])
            for r in line.inbox.directory()
        ],
        line.preferences,
        line.voices,
        line.library.overrides(),
        profile_fields(line.dispatcher.profile),
    ]
    encoded = json.dumps(settings, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()[:24]


def check(request, *, required=False):
    stamp = request.headers.get("x-cma-config")
    if stamp is None and not required:
        return
    line = request.app.state.line
    if line.call and line.call.state in ACTIVE:
        raise Conflict("Идёт звонок. Изменения будут доступны после отбоя.")
    if stamp != version(line):
        raise Conflict("Настройки изменились. Обновите панель и проверьте выбор.")


def snapshot(line):
    service = line.dispatcher
    provider = service.provider
    speech = line.speech if isinstance(line.speech, Speech) else None
    # Deliberately omit call contents, API keys, pairing secrets, memory,
    # speech samples, transcripts, role and dictionary from this response.
    return {
        "revision": line.revision,
        "config": version(line),
        "desk": bool(line.desk and line.desk.ready),
        "busy": bool(line.call and line.call.state in ACTIVE),
        "speech": bool(speech),
        "lines": list(directory(line)),
        "preferences": line.preferences,
        "overrides": line.library.overrides(),
        "voices": line.library.describe(speech),
        "dispatcher": {
            **profile_fields(service.profile),
            "engine": service.profile.engine,
            "provider": provider.name,
            "ready": provider.ready,
            "supports_search": provider.supports_search,
            "models": studio.models(speech, dispatcher=True) if speech else [],
            "references": list(studio.references()),
        },
    }


def updated_profile(line, fields):
    if not fields or set(fields).difference(PROFILE_FIELDS):
        raise RouteError("Неизвестная настройка диспетчера.")
    # Merge against the latest profile so changing the voice can't replace
    # role, glossary, personal preferences or memory from another tab.
    data = asdict(line.dispatcher.profile)
    if "voice" in fields and fields["voice"] != data["voice"]:
        data["voice_model"] = ""
        data["tts_line"] = ""
    return line.dispatcher.parse_profile(data | fields, line.speech, line.library.saved)

"""Dispatcher profile, memory and test requests."""

import asyncio
import subprocess
from dataclasses import asdict

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from .. import admin
from ..inbox import RouteError
from ..speech import Speech, studio
from ..speech.catalog import public_voices
from ..speech.generate import validate as validate_audio
from ..speech.personal import PERSONAL
from ..speech.voices import CATALOG
from .common import (
    connected,
    read_json,
    require_idle,
    require_synthesis,
    string,
)


async def dispatcher(request):
    line = request.app.state.line
    service = line.dispatcher
    if request.method == "POST":
        if request.headers.get("x-call-my-agent") != "dispatcher":
            raise HTTPException(403)
        action = request.path_params["action"]
        data = await read_json(request)
        if action == "key":
            service.provider.set_key(data.get("key"))
        elif action == "note":
            service.remember(string(data, "text", 180))
        elif action == "forget":
            service.forget(data.get("id"))
        elif action == "audio":
            voice = data.get("voice")
            text = data.get("text")
            try:
                if (
                    isinstance(voice, str)
                    and isinstance(line.speech, Speech)
                    and voice in line.speech.trained
                ):
                    text = studio.phrase(text, 180)
                    require_synthesis(line, PERSONAL)
                elif isinstance(voice, str) and voice in line.library.saved:
                    text = studio.phrase(text, 180)
                    require_synthesis(line, line.library.saved[voice].engine)
                else:
                    validate_audio(text, voice)
                    require_synthesis(line, CATALOG[voice].engine)
                audio = await asyncio.to_thread(line.speech.synthesize_as, text.strip(), voice)
                return Response(audio, media_type="audio/wav")
            except ValueError as exc:
                raise RouteError(str(exc)) from exc
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                raise RouteError("Не удалось озвучить фразу. Проверьте загрузку модели.") from exc
        elif action in {"profile", "preview"}:
            profile = service.parse_profile(data, line.speech, line.library.saved)
            if action == "preview" or profile.enabled:
                require_synthesis(line, profile.engine)
                try:
                    if profile.engine != PERSONAL:
                        await asyncio.to_thread(line.speech.prepare_engine, profile.engine)
                    audio = await service.greeting_audio(line.speech, profile)
                    if action == "preview":
                        return Response(audio, media_type="audio/wav")
                except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
                    raise RouteError(
                        "Не удалось подготовить голос. Проверьте загрузку модели."
                    ) from exc
            # A preview can take seconds. A second tab may have removed the clip.
            require_idle(line)
            service.save(service.parse_profile(data, line.speech, line.library.saved))
        elif action == "test":
            # Preview has no local side effects. It never transfers or rings a handset.
            answer = await connected(request, service.begin().plan(string(data, "text", 800)))
            if answer.route_id:
                answer.text = answer.text.replace("Соединяю", "На телефоне соединю")
            if answer.note or answer.forget:
                answer.text = "В режиме проверки память не меняется."
            if answer.pending or answer.change:
                answer.text += " В режиме проверки линии не меняются."
            if answer.end:
                answer.text = "На телефоне попрощаюсь и завершу звонок."
            return JSONResponse({"text": answer.text, "sources": answer.sources})
        else:
            raise HTTPException(404)
    return JSONResponse(
        {
            "profile": asdict(service.profile),
            "lines": line.inbox.directory(),
            "notes": service.notes(),
            "model": service.provider.model,
            "provider": service.provider.name,
            "key_variable": service.provider.key_variable,
            "supports_search": service.provider.supports_search,
            "key_source": service.provider.key_source,
            "ready": service.provider.ready,
            "speech": bool(line.speech),
            "voices": public_voices(line.speech),
            "voice_models": studio.models(line.speech, dispatcher=True),
            "speed": line.preferences["speed"],
            "tts_lines": [
                {"id": row["id"], "number": row["number"]}
                for row in admin.directory(line)
                if row["direct"] and row["pc_voice"]
            ],
            "desk": bool(line.desk and line.desk.ready),
        }
    )

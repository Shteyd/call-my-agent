"""Control panel snapshots, previews and line changes."""

import asyncio
import subprocess

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from .. import admin
from ..inbox import RouteError
from ..speech import studio
from ..speech.personal import PERSONAL
from .common import (
    read_json,
    require_synthesis,
    wait_for_change,
)


async def control_panel(request):
    line = request.app.state.line
    if request.method == "GET":
        # An admin tab does not register as a browser handset or extend a call.
        await wait_for_change(request, line)
        return JSONResponse(admin.snapshot(line))
    if request.headers.get("x-call-my-agent") != "admin":
        raise HTTPException(403)
    action = request.path_params["action"]
    if action not in {"dispatcher", "preview"}:
        raise HTTPException(404)
    data = await read_json(request)
    admin.check(request, required=True)
    text = studio.phrase(data.pop("text", None), 180) if action == "preview" else None
    profile = admin.updated_profile(line, data)
    previous = line.dispatcher.profile
    prepare = profile.enabled and (
        not previous.enabled
        or (profile.voice, profile.engine, profile.tts_line, profile.name)
        != (previous.voice, previous.engine, previous.tts_line, previous.name)
    )
    if text or prepare:
        require_synthesis(line, profile.engine)
        try:
            if text:
                audio = await line.dispatcher.render(line.speech, profile, text)
                return Response(audio, media_type="audio/wav")
            if profile.engine != PERSONAL:
                await asyncio.to_thread(line.speech.prepare_engine, profile.engine)
            await line.dispatcher.greeting_audio(line.speech, profile)
        except (KeyError, RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            raise RouteError("Не удалось подготовить голос диспетчера. Проверьте модель.") from exc
    admin.check(request, required=True)
    line.dispatcher.save(admin.updated_profile(line, data))
    return JSONResponse(admin.snapshot(line))

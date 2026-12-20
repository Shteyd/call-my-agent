"""Voice settings, the saved voice library and temporary studio previews."""

import asyncio
import subprocess

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from .. import admin
from ..inbox import RouteError
from ..line import ACTIVE, Conflict
from ..speech import DEMO, RATE, Speech, studio
from ..speech.backends import BACKENDS
from ..speech.library import SavedVoice
from .common import (
    read_json,
    require_idle,
    require_synthesis,
    string,
)


async def voice(request):
    line = request.app.state.line
    if not line.speech:
        raise Conflict("Речь выключена.")
    data = await read_json(request)
    admin.check(request)
    name = string(data, "voice", 48)
    speed = data.get("speed", 1.0)
    pause = data.get("pause", 1.0)
    adaptive = data.get("adaptive", line.preferences["adaptive"])
    if (
        name not in line.voices
        or type(speed) not in (float, int)
        or not 0.8 <= speed <= 1.25
        or type(adaptive) is not bool
        or type(pause) not in (float, int)
        or not 0.6 <= pause <= 3
    ):
        raise RouteError("Неверные настройки речи.")
    require_idle(line)
    text = studio.phrase(data.get("text", DEMO), 180)
    try:
        if request.url.path == "/api/preview":
            sound = await asyncio.to_thread(line.speech.preview, name, speed, text)
            return Response(sound, media_type="audio/wav")
        await asyncio.to_thread(line.speech.prepare_voice, name)
    except Exception as exc:
        raise RouteError(
            "Не удалось подготовить голос. Проверьте интернет для первой загрузки."
        ) from exc
    require_idle(line)
    admin.check(request)
    if name not in line.voices:
        raise RouteError("Этот голос уже удалён.")
    line.settings(name, speed, pause, adaptive)
    if "x-cma-config" in request.headers:
        return JSONResponse(admin.snapshot(line))
    return JSONResponse(line.snapshot())


async def voice_library(request):
    line = request.app.state.line
    speech, library = line.speech, line.library
    if not isinstance(speech, Speech):
        raise Conflict("Для библиотеки включите локальную речь.")
    changed = None
    if request.method == "POST":
        if request.headers.get("x-call-my-agent") != "voices":
            raise HTTPException(403)
        action = request.path_params["action"]
        data = await read_json(request)
        admin.check(request)
        require_idle(line)
        if action == "assign":
            key = data.get("voice")
            target = data.get("line_id", "")
            if not isinstance(target, str) or not isinstance(key, str) or (not key and not target):
                raise RouteError("Выберите голос и назначение.")
            if key:
                if key not in line.voices:
                    raise RouteError("Голос недоступен.")
                require_synthesis(line, speech.engine_for(key))
                try:
                    await asyncio.to_thread(speech.prepare_voice, key)
                except (
                    KeyError,
                    RuntimeError,
                    OSError,
                    ValueError,
                    subprocess.SubprocessError,
                ) as exc:
                    raise RouteError(
                        "Не удалось подготовить голос. Проверьте загрузку модели."
                    ) from exc
                require_idle(line)
                admin.check(request)
                if key not in line.voices:
                    raise RouteError("Этот голос уже удалён.")
            if target:
                library.select(target, key)
            else:
                line.settings(**(line.preferences | {"voice": key}))
        elif action == "save":
            sample = SavedVoice.parse(data)
            require_synthesis(line, sample.engine)
            changed = library.add(sample)
        elif action == "rename":
            library.rename(data.get("voice"), data.get("name"))
        elif action == "remove":
            library.delete(data.get("voice"), line.dispatcher.profile.voice)
        else:
            raise HTTPException(404)
        speech.set_saved(library.saved)
        line.notify()
        if action == "assign" and "x-cma-config" in request.headers:
            return JSONResponse(admin.snapshot(line))
    return JSONResponse(
        {
            "new_voice": changed,
            "voices": library.describe(speech),
            "overrides": library.overrides(),
            "default": line.preferences["voice"],
            "speed": line.preferences["speed"],
            "dispatcher": line.dispatcher.profile.voice,
            "dispatcher_model": BACKENDS[line.dispatcher.profile.engine].title,
            "dispatcher_name": line.dispatcher.profile.name,
            "lines": list(admin.directory(line, compact=True)),
            "demo": DEMO,
        }
    )


async def voice_studio(request):
    state = request.app.state
    line = state.line
    if request.method == "GET":
        return JSONResponse(studio.catalog(line.speech))
    if request.headers.get("x-call-my-agent") != "studio":
        raise HTTPException(403)
    if not line.speech:
        raise Conflict("Для студии нужна локальная речь.")
    if state.studio_lock.locked():
        raise Conflict("Студия уже обрабатывает запись. Повторите после завершения.")

    def check_idle():
        if line.call and line.call.state in ACTIVE:
            raise Conflict("Сейчас идёт звонок. Дождитесь его окончания.")

    check_idle()
    async with state.studio_lock:
        try:
            action = request.path_params["action"]
            if action == "recognize":
                if request.headers.get("content-type") != "application/octet-stream":
                    raise RouteError("Ожидается запись с микрофона или из файла.")
                pcm = await request.body()
                studio.check_pcm(pcm, RATE)
                check_idle()
                text = await asyncio.to_thread(line.speech.recognize, pcm)
                return JSONResponse({"text": text})
            if action != "render":
                raise HTTPException(404)
            sample = studio.Sample.parse(await read_json(request))
            if not line.speech.available(sample.engine):
                raise Conflict(
                    "На Mac с Apple Silicon выполните uv sync --locked --inexact --extra mlx."
                )
            await asyncio.to_thread(line.speech.prepare_engine, sample.engine)
            check_idle()
            data = await asyncio.to_thread(
                line.speech.reference,
                sample.engine,
                sample.text,
                sample.voice,
                sample.pcm,
                sample.transcript,
                tempo=sample.tempo,
            )
            return Response(data, media_type="audio/wav")
        except RouteError:
            raise
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            raise RouteError(
                "Не удалось обработать запись. Проверьте загрузку модели и длину фразы."
            ) from exc

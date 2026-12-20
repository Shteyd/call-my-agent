"""Browser and CLI call lifecycle, voice submission and handset playback."""

import asyncio
import io
import re
import time
import wave

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

from .. import admin
from ..inbox import NUMBERS, RouteError
from ..line import Conflict
from ..speech import MAX_PCM, RATE
from ..turn import suggested_pause
from .common import (
    connected,
    read_json,
    string,
    tab,
    wait_for_change,
)


async def start(request):
    data = await read_json(request)
    line = request.app.state.line
    timeout = data.get("timeout", 180)
    if type(timeout) is not int or not 1 <= timeout <= 1800:
        raise RouteError("Время ожидания должно быть от 1 до 1800 секунд.")
    number = string(data, "number", 1, "1")
    if number not in (*NUMBERS, "0"):
        raise RouteError("Выберите одну кнопку от 1 до 9.")
    prompt = string(data, "question", 320)
    if not any(c.isalnum() for c in prompt):
        raise RouteError("Вопрос должен содержать буквы или цифры.")
    agent = string(data, "agent", 36, "Codex")
    if request.url.path == "/api/ask":
        result = await connected(request, line.ask(prompt, agent, number, timeout))
        return JSONResponse(result)
    line.start(
        question=prompt,
        agent=agent,
        number=number,
        timeout=timeout,
        source="demo",
        outgoing=data.get("outgoing") is True,
        browser=tab(request) if data.get("outgoing") is True else None,
    )
    return JSONResponse(line.snapshot(), status_code=201)


async def route_line(request):
    data = await read_json(request)
    admin.check(request)
    line = request.app.state.line
    number = string(data, "number", 1)
    if request.url.path == "/api/dial":
        line.dial(
            number,
            expected_id=data.get("line_id"),
            browser=tab(request),
            dispatcher=data.get("dispatcher") is True,
        )
    elif request.url.path == "/api/lines/move":
        line.inbox.move(number, string(data, "target", 1), data.get("line_id"))
    elif request.url.path == "/api/lines/create":
        invite = line.inbox.register(string(data, "label", 36), number, reserve=True)
        return JSONResponse(invite, status_code=201)
    else:
        route = line.inbox.by_number(number)
        if not route or route["id"] != data.get("line_id"):
            raise RouteError("Назначение кнопки изменилось. Выберите линию снова.")
        if request.url.path == "/api/lines/invite":
            return JSONResponse(line.inbox.invite(route["id"]))
        if request.url.path == "/api/lines/rename":
            line.inbox.rename(route["id"], string(data, "label", 36))
        elif request.url.path == "/api/lines/release":
            if line.call and not line.call.done.is_set() and line.call.line_id == route["id"]:
                raise Conflict("Сначала завершите разговор на этой линии.")
            line.inbox.admin(number, "release")
        else:
            raise HTTPException(404)
    if "x-cma-config" in request.headers:
        return JSONResponse(admin.snapshot(line))
    return JSONResponse(line.snapshot())


async def state(request):
    line = request.app.state.line
    if request.query_params.get("player") in {"progress", "ring"}:
        request.app.state.last_progress_player = time.monotonic()
    if request.query_params.get("player") == "ring":
        request.app.state.last_ring_player = time.monotonic()
    line.heartbeat(tab(request))
    await wait_for_change(request, line)
    return JSONResponse(
        {
            **line.snapshot(tab(request)),
            "web_build": request.app.state.web_build,
            "direct_supported": line.inbox.direct_enabled,
        }
    )


async def audio(request):
    line = request.app.state.line
    progress = request.query_params.get("progress")
    if progress is not None:
        call = line.require(request.path_params["id"], {"waiting"}, "web")
        if not call.progress_audio or progress != call.message_id:
            raise Conflict("Реплика уже недоступна.")
        if not call.progress_until:
            with wave.open(io.BytesIO(call.progress_audio)) as wav:
                duration = wav.getnframes() / wav.getframerate()
            call.progress_until = time.monotonic() + duration + 0.10
            call.progress_playback = "requested"
        return Response(call.progress_audio, media_type="audio/wav")
    call = line.require(request.path_params["id"], {"connected", "transcribing"}, "web")
    if not call.audio:
        raise HTTPException(404)
    turn = request.query_params.get("turn")
    index = request.query_params.get("part", "0")
    if turn is not None and turn != str(call.turn):
        raise Conflict("Разговор уже продолжился.")
    if not re.fullmatch("[0-9]{1,2}", index):
        raise HTTPException(404)
    sound = call.audio
    if turn is None and len(call.phrases) > 1:
        # A tab loaded before a server update expects one complete WAV.
        sound = await line._render(call.question, call.dialogue, voice=line.voice_for(call.line_id))
    elif int(index):
        part = line.part(call, int(index))
        try:
            sound = await asyncio.shield(part)
        except asyncio.CancelledError:
            if not part.cancelled():
                raise
            raise Conflict("Воспроизведение прервано.") from None
    if not sound or call.done.is_set() or (turn is not None and turn != str(call.turn)):
        raise Conflict("Фрагмент уже недоступен.")
    return Response(sound, media_type="audio/wav")


async def action(request):
    line = request.app.state.line
    call_id = request.path_params["id"]
    op = request.path_params["op"]
    current = line.require(call_id)
    if op != "takeover" and current.browser and current.browser != tab(request):
        raise Conflict("Этот звонок открыт в другой вкладке.")
    if op == "pickup":
        line.pickup(call_id, browser=tab(request))
    elif op == "ringer":
        if not tab(request):
            raise HTTPException(403)
        line.ring_mode(call_id, string(await read_json(request), "mode", 8))
        return JSONResponse({"ringer": current.ringer})
    elif op == "warm":
        line.warm(line.require(call_id, {"connected"}, "web"))
        return JSONResponse({"ok": True})
    elif op == "takeover":
        line.take_over(call_id, tab(request))
    elif op == "hangup":
        line.finish(line.require(call_id))
    elif op == "callback":
        msg = (await read_json(request)).get("message_id")
        if current.browser and current.browser != tab(request):
            raise Conflict("Разговор перенесён в другую вкладку.")
        line.request_callback(call_id, msg)
    elif op == "playback":
        data = await read_json(request)
        call = line.require(call_id, {"waiting"}, "web")
        if (
            (call.browser and call.browser != tab(request))
            or not call.progress_audio
            or data.get("message_id") != call.message_id
        ):
            raise Conflict("Другая реплика или вкладка.")
        state = data.get("state")
        if state not in ("playing", "finished", "failed"):
            raise RouteError("Неизвестное состояние аудио.")
        call.progress_playback = state
        if state != "playing":
            call.progress_until = 0
        return JSONResponse({"ok": True})
    elif op == "shown":
        line.shown(call_id, (await read_json(request)).get("response_id"))
    elif op == "dispatcher":
        await read_json(request)
        line.return_to_dispatcher(current, "web")
    elif op == "reply":
        data = await read_json(request)
        method = string(data, "method", 8, "text")
        reply = string(data, "reply", 240000)
        if method not in {"text", "voice", "keypad"}:
            raise RouteError("Неизвестный способ ответа.")
        if (
            method == "keypad"
            and not (current.dialogue and reply == "#")
            and not re.fullmatch(r"[0-9]{1,32}", reply)
        ):
            raise RouteError("Ожидается от 1 до 32 цифр.")
        line.reply(call_id, reply, method)
    elif op in {"transcribe", "chunk", "probe"}:
        pcm = await request.body()
        if (
            request.headers.get("content-type") != "application/octet-stream"
            or len(pcm) % 2
            or not 0 < len(pcm) <= MAX_PCM
        ):
            raise RouteError("Ожидается до 25 секунд моно PCM 16 кГц, 16 бит.")
        if op in {"chunk", "probe"}:
            line.require(call_id, {"connected"}, "web")
            if not line.speech:
                raise Conflict("Распознавание выключено.")
            line.heartbeat(tab(request))
            text = await asyncio.to_thread(line.speech.recognize, pcm)
            line.require(call_id, {"connected"}, "web")
            if current.browser and current.browser != tab(request):
                raise Conflict("Разговор перенесён в другую вкладку.")
            if op == "probe":
                return JSONResponse(
                    {"text": text, "pause": suggested_pause(text, len(pcm) / (RATE * 2))}
                )
            return JSONResponse({"text": text})
        text = await line.transcribe(call_id, pcm)
        return JSONResponse({"text": text, **line.snapshot()})
    else:
        raise HTTPException(404)
    return JSONResponse(line.snapshot())

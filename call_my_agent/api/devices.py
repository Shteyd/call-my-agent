"""Explicit, CLI-only connections to a SIP handset or a local agent session."""

import asyncio
import re
import subprocess

from starlette.responses import JSONResponse

from ..desk import Desk
from ..inbox import RouteError, digest, valid_label
from ..line import Conflict
from ..pairing import Pairing
from ..paths import LOCAL
from .common import (
    connected,
    read_json,
    require_cli,
    string,
)


async def stop(request):
    require_cli(request, "stop")
    if request.app.state.docker:
        raise Conflict("Остановите телефон в Docker Desktop или командой docker compose stop.")
    line = request.app.state.line
    if line.call and not line.call.done.is_set():
        raise Conflict("Сначала завершите текущий разговор.")
    request.app.state.server.should_exit = True
    line.notify()
    return JSONResponse({"stopping": True})


async def configure_direct(request, adapter):
    """Only a local adapter with its own key can initiate a pairing."""
    require_cli(request, adapter.command)
    if request.app.state.docker:
        raise Conflict(f"Для прямой связи с {adapter.name} запустите телефон на Mac.")
    data = await read_json(request)
    try:
        session = adapter.address(string(data, "session", 128))
    except ValueError as exc:
        raise RouteError(f"Неверный адрес чата {adapter.name}.") from exc
    key = string(data, "line_key", 128)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", key):
        raise RouteError("Неверный формат ключа.")
    op = string(data, "action", 12)
    line = request.app.state.line
    inbox = line.inbox
    existing = inbox.session_line(session, digest(key))
    if op == "attach":
        existing = inbox.attach(session, key)
    elif op not in {"connect", "move", "status", "disconnect"}:
        raise RouteError(f"Неизвестная команда {adapter.name}.")
    if existing and op == "disconnect":
        if line.call and not line.call.done.is_set():
            raise Conflict("Сначала завершите звонок.")
        inbox.admin(existing["number"], "release")
        return JSONResponse({"status": "disconnected"})
    if existing and op != "move":
        return JSONResponse(
            {
                "status": "linked",
                "number": existing["number"],
                "label": existing["label"],
            }
        )
    if not existing and op != "connect":
        return JSONResponse({"status": "unlinked"})
    if not existing and (state := inbox.key_state(digest(key))):
        if state == "revoked":
            return JSONResponse({"status": "revoked"})
        raise Conflict(f"У ключа уже есть линия. Подключите её через {adapter.command} --attach.")
    label = existing["label"] if existing else valid_label(string(data, "label", 36))
    intro = string(data, "intro", 150, f"Привет! Это агент из чата «{label}».")
    if not intro.isprintable() or not any(ch.isalnum() for ch in intro):
        raise RouteError("Представьтесь одной короткой фразой.")
    pairing = Pairing(session, digest(key), label, existing["id"] if existing else None)
    return JSONResponse(await connected(request, line.pair(pairing, intro)))


async def configure_desk(request):
    """Only the local CLI may opt into the LAN listener. No browser requests."""
    require_cli(request, "desk")
    if request.app.state.docker:
        raise Conflict("Для SIP остановите контейнер и запустите ./cma serve --desk IP на Mac.")
    data = await read_json(request)
    address = string(data, "address", 15)
    port, local = data.get("sip_port", 5060), data.get("listen_port", 5060)
    if type(port) is not int or type(local) is not int:
        raise RouteError("Ожидаются числовые порты SIP.")
    line = request.app.state.line
    async with request.app.state.desk_lock:
        if line.call and not line.call.done.is_set():
            raise Conflict("Сначала завершите текущий разговор.")
        if line.desk and (address == "off" or not line.desk.ready):
            old, line.desk = line.desk, None
            await old.close()
            line.notify()
        if address == "off":
            return JSONResponse({"desk": False})
        if not line.speech:
            raise Conflict("Включите локальную речь до подключения телефона.")
        if line.desk:
            desk = line.desk
            if (desk.address, desk.port, desk.listen_port) != (address, port, local):
                raise Conflict("Сначала отключите текущий аппарат командой ./cma desk off.")
        else:
            try:
                desk = await asyncio.to_thread(Desk, address, port, local)
                await desk.open(line)
            except (
                OSError,
                RuntimeError,
                ValueError,
                subprocess.SubprocessError,
                TimeoutError,
            ) as exc:
                raise RouteError(
                    f"Не удалось подключить SIP. Проверьте адрес, UDP-порт и {LOCAL / 'build.log'}. {exc}"
                ) from exc
            line.desk = desk
            line.notify()
        return JSONResponse({"desk": True, "host": desk.local, "port": desk.listen_port})


async def quality(request):
    desk = request.app.state.line.desk
    return JSONResponse({"last_call": desk.last_media if desk else None})

"""HTTP request validation, cancellation and idle checks."""

import asyncio
import contextlib
import re

from starlette.exceptions import HTTPException

from ..inbox import RouteError
from ..line import ACTIVE, Conflict


async def read_json(request):
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise RouteError("Ожидается JSON.")
    try:
        data = await request.json()
        if isinstance(data, dict):
            return data
    except (ValueError, RecursionError):
        pass
    raise RouteError("Нужен объект JSON.")


def string(data, name, limit, default=""):
    value = data.get(name, default)
    if not isinstance(value, str) or len(value.strip()) > limit or not value.strip():
        raise RouteError(f"Поле {name} должно содержать от 1 до {limit} символов.")
    if re.search(r"[\x00-\x08\x0b-\x1f\ud800-\udfff]", value):
        raise RouteError(f"Недопустимый символ в поле {name}.")
    return value.strip()


async def connected(request, coroutine):
    """Cancel pending browser/CLI operations when their HTTP client disappears."""

    async def monitor():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    worker = asyncio.create_task(coroutine)
    socket = asyncio.create_task(monitor())
    try:
        await asyncio.wait((worker, socket), return_when=asyncio.FIRST_COMPLETED)
        if worker.done():
            return worker.result()
        raise HTTPException(499)
    finally:
        for task in (worker, socket):
            task.cancel()
        await asyncio.gather(worker, socket, return_exceptions=True)


def tab(request):
    client = request.headers.get("x-cma-tab", "")
    return client if re.fullmatch(r"[a-f0-9]{32}", client) else None


async def wait_for_change(request, line):
    if request.query_params.get("since") == line.revision:
        with contextlib.suppress(TimeoutError):
            await connected(request, asyncio.wait_for(line.changed.wait(), 18))


def require_idle(line):
    if line.call and line.call.state in ACTIVE:
        raise Conflict("Сейчас идёт звонок. Дождитесь его окончания.")


def require_synthesis(line, engine):
    if not line.speech:
        raise Conflict("Для прослушивания включите локальную речь.")
    if not line.speech.available(engine):
        raise Conflict(
            "Для этого голоса на Mac с Apple Silicon выполните uv sync --locked --inexact --extra mlx."
        )
    require_idle(line)


def require_cli(request, command):
    if (
        "origin" in request.headers
        or "sec-fetch-site" in request.headers
        or request.headers.get("x-call-my-agent") != command
    ):
        raise HTTPException(403)

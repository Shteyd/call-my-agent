"""One loopback socket for the browser, the CLI and MCP Streamable HTTP."""

import asyncio
import contextlib
import hashlib
import mimetypes
import re
import sys
import time
from functools import partial
from pathlib import Path

from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from . import __version__
from .api.admin import control_panel
from .api.calls import action, audio, route_line, start, state
from .api.devices import configure_desk, configure_direct, quality, stop
from .api.dispatcher import dispatcher
from .api.voices import voice, voice_library, voice_studio
from .fonts import load_fonts
from .harnesses import BUILTINS
from .harnesses.mcp_tools import tools_for
from .inbox import RouteError
from .line import Conflict, Line
from .paths import speech_dir
from .speech import MAX_PCM, studio
from .speech.voices import sample_file

WEB = Path(__file__).parent / "web"
WEB_PAGES = {"index.html", "dispatcher.html", "studio.html", "voices.html", "admin.html"}


def web_assets(*, docker: bool, download_fonts: bool = False) -> dict[str, bytes]:
    """Freeze a consistent revision of the browser client for the server's lifetime."""
    host = b"Docker" if docker else b"Mac" if sys.platform == "darwin" else b"Linux"
    device = (WEB / "device.html").read_bytes()
    assets = {}
    for path in WEB.iterdir():
        if path.name in WEB_PAGES:
            page = path.read_bytes().replace(b"<!-- desk-phone -->", device)
            assets[path.name] = page.replace(b"{{localHost}}", host)
        elif re.fullmatch(r"[a-z0-9-]+\.(css|js|svg)", path.name):
            assets[path.name] = path.read_bytes()
    fonts = load_fonts(speech_dir(), download=download_fonts)
    if fonts:
        assets.update(fonts)
    else:
        # An empty stylesheet leaves the system stacks in effect without a single 404.
        assets["fonts.css"] = b""
    return assets


class LocalOnly:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        if (
            not re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::\d{1,5})?", host)
            or headers.get("origin", f"http://{host}") != f"http://{host}"
            or (
                scope["path"].startswith(("/api/", "/mcp"))
                and headers.get("sec-fetch-site") == "cross-site"
            )
        ):
            return await Response(status_code=403)(scope, receive, send)

        async def secure_send(message):
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                h["cache-control"] = "no-store"
                h["x-content-type-options"] = "nosniff"
                h["content-security-policy"] = (
                    "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                    "script-src 'self'; style-src 'self' 'unsafe-inline'; media-src 'self' blob:"
                )
            await send(message)

        await self.app(scope, receive, secure_send)


async def health(request):
    speech = request.app.state.line.speech is not None
    ready = request.url.path != "/api/ready" or speech
    return JSONResponse(
        {
            "service": "call-my-agent",
            "version": __version__,
            "runtime": "docker" if request.app.state.docker else "native",
            "speech": speech,
            "ring_player_recent": time.monotonic() - request.app.state.last_ring_player < 35,
            "progress_player_recent": time.monotonic() - request.app.state.last_progress_player
            < 35,
        },
        status_code=200 if ready else 503,
    )


async def static(request):
    asset = request.path_params.get("asset", "index.html")
    if sample := sample_file(asset):
        # Native audio controls can request a byte range before playing or seeking.
        return FileResponse(sample, media_type="audio/mpeg")
    if asset in {"admin", "dispatcher", "studio", "voices"}:
        asset += ".html"
    if asset not in request.app.state.assets:
        raise HTTPException(404)
    return Response(request.app.state.assets[asset], media_type=mimetypes.guess_type(asset)[0])


async def error(request, exc):
    return JSONResponse({"error": str(exc)}, status_code=409 if isinstance(exc, Conflict) else 400)


def create_app(
    speech=None,
    desk=None,
    inbox=None,
    port=8765,
    *,
    docker=False,
    download_fonts=False,
    provider=None,
    harnesses=BUILTINS,
):
    line = Line(speech, desk, inbox, provider=provider, harnesses=harnesses)
    line.inbox.direct_enabled = not docker
    mcp = tools_for(port, line)
    app = mcp.streamable_http_app(
        stateless_http=True, json_response=True, max_request_body_size=65536
    )
    app.state.line = line
    app.state.docker = docker
    app.state.last_progress_player = float("-inf")
    app.state.last_ring_player = float("-inf")
    app.state.desk_lock = asyncio.Lock()
    app.state.studio_lock = asyncio.Lock()
    app.state.assets = web_assets(docker=docker, download_fonts=download_fonts)
    signature = hashlib.sha256()
    for name, content in sorted(app.state.assets.items()):
        signature.update(name.encode())
        signature.update(content)
    app.state.web_build = signature.hexdigest()[:12]
    app.add_middleware(LocalOnly)
    app.add_exception_handler(RouteError, error)
    app.add_exception_handler(Conflict, error)
    sdk_lifespan = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with sdk_lifespan(app):
            try:
                if desk:
                    await desk.open(line)
                yield
            finally:
                await line.shutdown()
                if line.desk:
                    await line.desk.close()

    app.router.lifespan_context = lifespan
    app.router.routes.extend(
        [
            Route("/", static),
            Route("/api/health", health),
            Route("/api/ready", health),
            Route("/api/quality", quality),
            Route("/api/admin", control_panel),
            Route("/api/admin/{action}", control_panel, methods=["POST"], max_body_size=4096),
            Route("/api/studio", voice_studio),
            Route("/api/voices", voice_library),
            Route(
                "/api/voices/{action}",
                voice_library,
                methods=["POST"],
                max_body_size=studio.MAX_REQUEST,
            ),
            Route(
                "/api/studio/{action}",
                voice_studio,
                methods=["POST"],
                max_body_size=studio.MAX_REQUEST,
            ),
            Route("/api/dispatcher", dispatcher),
            Route("/api/dispatcher/{action}", dispatcher, methods=["POST"], max_body_size=65536),
            Route("/api/stop", stop, methods=["POST"], max_body_size=1024),
            Route("/api/desk", configure_desk, methods=["POST"], max_body_size=1024),
            *(
                Route(
                    f"/api/{adapter.command}",
                    partial(configure_direct, adapter=adapter),
                    methods=["POST"],
                    max_body_size=2048,
                )
                for adapter in harnesses.direct
            ),
            Route("/api/preferences", voice, methods=["POST"], max_body_size=1024),
            Route("/api/preview", voice, methods=["POST"], max_body_size=4096),
            Route("/api/state", state),
            Route("/api/calls", start, methods=["POST"], max_body_size=16384),
            Route("/api/ask", start, methods=["POST"], max_body_size=16384),
            Route("/api/dial", route_line, methods=["POST"], max_body_size=1024),
            Route("/api/lines/{action}", route_line, methods=["POST"], max_body_size=1024),
            Route("/api/calls/{id}/audio", audio),
            Route("/api/calls/{id}/{op}", action, methods=["POST"], max_body_size=MAX_PCM),
            Route("/{asset}", static),
        ]
    )
    return app

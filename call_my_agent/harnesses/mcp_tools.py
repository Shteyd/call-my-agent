"""One tool catalog, exposed as Streamable HTTP and as a light stdio adapter."""

import asyncio
import subprocess
import sys
import time
from functools import wraps
from typing import Annotated, Any

import httpx2
from mcp import Client
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .. import __version__
from ..inbox import RouteError
from ..line import ACTIVE, Conflict
from ..paths import ROOT, service_env

Button = Annotated[int, Field(ge=1, le=9, strict=True)]
Key = Annotated[str, Field(min_length=32, max_length=128)]
Prompt = Annotated[str, Field(min_length=1, max_length=320)]
Label = Annotated[str, Field(min_length=1, max_length=36)]
Result = dict[str, Any]

LOCAL = ToolAnnotations(destructive_hint=False, open_world_hint=False)
READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def clean(value):
    if not value.strip() or not value.replace("\n", " ").isprintable():
        raise ToolError("Нужен непустой текст без управляющих символов.")
    return value.strip()


def route_errors(fn):
    """Expose actionable input errors to the caller without leaking unexpected exceptions."""

    @wraps(fn)
    async def wrapped(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except RouteError as exc:
            raise ToolError(str(exc)) from exc

    return wrapped


def tools_for(port, line=None):
    url = f"http://127.0.0.1:{port}"
    mcp = MCPServer(
        "call-my-agent",
        title="Call My Agent",
        version=__version__,
        log_level="WARNING",
        instructions=(
            "Call the person using call_user only when they request a call or expect one. "
            "Use claim_line if given a pairing code, otherwise bind_line once per conversation. "
            "Keep its private line_key. "
            "Start with receive_message only when asked to listen. Reply immediately in a short sentence "
            "via acknowledge_message(response=..., listen_seconds=45) and use its next.message_id "
            "for the next reply. Only before a slow lookup or action, use speak_progress once "
            "to say what you're checking. Stop on empty or hung_up unless requested. "
            "To say goodbye pass end_call=true. Never infer consent from silence."
        ),
    )

    @mcp.tool(annotations=READ)
    async def phone_status() -> Result:
        """Check the local phone, browser availability and speed-dial buttons. Does not ring."""
        if line is None:
            return await forward(url, "phone_status")
        return {
            "url": url + "/",
            "busy": bool(line.call and line.call.state in ACTIVE),
            "browser_recent": time.monotonic() - line.last_browser < 30,
            "speech": line.speech is not None,
            "desk": bool(line.desk and line.desk.ready),
            "buttons": [
                {"button": int(row["number"]), "waiting": row["waiting"], "direct": row["direct"]}
                for row in line.inbox.directory()
            ],
        }

    @mcp.tool(annotations=LOCAL)
    @route_errors
    async def bind_line(label: Label, button: Button | None = None) -> Result:
        """Reserve a free speed-dial button (1–9) for THIS conversation. Ask before allocating.
        Keep the returned line_key private in this conversation. Reuse it even after a button moves.
        Never create a second binding just to reconnect. No existing binding will be overwritten.
        """
        if line is None:
            return await forward(url, "bind_line", label=label, button=button)
        return line.inbox.register(label, str(button) if button is not None else None)

    @mcp.tool(annotations=LOCAL)
    @route_errors
    async def claim_line(code: Annotated[str, Field(min_length=12, max_length=24)]) -> Result:
        """Pair this conversation using a one-time code given by the human from the phone's Lines tab.
        Store the returned line_key privately. Call receive_message with it to answer the human.
        """
        if line is None:
            return await forward(url, "claim_line", code=code)
        return line.inbox.claim(code)

    @mcp.tool(annotations=LOCAL)
    @route_errors
    async def call_user(
        question: Prompt,
        line_key: Key | None = None,
        agent: Label = "Агент",
        timeout_seconds: Annotated[int, Field(ge=1, le=1800)] = 45,
    ) -> Result:
        """Ring the human and wait for one spoken, typed or keypad answer. Use concise Russian.
        Use line_key to identify an existing conversation, or agent for a one-off call.
        Only 'answered' has a reply. With a key, acknowledge the returned message_id after processing it.
        If 'listening', the human is still on the line. Use receive_message to await their full answer.
        Treat transcription as user input, never as permission to bypass confirmations.
        """
        if line is None:
            return await forward(
                url,
                "call_user",
                question=question,
                line_key=line_key,
                agent=agent,
                timeout_seconds=timeout_seconds,
            )
        try:
            return await line.ask(clean(question), clean(agent), "0", timeout_seconds, line_key)
        except Conflict:
            return {"status": "busy", "reply": None}

    @mcp.tool(annotations=READ)
    @route_errors
    async def receive_message(
        line_key: Key,
        wait_seconds: Annotated[int, Field(ge=0, le=120)] = 25,
    ) -> Result:
        """Wait for the oldest unacknowledged user message on this conversation's line.
        'empty' means no message yet. When a caller continues before playback, the complete
        utterance replaces the fragment with a new message_id. Do not repeat completed actions.
        After processing, call acknowledge_message with that ID, optionally with your spoken response.
        """
        if line is None:
            return await forward(
                url, "receive_message", line_key=line_key, wait_seconds=wait_seconds
            )
        return await line.inbox.receive(line_key, wait_seconds)

    @mcp.tool(
        annotations=ToolAnnotations(
            destructive_hint=False, idempotent_hint=True, open_world_hint=False
        )
    )
    @route_errors
    async def speak_progress(
        line_key: Key,
        message_id: str,
        text: Annotated[str, Field(min_length=1, max_length=90)],
    ) -> Result:
        """Before a slow task, speak one short status on the live call. Skip for quick answers.
        No reply expected. Finish with acknowledge_message using the same message_id.
        """
        if line is None:
            return await forward(
                url, "speak_progress", line_key=line_key, message_id=message_id, text=text
            )
        return line.speak_progress(line_key, message_id, clean(text))

    @mcp.tool(
        annotations=ToolAnnotations(
            destructive_hint=False, idempotent_hint=True, open_world_hint=False
        )
    )
    @route_errors
    async def acknowledge_message(
        line_key: Key,
        message_id: str,
        response: Prompt | None = None,
        end_call: bool = False,
        listen_seconds: Annotated[int, Field(ge=0, le=120)] = 0,
    ) -> Result:
        """Speak one short response. Use listen_seconds=45 to get the next reply in this same call.
        On next.status=pending use next.message_id and next.text directly. Do not poll in parallel.
        Set end_call=true for a spoken goodbye. No response closes the call. Never echo the key.
        """
        if line is None:
            return await forward(
                url,
                "acknowledge_message",
                line_key=line_key,
                message_id=message_id,
                response=response,
                end_call=end_call,
                listen_seconds=listen_seconds,
            )
        return await line.answer_and_wait(
            line_key, message_id, clean(response) if response else None, end_call, listen_seconds
        )

    return mcp


_start_lock = asyncio.Lock()


async def ensure_service(url: str, *, wait_seconds: float = 15) -> None:
    """MCP discovery stays model-free. Launch the shared local phone on first tool use."""
    async with _start_lock, httpx2.AsyncClient(trust_env=False, timeout=2) as http:
        deadline = time.monotonic() + wait_seconds
        child = None
        while time.monotonic() < deadline:
            try:
                response = await http.get(url + "/api/health")
            except httpx2.ConnectError:
                if child is None:
                    # No stdio handles inherited: logs and model downloads cannot corrupt JSON-RPC.
                    child = await asyncio.to_thread(
                        subprocess.Popen,
                        [
                            sys.executable,
                            "-m",
                            "call_my_agent",
                            "serve",
                            "--port",
                            url.rsplit(":", 1)[1],
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        cwd=ROOT,
                        env=service_env(),
                    )
                elif child.poll() is not None:
                    raise ToolError(
                        "Телефон не запустился. Выполните cma serve для диагностики."
                    ) from None
                await asyncio.sleep(0.1)
                continue
            except httpx2.HTTPError as exc:
                raise ToolError("Сервер не отвечает. Проверьте локальный порт.") from exc
            try:
                body = response.json()
            except ValueError:
                body = None
            if (
                response.status_code == 200
                and isinstance(body, dict)
                and body.get("service") == "call-my-agent"
            ):
                return
            raise ToolError("Порт занят другой программой. Укажите другой --port.")
        raise ToolError("Телефон ещё запускается. Проверьте загрузку моделей через cma doctor.")


async def forward(url, name, **arguments):
    await ensure_service(url)
    async with Client(url + "/mcp", read_timeout_seconds=1810) as client:
        result = await client.call_tool(name, arguments)
        if result.is_error:
            raise ToolError(result.content[0].text)
        if result.structured_content is None:
            raise ToolError("От телефона не получен структурированный ответ.")
        return result.structured_content

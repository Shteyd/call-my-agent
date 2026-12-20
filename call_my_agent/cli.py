"""Run the phone or ask one question from another program."""

import argparse
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from urllib import error, request

from . import __version__

PORT = 8765


class PhoneError(Exception):
    """A local command could not be delivered to the running phone."""


def post(port: int, action: str, payload: dict, *, timeout: int) -> dict:
    """Send local requests without consulting proxy settings or forwarding redirects."""
    url = f"http://127.0.0.1:{port}/api/{action}"
    headers = {"Content-Type": "application/json"}
    if action != "ask":
        headers["X-Call-My-Agent"] = action
    body = json.dumps(payload, ensure_ascii=False).encode()
    req = request.Request(url, body, headers)
    client = request.build_opener(request.ProxyHandler({}), NoRedirects())
    try:
        with client.open(req, timeout=timeout) as response:
            state = json.load(response)
    except error.HTTPError as exc:
        with exc:
            try:
                message = json.load(exc).get("error")
            except (AttributeError, ValueError):
                message = None
        if not isinstance(message, str) or not message:
            message = f"Ошибка HTTP {exc.code}. Проверьте версию локального сервера."
        raise PhoneError(message) from exc
    except (OSError, ValueError) as exc:
        raise PhoneError(f"Нет связи с телефоном. Запустите cma serve --port {port}.") from exc
    if not isinstance(state, dict):
        raise PhoneError("На этом порту отвечает другое приложение.")
    return state


class NoRedirects(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def control(args: argparse.Namespace) -> int:
    data = {}
    if args.cmd == "desk":
        data = {"address": args.address, "sip_port": args.sip_port, "listen_port": args.listen_port}
        if args.address != "off":
            print("При первой сборке SIP может потребоваться несколько минут.", flush=True)
    state = post(args.port, args.cmd, data, timeout=600)
    if args.cmd == "stop" and state.get("stopping"):
        print("Останавливаю телефон. Линии и сообщения сохранятся.")
    elif args.cmd == "desk" and state.get("desk") and "host" in state and "port" in state:
        print(f"Сервер SIP — {state['host']}:{state['port']}. Для проверки наберите 0.")
    elif args.cmd == "desk" and state.get("desk") is False:
        print("SIP отключён. Веб-телефон и MCP продолжают работать.")
    else:
        raise PhoneError("Проверьте порт и версию локального сервера.")
    return 0


def ask(args: argparse.Namespace) -> int:
    data = {
        "agent": args.agent,
        "number": args.number,
        "question": args.question,
        "timeout": args.timeout,
    }
    result = post(args.port, "ask", data, timeout=args.timeout + 10)
    if "status" not in result:
        raise PhoneError("Проверьте порт и версию локального сервера.")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "answered" else 1


def serve(port: int, text_only: bool, address: str | None, sip_port: int, listen_port: int) -> int:
    import uvicorn

    from .desk import Desk
    from .inbox import DatabaseInUse, Inbox
    from .llm import DEFAULT_PROVIDER, create_provider
    from .paths import LOCAL, data_dir
    from .server import create_app
    from .speech import CACHE, Speech

    try:
        provider = create_provider(
            os.environ.get("CMA_LLM_PROVIDER", DEFAULT_PROVIDER), load_key=True
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    docker = os.environ.get("CMA_DOCKER") == "1"
    if docker and address:
        raise SystemExit("Для SIP запустите ./cma serve --desk на Mac без Docker.")
    speech = None
    if not text_only:
        print(
            f"Готовлю локальную речь. При первом запуске загружу около 305 МБ в {CACHE}.",
            flush=True,
        )
        try:
            speech = Speech()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, ImportError) as exc:
            print(
                f"Не удалось запустить речь ({exc}). Доступны текст и кнопки. Попробуйте cma doctor --download.",
                file=sys.stderr,
            )
    desk = None
    if address:
        if not speech:
            raise SystemExit("Для SIP включите локальную речь.")
        try:
            desk = Desk(address, sip_port, listen_port)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise SystemExit(
                f"Не удалось включить SIP ({exc}). Проверьте {LOCAL / 'build.log'}."
            ) from exc
        print(
            f"Прямые вызовы на {desk.address}:{desk.port}. Веб-телефон тоже доступен.", flush=True
        )
    try:
        inbox = Inbox.open_local(docker=docker)
    except DatabaseInUse as exc:
        raise SystemExit(str(exc)) from exc
    except (OSError, sqlite3.Error) as exc:
        raise SystemExit(
            f"Не удалось открыть базу в {data_dir()}. Проверьте права доступа и CMA_DATA_DIR. {exc}"
        ) from exc
    app = create_app(
        speech,
        desk,
        inbox,
        port=port,
        docker=docker,
        provider=provider,
        download_fonts=not text_only,
    )
    print(f"Телефон http://127.0.0.1:{port}/   MCP http://127.0.0.1:{port}/mcp", flush=True)
    config = uvicorn.Config(
        app,
        # Compose publishes this socket on the host loopback interface only.
        host="0.0.0.0" if docker else "127.0.0.1",
        port=port,
        access_log=False,
        log_level="warning",
        proxy_headers=False,
        timeout_graceful_shutdown=2,
        ws="none",
    )

    class PhoneServer(uvicorn.Server):
        async def shutdown(self, sockets=None):
            # Release long polls before Uvicorn starts waiting for connections to drain.
            app.state.line.notify()
            await super().shutdown(sockets)

    server = PhoneServer(config)
    app.state.server = server
    server.run()
    return 0 if server.started else 1


def parser_for_cli() -> argparse.ArgumentParser:
    from .harnesses import BUILTINS
    from .speech import generate

    parser = argparse.ArgumentParser(prog="cma", description="Call My Agent · Локальный телефон")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    port = os.environ.get("CMA_PORT") or PORT
    subs = parser.add_subparsers(dest="cmd")
    doctor = subs.add_parser("doctor", help="Проверить локальную установку без запуска телефона")
    doctor.add_argument(
        "--download",
        action="store_true",
        help="Скачать недостающие или повреждённые файлы базовых моделей и шрифтов",
    )
    doctor.add_argument("--json", action="store_true", help="Результат для скриптов")
    start = subs.add_parser(
        "start", help="Запустить телефон в фоне или показать адрес действующего"
    )
    stop = subs.add_parser("stop", help="Остановить сервер между звонками")
    server = subs.add_parser("serve", help="Запустить веб-телефон (по умолчанию)")
    desk = subs.add_parser(
        "desk", help="Подключить аппарат к работающему серверу или отключить SIP"
    )
    desk.add_argument("address", metavar="IP|off", help="Локальный IPv4 аппарата или off")
    server.add_argument(
        "--text-only",
        action="store_true",
        default=os.environ.get("CMA_TEXT_ONLY") == "1",
        help="Без загрузки моделей и речи",
    )
    server.add_argument(
        "--desk", metavar="IP", help="Разрешить звонки с одним SIP-аппаратом по локальному IPv4"
    )
    for sub in (server, desk):
        sub.add_argument("--sip-port", type=int, default=5060, help="UDP-порт телефона")
        sub.add_argument("--listen-port", type=int, default=5060, help="UDP-порт SIP на Mac")
    caller = subs.add_parser("ask", help="Позвонить и дождаться ответа в JSON")
    BUILTINS.register_cli(subs, port)
    generate.arguments(subs)
    for sub in (server, desk, caller, start, stop):
        sub.add_argument("--port", default=port, type=int)
    caller.add_argument("question", help="Вопрос до 320 символов")
    caller.add_argument("--agent", default="Codex")
    caller.add_argument("--number", default="1")
    caller.add_argument("--timeout", type=int, default=180, help="Секунды на весь звонок")
    return parser


def main(argv: list[str] | None = None) -> int | None:
    parser = parser_for_cli()
    args = parser.parse_args(argv)
    if not args.cmd:
        args = parser.parse_args(["serve"])
    if args.cmd == "doctor":
        from .diagnostics import doctor

        return doctor(download=args.download, as_json=args.json)
    if args.cmd == "audio":
        from .speech import generate

        return generate.run(args)
    if not 1 <= args.port <= 65535:
        parser.error("Укажите HTTP-порт от 1 до 65535.")
    if args.cmd in {"desk", "stop"}:
        return control(args)
    if args.cmd == "start":
        from mcp.server.mcpserver.exceptions import ToolError

        from .harnesses.mcp_tools import ensure_service

        url = f"http://127.0.0.1:{args.port}"
        try:
            # A first explicit start may still need to download the speech models.
            asyncio.run(ensure_service(url, wait_seconds=300))
        except (OSError, ValueError, ToolError) as exc:
            print(exc, file=sys.stderr)
            return 2
        print(f"Телефон {url}/   MCP {url}/mcp")
        return 0
    if hasattr(args, "harness"):
        return args.harness.run(args)
    if args.cmd == "ask":
        if not 1 <= args.timeout <= 1800:
            parser.error("Укажите от 1 до 1800 секунд.")
        return ask(args)
    return serve(args.port, args.text_only, args.desk, args.sip_port, args.listen_port)


def cli() -> int | None:
    try:
        return main()
    except PhoneError as exc:
        print(exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130

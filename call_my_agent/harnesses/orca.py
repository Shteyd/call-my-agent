"""Local Orca chat integration. One private key per server and chat."""

import asyncio
import json
import os
import re
import secrets
import stat
import sys
import time
import uuid
from pathlib import Path

from .base import DirectHarness


def executable():
    if os.environ.get("ORCA_CLI_COMMAND"):
        return os.environ["ORCA_CLI_COMMAND"]
    if os.environ.get("ORCA_DEV_REPO_ROOT"):
        return "orca-dev"
    return "orca-ide" if sys.platform == "linux" else "orca"


def read_key(path):
    with path.open(encoding="utf-8") as source:
        key = source.read(130).strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", key):
        raise ValueError("Проверь файл с ключом линии.")
    return key


def local_key(path, supplied=None):
    """Publish an entire 0600 file atomically, without clobbering another binding."""
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = path.with_name("." + secrets.token_hex(12))
        with os.fdopen(os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            f.write(supplied or secrets.token_urlsafe(32))
        try:
            os.link(temp, path)
        except FileExistsError:
            pass
        finally:
            temp.unlink()
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise ValueError("Ключ Orca должен быть приватным файлом текущего пользователя (600).")
    key = read_key(path)
    if supplied and not secrets.compare_digest(key, supplied):
        raise ValueError("Для этого чата уже сохранён другой ключ.")
    return key


class Orca(DirectHarness):
    name = "Orca"
    command = "orca"
    scheme = "orca_session_id"

    def parsers(self, commands):
        connect = commands.add_parser(
            "connect", help="Позвонить и выбрать кнопку для этого чата Orca"
        )
        connect.add_argument("label", help="Короткое имя задачи до 36 знаков")
        connect.add_argument("--intro", help="Как представить себя и задачу, до 150 знаков")
        connect.add_argument("--move", action="store_true", help="Сменить кнопку во время звонка")
        yield connect
        parser = commands.add_parser(self.command, help="Управлять прямой линией этого чата Orca")
        parser.add_argument("--key-file", type=Path, help="Существующий ключ MCP для этой сессии")
        group = parser.add_mutually_exclusive_group()
        group.add_argument(
            "--attach", action="store_true", help="Включить прямую связь по --key-file"
        )
        group.add_argument("--status", action="store_true", help="Проверить кнопку этого чата")
        group.add_argument("--disconnect", action="store_true", help="Освободить кнопку этого чата")
        group.add_argument("--call", metavar="ВОПРОС", help="Позвонить на своей линии")
        group.add_argument("--reply", metavar="ID", help="Передать ответ в телефон")
        group.add_argument("--progress", metavar="ID", help="Короткая фраза перед долгим действием")
        parser.add_argument("text", nargs="?", help="Текст для --reply или --progress")
        parser.add_argument("--end", action="store_true", help="Завершить разговор после --reply")
        parser.add_argument("--wait", type=int, default=100, help="Ожидание одной реплики, 1–120 с")
        yield parser

    def session_id(self, raw):
        raw = raw.removeprefix(self.scheme + ":")
        if not raw:
            raise ValueError("Запусти команду из нужного чата Orca на этом Mac.")
        return self.scheme + ":" + str(uuid.UUID(raw))

    def current_chat(self):
        return self.session_id(os.environ.get("ORCA_AGENT_SESSION_ID", ""))

    async def verify_chat(self, chat):
        proc = await asyncio.create_subprocess_exec(
            executable(),
            "agent",
            "show",
            chat,
            "--environment",
            "local",
            "--json",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), 8)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        result = json.loads(output).get("result") if not proc.returncode else None
        if (
            not isinstance(result, dict)
            or result.get("kind") != "chat"
            or not result.get("places")
            or self.session_id(result.get("orcaSessionId", "")) != chat
        ):
            raise RuntimeError("Открой нужный локальный чат Orca и подключи телефон из него.")

    async def deliver(self, chat, message):
        """Use Orca's supported local CLI. No shell, no secret key and no automatic retry."""
        cli = executable()
        body = message.get("text") or message.get("reply")
        label = "Линия " + message["number"] if message.get("number") else "Телефон"
        kind = {"voice": "голосовая реплика", "keypad": "кнопки", "text": "текст"}[
            message["method"]
        ]
        hint = ""
        if message.get("direct"):
            hint = " · $call-my-agent — ответь в телефон"
        if message.get("replaces"):
            hint += f" · полная реплика взамен {message['replaces']}, отвечай только на новый ID"
        text = f"☎ {label} · {kind} {message['message_id']}{hint}\n{body}"
        if len(text.encode()) > 64000:
            raise ValueError("Реплика слишком длинная для Orca. Прочитай через receive_message.")
        proc = await asyncio.create_subprocess_exec(
            cli,
            "agent",
            "send",
            self.session_id(chat),
            text,
            "--now",
            "--environment",
            "local",
            "--json",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 10)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        receipt = json.loads(out) if not proc.returncode else None
        if not isinstance(receipt, dict) or not receipt.get("ok"):
            raise RuntimeError(
                "Orca не подтвердила доставку. Проверь входящие через receive_message."
            )

    def chat_file(self, chat, port):
        base = Path(os.environ.get("CMA_ORCA_DIR", "~/.config/call-my-agent/orca")).expanduser()
        return base / f"{port}-{self.session_id(chat).split(':')[1]}.key"

    async def configure(self, opts, chat, path):
        import httpx2

        body = {"session": chat}
        if opts.cmd == "connect":
            action = "move" if opts.move else "connect"
            body["label"] = opts.label
            if opts.intro:
                body["intro"] = opts.intro
        else:
            action = "attach" if opts.attach else "disconnect" if opts.disconnect else "status"
        if action in {"connect", "move", "attach"}:
            await self.verify_chat(chat)
        if action == "attach" and not opts.key_file:
            raise ValueError("Для --attach нужен --key-file с действующим ключом этой линии.")
        if action not in {"connect", "attach"} and not path.exists():
            return {"status": "unlinked"}
        supplied = read_key(opts.key_file) if action == "attach" else None
        url = f"http://127.0.0.1:{opts.port}/api/{self.command}"
        async with httpx2.AsyncClient(trust_env=False, timeout=110) as client:
            for attempt in range(2):
                key = local_key(path, supplied)
                try:
                    res = await client.post(
                        url,
                        json={**body, "action": action, "line_key": key},
                        headers={"X-Call-My-Agent": self.command},
                    )
                except httpx2.HTTPError as exc:
                    raise RuntimeError(
                        "Проверь локальный сервер телефона и orca --status."
                    ) from exc
                if res.status_code == 404:
                    raise RuntimeError("Обнови и перезапусти сервер телефона на Mac.")
                if res.status_code != 200:
                    raise RuntimeError(res.json().get("error", "Подключение не удалось."))
                result = res.json()
                if result["status"] in {"disconnected", "revoked"} and read_key(path) == key:
                    path.unlink()
                if result["status"] != "revoked" or attempt:
                    return result

    async def exchange(self, opts, chat, key):
        from mcp import Client

        url = f"http://127.0.0.1:{opts.port}/mcp"
        async with Client(url, read_timeout_seconds=opts.wait + 10) as client:

            async def use(name, **params):
                res = await client.call_tool(name, {"line_key": key, **params})
                if res.is_error:
                    raise RuntimeError(
                        "Телефон отклонил запрос. Проверь ключ, ID и состояние линии."
                    )
                return res.structured_content

            if opts.progress:
                return await use("speak_progress", message_id=opts.progress, text=opts.text)
            if opts.reply:
                result = await use(
                    "acknowledge_message",
                    message_id=opts.reply,
                    response=opts.text,
                    end_call=opts.end,
                    listen_seconds=opts.wait if opts.key_file and not opts.end else 0,
                )
                if "next" not in result:
                    return result
                msg = result["next"]
            elif opts.call:
                msg = await use("call_user", question=opts.call, timeout_seconds=opts.wait)
            else:
                msg = await use("receive_message", wait_seconds=opts.wait)
            if not opts.key_file:
                return msg
            if msg.get("status") not in {"pending", "answered"}:
                return {"status": msg["status"]}
            start = time.monotonic()
            await self.deliver(chat, msg)
            return {
                "status": "sent_to_orca",
                "message_id": msg["message_id"],
                "orca_ms": round(1000 * (time.monotonic() - start)),
            }

    def run(self, opts):
        try:
            chat = self.current_chat()
            path = self.chat_file(chat, opts.port)
            if opts.cmd == self.command:
                if not 1 <= opts.wait <= 120 or (opts.end and not opts.reply):
                    raise ValueError("Укажи --wait от 1 до 120. Для --end нужен --reply.")
                if bool(opts.progress or opts.reply) != bool(opts.text):
                    raise ValueError("Укажи текст только для --progress или --reply.")
            if opts.cmd == "connect" or opts.attach or opts.status or opts.disconnect:
                result = asyncio.run(self.configure(opts, chat, path))
            else:
                if not opts.key_file and not path.exists():
                    raise ValueError("Сначала подключи этот чат через cma connect.")
                key = read_key(opts.key_file) if opts.key_file else local_key(path)
                result = asyncio.run(self.exchange(opts, chat, key))
            print(json.dumps(result, ensure_ascii=False), flush=True)
            return 0
        except (ValueError, RuntimeError, OSError) as exc:
            print(f"Orca · {exc}", file=sys.stderr)
        except ExceptionGroup:
            print("Нет подтверждения. Проверь локальный сервер и входящие MCP.", file=sys.stderr)
        return 2

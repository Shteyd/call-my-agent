"""Persistent dial keys. A line's identity is independent of its number and any MCP transport."""

import asyncio
import fcntl
import hashlib
import os
import re
import secrets
import sqlite3
import time
from contextlib import ExitStack, contextmanager

from .paths import data_dir

NUMBERS = tuple(str(n) for n in range(1, 10))
PAIRING_SECONDS = 15 * 60


class RouteError(ValueError):
    pass


class DatabaseInUse(RuntimeError):
    pass


@contextmanager
def database(*, docker):
    """Claim the directory before opening SQLite, including its WAL and SHM files."""
    folder = data_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Docker Desktop and macOS have independent kernel locks on the bind mount.
    # flock excludes peers in one kernel. The hard link arbitrates between the two.
    local = folder / (".docker.lock" if docker else ".native.lock")
    owner = folder / ".phone.active"
    with local.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DatabaseInUse("С этой базой уже работает другой телефон.") from exc
        try:
            os.link(local, owner)
        except FileExistsError as exc:
            # After an abrupt exit, only the same runtime can prove that its
            # process is gone (by acquiring the lock above) and recover the WAL.
            if not local.samefile(owner):
                other = "на компьютере" if docker else "в Docker"
                raise DatabaseInUse(
                    f"Базу линий использует телефон {other}. Остановите его перед переключением. "
                    f"После сбоя запустите и штатно остановите телефон {other}."
                ) from exc
        try:
            path = folder / "lines.sqlite3"
            path.touch(mode=0o600, exist_ok=True)
            yield path
        finally:
            owner.unlink(missing_ok=True)


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def new_code():
    return "-".join(
        "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(4))
        for _ in range(3)
    )


def code_hash(code):
    return digest(code.replace("-", "").strip().upper())


def valid_label(label):
    label = label.strip()
    if not 1 <= len(label) <= 36 or not label.isprintable():
        raise RouteError("Дайте линии название от 1 до 36 печатных символов.")
    return label


class Inbox:
    """One writer on the application's event loop. Durability precedes delivery."""

    @classmethod
    def open_local(cls, *, docker):
        with ExitStack() as stack:
            inbox = cls(stack.enter_context(database(docker=docker)))
            inbox._ownership = stack.pop_all()
            return inbox

    def __init__(self, path=":memory:"):
        self._ownership = None
        self.db = sqlite3.connect(path, timeout=3)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys=ON;
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS preferences (
                singleton INTEGER PRIMARY KEY CHECK (singleton=1),
                voice TEXT NOT NULL, speed REAL NOT NULL, pause REAL NOT NULL,
                adaptive INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS lines (
                id TEXT PRIMARY KEY, number TEXT NOT NULL, label TEXT NOT NULL,
                key_hash TEXT UNIQUE NOT NULL, created REAL NOT NULL, archived REAL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS active_number ON lines(number) WHERE archived IS NULL;
            CREATE TABLE IF NOT EXISTS orca_routes (
                line_id TEXT PRIMARY KEY REFERENCES lines(id),
                session TEXT UNIQUE NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invites (
                line_id TEXT PRIMARY KEY REFERENCES lines(id), code_hash TEXT UNIQUE NOT NULL,
                expires REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT UNIQUE NOT NULL, line_id TEXT NOT NULL REFERENCES lines(id),
                kind TEXT NOT NULL, question TEXT, body TEXT, method TEXT NOT NULL,
                device TEXT NOT NULL, created REAL NOT NULL, acknowledged REAL, response TEXT, shown REAL
            );
            CREATE INDEX IF NOT EXISTS unread ON messages(line_id, seq) WHERE acknowledged IS NULL;
        """)
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(messages)")}
        if "end_call" not in columns:
            self.db.execute("ALTER TABLE messages ADD COLUMN end_call INTEGER NOT NULL DEFAULT 0")
        if "seen" not in columns:
            self.db.execute("ALTER TABLE messages ADD COLUMN seen REAL")
        if "adaptive" not in {r[1] for r in self.db.execute("PRAGMA table_info(preferences)")}:
            self.db.execute(
                "ALTER TABLE preferences ADD COLUMN adaptive INTEGER NOT NULL DEFAULT 1"
            )
        self.waiters = set()
        self.direct_enabled = True
        self.changed = asyncio.Event()
        self.on_change = lambda: None

    def preferences(self, default_voice):
        row = self.db.execute(
            "SELECT voice, speed, pause, adaptive FROM preferences WHERE singleton=1"
        ).fetchone()
        if row:
            return {**dict(row), "adaptive": bool(row["adaptive"])}
        return {"voice": default_voice, "speed": 1.0, "pause": 1.0, "adaptive": True}

    def save_preferences(self, voice, speed, pause, adaptive=True):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO preferences(singleton,voice,speed,pause,adaptive) VALUES(1,?,?,?,?)",
                (voice, speed, pause, adaptive),
            )

    def notify(self):
        self.changed.set()
        self.changed = asyncio.Event()
        self.on_change()

    def close(self):
        self.db.close()
        if self._ownership:
            self._ownership.close()

    def directory(self):
        rows = self.db.execute("""
            SELECT l.id, l.number, l.label, COUNT(m.id) AS pending, COUNT(m.seen) AS delivered,
                  EXISTS(SELECT 1 FROM invites i WHERE i.line_id=l.id) AS unpaired,
                  EXISTS(SELECT 1 FROM orca_routes o WHERE o.line_id=l.id) AS direct,
                  EXISTS(SELECT 1 FROM messages p WHERE p.line_id=l.id AND p.response IS NOT NULL) AS has_response FROM lines l
            LEFT JOIN messages m ON m.line_id=l.id AND m.acknowledged IS NULL
            WHERE archived IS NULL GROUP BY l.id ORDER BY l.number
        """)
        return [
            {
                "id": row["id"],
                "number": row["number"],
                "label": row["label"],
                "unpaired": bool(row["unpaired"]),
                "pending": row["pending"],
                "delivered": row["delivered"],
                "waiting": row["id"] in self.waiters,
                "direct": self.direct_enabled and bool(row["direct"]),
                "has_response": bool(row["has_response"]),
            }
            for row in rows
        ]

    def by_number(self, number):
        return self.db.execute(
            "SELECT id, number, label FROM lines WHERE number=? AND archived IS NULL", (number,)
        ).fetchone()

    def owner(self, key):
        if not isinstance(key, str) or len(key) > 128:
            raise RouteError("Неверный ключ линии.")
        row = self.db.execute(
            "SELECT id, number, label FROM lines WHERE key_hash=? AND archived IS NULL",
            (digest(key),),
        ).fetchone()
        if not row:
            raise RouteError("Неверный или отозванный ключ линии.")
        return row

    def destination(self, line_id):
        if not self.direct_enabled:
            return None
        row = self.db.execute(
            "SELECT session FROM orca_routes WHERE line_id=?", (line_id,)
        ).fetchone()
        return row["session"] if row else None

    def key_state(self, key_hash):
        row = self.db.execute("SELECT archived FROM lines WHERE key_hash=?", (key_hash,)).fetchone()
        return None if row is None else ("revoked" if row["archived"] else "active")

    def session_line(self, session, key_hash):
        """A session ID locates a route, but cannot substitute for its private key."""
        row = self.db.execute(
            """SELECT l.id, l.number, l.label, l.key_hash FROM orca_routes o
               JOIN lines l ON l.id=o.line_id WHERE o.session=? AND l.archived IS NULL""",
            (session,),
        ).fetchone()
        if row and not secrets.compare_digest(row["key_hash"], key_hash):
            raise RouteError("У этого чата уже есть линия с другим ключом.")
        return row

    def attach(self, session, key):
        route = self.owner(key)
        if self.session_line(session, digest(key)):
            return route
        if self.destination(route["id"]):
            raise RouteError("Линия уже подключена к другому чату.")
        with self.db:
            self.db.execute("INSERT INTO orca_routes VALUES(?, ?)", (route["id"], session))
        self.notify()
        return route

    def select_button(self, session, key_hash, label, number, previous_id=None):
        """Commit one physical choice, with no swap and no intermediate reservation."""
        if number not in NUMBERS:
            raise RouteError("Выберите цифру от 1 до 9.")
        old = self.session_line(session, key_hash)
        if (old["id"] if old else None) != previous_id:
            raise RouteError("Привязка чата изменилась. Повторите подключение.")
        if old and number == old["number"]:
            return
        if self.by_number(number):
            raise RouteError("Линия уже занята.")
        with self.db:
            if old:
                self.db.execute("UPDATE lines SET number=? WHERE id=?", (number, previous_id))
            else:
                line_id = secrets.token_hex(16)
                self.db.execute(
                    "INSERT INTO lines(id, number, label, key_hash, created) VALUES(?,?,?,?,?)",
                    (line_id, number, valid_label(label), key_hash, time.time()),
                )
                self.db.execute("INSERT INTO orca_routes VALUES(?, ?)", (line_id, session))
        self.notify()

    def register(self, label, number=None, *, reserve=False):
        label = valid_label(label)
        if number is None:
            number = next((n for n in NUMBERS if not self.by_number(n)), None)
        if number not in NUMBERS:
            raise RouteError("Нужна свободная линия от 1 до 9.")
        key = secrets.token_urlsafe(32)
        line_id = secrets.token_hex(16)
        try:
            with self.db:
                self.db.execute(
                    "INSERT INTO lines(id, number, label, key_hash, created) VALUES(?,?,?,?,?)",
                    (line_id, number, label, digest(key), time.time()),
                )
                if reserve:
                    invite = self._invite(line_id)
        except sqlite3.IntegrityError as exc:
            raise RouteError(
                "Кнопка уже занята. Выберите другую или используйте прежний ключ."
            ) from exc
        self.notify()
        if reserve:
            return {"number": number, "label": label, "id": line_id, **invite}
        return {"number": number, "label": label, "line_key": key}

    def _invite(self, line_id):
        code = new_code()
        expires = time.time() + PAIRING_SECONDS
        self.db.execute(
            "INSERT OR REPLACE INTO invites VALUES(?,?,?)", (line_id, code_hash(code), expires)
        )
        return {"code": code, "expires": expires}

    def invite(self, line_id):
        with self.db:
            if not self.db.execute("SELECT 1 FROM invites WHERE line_id=?", (line_id,)).fetchone():
                raise RouteError("Эта линия уже подключена к агенту.")
            return self._invite(line_id)

    def claim(self, code):
        key = secrets.token_urlsafe(32)
        with self.db:
            row = self.db.execute(
                """DELETE FROM invites WHERE code_hash=? AND expires>? RETURNING line_id""",
                (code_hash(code), time.time()),
            ).fetchone()
            if not row:
                raise RouteError("Код недействителен. Получите новый код на вкладке «Линии».")
            route = self.db.execute(
                "UPDATE lines SET key_hash=? WHERE id=? AND archived IS NULL RETURNING number, label",
                (digest(key), row[0]),
            ).fetchone()
            if not route:
                raise RouteError("Линия больше недоступна.")
        self.notify()
        return {**dict(route), "line_key": key}

    def rename(self, line_id, label):
        with self.db:
            self.db.execute(
                "UPDATE lines SET label=? WHERE id=? AND archived IS NULL",
                (valid_label(label), line_id),
            )
        self.notify()

    def move(self, number, target, expected_id=None):
        if number not in NUMBERS or target not in NUMBERS:
            raise RouteError("Выберите кнопку от 1 до 9.")
        with self.db:
            source, other = self.by_number(number), self.by_number(target)
            if not source:
                raise RouteError("Кнопка свободна.")
            if expected_id and expected_id != source["id"]:
                raise RouteError("Кнопка уже переназначена. Повторите выбор.")
            # A move to an occupied slot swaps the two routes in one transaction.
            self.db.execute("UPDATE lines SET number='-' WHERE id=?", (source["id"],))
            if other:
                self.db.execute("UPDATE lines SET number=? WHERE id=?", (number, other["id"]))
            self.db.execute("UPDATE lines SET number=? WHERE id=?", (target, source["id"]))
        self.notify()

    def admin(self, number, operation):
        route = self.by_number(number)
        if not route:
            raise RouteError("Такой линии нет.")
        key = None
        with self.db:
            if operation == "rotate":
                key = secrets.token_urlsafe(32)
                self.db.execute(
                    "UPDATE lines SET key_hash=? WHERE id=?", (digest(key), route["id"])
                )
            elif operation == "release":
                if self.peek(route["id"]) or self.response(route["id"]):
                    raise RouteError("Сначала подтвердите все ожидающие сообщения.")
                self.db.execute(
                    "UPDATE lines SET archived=? WHERE id=?", (time.time(), route["id"])
                )
                self.db.execute("DELETE FROM invites WHERE line_id=?", (route["id"],))
            else:
                raise RouteError("Неизвестная операция.")
            self.db.execute("DELETE FROM orca_routes WHERE line_id=?", (route["id"],))
        self.notify()
        return {"number": number, "label": route["label"], **({"line_key": key} if key else {})}

    def enqueue(self, call, text, method, message_id, *, replaces=None):
        # Resolve once at pickup. A recycled speed-dial key must never get someone else's message.
        route = self.db.execute(
            "SELECT id FROM lines WHERE id=? AND archived IS NULL", (call.line_id,)
        ).fetchone()
        if not route:
            raise RouteError("Линия изменилась. Сообщение не отправлено.")
        kind = "message" if call.source == "inbox" else "answer"
        with self.db:
            if replaces:
                # Replace the fragment and any unplayed answer atomically.
                # A late acknowledgement must neither speak nor queue a callback.
                changed = self.db.execute(
                    """UPDATE messages SET acknowledged=COALESCE(acknowledged, ?),
                       body=NULL, question=NULL, response=NULL, end_call=0
                       WHERE id=? AND line_id=? AND shown IS NULL""",
                    (time.time(), replaces, call.line_id),
                ).rowcount
                if not changed:
                    raise RouteError("Реплика уже завершена.")
            self.db.execute(
                """
                INSERT INTO messages(id, line_id, kind, question, body, method, device, created)
                VALUES(?,?,?,?,?,?,?,?)
            """,
                (
                    message_id,
                    call.line_id,
                    kind,
                    call.question if kind == "answer" else None,
                    text,
                    method,
                    call.device,
                    time.time(),
                ),
            )
        self.notify()

    def peek(self, line_id):
        row = self.db.execute(
            """
            SELECT id AS message_id, kind, question, body AS text, method, device, created
            FROM messages WHERE line_id=? AND acknowledged IS NULL ORDER BY seq LIMIT 1
        """,
            (line_id,),
        ).fetchone()
        return dict(row) if row else None

    def seen(self, message_id):
        with self.db:
            updated = self.db.execute(
                "UPDATE messages SET seen=? WHERE id=? AND seen IS NULL", (time.time(), message_id)
            ).rowcount
        if updated:
            self.on_change()

    def delivered(self, message_id):
        return (
            self.db.execute(
                "SELECT 1 FROM messages WHERE id=? AND seen IS NOT NULL", (message_id,)
            ).fetchone()
            is not None
        )

    async def receive(self, key, wait_seconds=0):
        route = self.owner(key)
        line_id = route["id"]
        if line_id in self.waiters:
            raise RouteError("На линии уже есть ожидающий получатель.")
        stop = time.monotonic() + wait_seconds
        self.waiters.add(line_id)
        self.on_change()
        try:
            while True:
                route = self.owner(key)  # Check revocation and pick up any button moves.
                item = self.peek(line_id)
                if item:
                    self.seen(item["message_id"])
                    return {"status": "pending", "number": route["number"], **item}
                remaining = stop - time.monotonic()
                if remaining <= 0:
                    return {"status": "empty", "number": route["number"]}
                try:
                    await asyncio.wait_for(self.changed.wait(), remaining)
                except TimeoutError:
                    continue
        finally:
            self.waiters.discard(line_id)
            self.on_change()

    def acknowledge(self, key, message_id, response=None, end_call=False):
        route = self.owner(key)
        if not re.fullmatch(r"[a-f0-9]{16}", message_id):
            raise RouteError("Неверный идентификатор сообщения.")
        with self.db:
            row = self.db.execute(
                "SELECT acknowledged FROM messages WHERE line_id=? AND id=?",
                (route["id"], message_id),
            ).fetchone()
            if not row:
                raise RouteError("Сообщение не найдено на этой линии.")
            if row["acknowledged"]:
                return False
            self.db.execute(
                """
                UPDATE messages SET acknowledged=?, body=NULL, question=NULL, response=?, end_call=?
                WHERE line_id=? AND id=?
            """,
                (time.time(), response, end_call, route["id"], message_id),
            )
        self.notify()
        return True

    def response(self, line_id):
        row = self.db.execute(
            """
            SELECT id, response, end_call FROM messages WHERE line_id=? AND response IS NOT NULL
            ORDER BY seq LIMIT 1
        """,
            (line_id,),
        ).fetchone()
        return dict(row) if row else None

    def mark_shown(self, message_id):
        with self.db:
            self.db.execute(
                "UPDATE messages SET shown=?, response=NULL WHERE id=?", (time.time(), message_id)
            )
        self.notify()

"""Local, opt-in PCM endpoint for a single paired line. No network listener."""

import asyncio
import hashlib
import json
import logging
import os
import socket
import stat
import struct
from dataclasses import dataclass

log = logging.getLogger(__name__)


def endpoint(cache, line_id, *, listen=False):
    slug = hashlib.sha256(line_id.encode()).hexdigest()[:20]
    suffix = "asr" if listen else "sock"
    return cache / "line-voice" / f"{slug}.{suffix}"


def active(cache, line_id, *, listen=False):
    if not line_id or not hasattr(os, "getuid"):
        return False
    path = endpoint(cache, line_id, listen=listen)
    try:
        folder, node = path.parent.lstat(), path.lstat()
        return (
            stat.S_ISDIR(folder.st_mode)
            and stat.S_ISSOCK(node.st_mode)
            and folder.st_uid == node.st_uid == os.getuid()
            and not folder.st_mode & 0o077
        )
    except OSError:
        return False


async def pcm(cache, line_id, text):
    """Receive 16 kHz s16le mono. Never restart an already audible sentence."""
    async with asyncio.timeout(0.4):
        reader, writer = await asyncio.open_unix_connection(endpoint(cache, line_id))
    try:
        writer.write(json.dumps(text, ensure_ascii=False).encode() + b"\n")
        await writer.drain()
        while True:
            async with asyncio.timeout(2):
                (size,) = struct.unpack("!I", await reader.readexactly(4))
                if size == 0:
                    return
                if size > 64000 or size % 2:
                    raise ValueError("Invalid relay frame")
                block = await reader.readexactly(size)
            yield block
    except asyncio.IncompleteReadError as exc:
        raise OSError("Remote speech disconnected") from exc
    finally:
        writer.close()


@dataclass(frozen=True)
class Recognizer:
    """One desk line, including speculative partial transcriptions."""

    source: object
    line_id: str

    def recognize(self, samples):
        if len(samples) % 2 or not 8000 <= len(samples) <= 800000:
            return ""
        cache = self.source.cache
        if active(cache, self.line_id, listen=True):
            path = endpoint(cache, self.line_id, listen=True)
            try:
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.settimeout(1.5)
                    sock.connect(str(path))
                    sock.sendall(struct.pack("!I", len(samples)) + samples)
                    with sock.makefile("rb") as stream:
                        (length,) = struct.unpack("!I", stream.read(4))
                        if length > 16384:
                            raise ValueError("Oversized transcript")
                        body = stream.read(length)
                        if len(body) != length:
                            raise OSError("Incomplete transcript")
                        return body.decode("utf8")
            except (OSError, ValueError, struct.error):
                log.warning("Voice relay unavailable, using local recognition")
        return self.source.recognize(samples)


def prewarm(cache, line_id):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(0.3)
        sock.connect(str(endpoint(cache, line_id)))
        sock.sendall(b"null\n")

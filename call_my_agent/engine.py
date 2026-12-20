"""Process entry point for the private socket shared with the phone server."""

import json
import logging
import os
import sys
from multiprocessing.connection import Connection
from pathlib import Path

from .speech import MAX_PCM
from .speech.engine import Engine

log = logging.getLogger(__name__)


def serve(channel, cache):
    if hasattr(os, "nice"):
        os.nice(3)
    engine = Engine(cache)
    while True:
        try:
            action, args, audio = json.loads(channel.recv_bytes(16384))
            pcm = channel.recv_bytes(MAX_PCM) if audio else b""
        except (EOFError, OSError):
            return
        try:
            result = b"+" + engine.run(action, args, pcm)
        except Exception as exc:  # noqa: BLE001 - isolate native backend errors at the process boundary
            log.warning("Speech %s failed (%s)", action, type(exc).__name__)
            result = b"-"
        try:
            channel.send_bytes(result)
        except OSError:
            return
        del pcm, args, result


if __name__ == "__main__":
    with Connection(int(sys.argv[1])) as conn:
        serve(conn, Path(sys.argv[2]))

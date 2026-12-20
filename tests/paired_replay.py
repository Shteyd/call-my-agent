"""Re-send a synthetic 16 kHz benchmark trace to the local handset at recorded times."""

import asyncio
import json
import os
import stat
import struct
import wave
from contextlib import asynccontextmanager
from pathlib import Path


class Replay:
    def __init__(self, wav, timing):
        with wave.open(str(wav)) as source:
            assert source.getparams()[:3] == (1, 2, 16000)
            assert 32_000 <= source.getnframes() <= 16_000 * 16
            self.pcm = source.readframes(source.getnframes())
        self.events = json.loads(Path(timing).read_text())
        if isinstance(self.events, dict):
            self.events = self.events["events"]
        consumed = 0
        last = 0
        for at, n in self.events:
            assert last <= at <= 35 and 0 < n <= 64000 and n % 2 == 0
            last = at
            consumed += n
        assert consumed == len(self.pcm)
        self.sent = 0
        self.started = False

    async def send(self, reader, writer):
        """Emulate only the remote TTS endpoint. Keep MCP, phone and SIP real."""
        try:
            line = await reader.readline()
            if not line or json.loads(line) is None:
                return  # Readiness probe or prewarm.
            assert json.loads(line) == "Воспроизведи синтетическую реплику."
            assert not self.started
            self.started = True
            loop = asyncio.get_running_loop()
            start = loop.time()
            for at, size in self.events:
                await asyncio.sleep(max(0, start + at - loop.time()))
                writer.write(struct.pack("!I", size) + self.pcm[self.sent : self.sent + size])
                self.sent += size
                await writer.drain()
            writer.write(struct.pack("!I", 0))
            await writer.drain()
        finally:
            writer.close()

    @asynccontextmanager
    async def serve(self, cache, route):
        from call_my_agent.speech.relay import endpoint

        path = endpoint(cache, route)
        folder = path.parent.lstat()
        assert stat.S_ISDIR(folder.st_mode) and not folder.st_mode & 0o077
        assert folder.st_uid == os.getuid() and not os.path.lexists(path)
        async with await asyncio.start_unix_server(self.send, path) as server:
            path.chmod(0o600)
            created = path.lstat()
            try:
                yield server
            finally:
                if path.exists() and os.path.samestat(created, path.lstat()):
                    path.unlink()
        assert self.sent == len(self.pcm)

    def check(self, recorded):
        """Measure timing drift of independently matched voiced sections across G.722."""
        import numpy as np
        from scipy.signal import correlate

        tx = np.frombuffer(self.pcm, dtype="<i2").astype("f")
        rx = np.frombuffer(recorded, dtype="<i2").astype("f")
        assert len(rx) >= len(tx)
        anchor = int(np.argmax(correlate(rx, tx, mode="valid", method="fft")))
        offsets = []
        window, margin = 4000, 3200
        for i in range(0, len(tx) - window + 1, window):
            block = tx[i : i + window]
            if np.std(block) < 500:
                continue
            lo = max(0, anchor + i - margin)
            hi = min(len(rx), anchor + i + window + margin)
            region = rx[lo:hi]
            scores = correlate(region, block, mode="valid", method="fft")
            power = np.concatenate(([0], np.cumsum(region.astype("d") ** 2)))
            norms = np.sqrt((power[window:] - power[:-window]) * np.dot(block, block))
            match = scores / np.maximum(1, norms)
            offsets.append(lo + int(np.argmax(match)) - i - anchor)
        assert len(offsets) >= 4
        spread = (max(offsets) - min(offsets)) / 16
        print(f"{len(offsets)} voiced windows, relative timing spread {spread:.1f} ms")
        assert spread <= 40, "More than two SIP packets of extra pause or missing audio"

"""A Mac ringtone for an open web phone whose audio context cannot start."""

import asyncio
import contextlib
import math
import os
import sys
import tempfile
import wave
from array import array
from pathlib import Path

PLAYER = "/usr/bin/afplay"
VOLUME = "1.0"


def available():
    return (
        sys.platform == "darwin"
        and os.path.isfile(PLAYER)
        and os.environ.get("CMA_MAC_RING") != "0"
    )


def tone():
    # Same two bursts as in the web phone, including its attack and release.
    rate = 16000
    burst = array("h")
    for i in range(round(rate * 0.38)):
        t = i / rate
        gain = min(1.0, t / 0.008, (0.38 - t) / 0.025)
        sample = sum(
            volume * math.sin(math.tau * hz * t)
            for hz, volume in ((440, 0.074), (480, 0.074), (880, 0.016), (960, 0.016))
        )
        burst.append(round(32767 * sample * gain))
    return burst.tobytes() + bytes(rate // 5) + burst.tobytes()


async def play(browser_open):
    # Only the generated ring signal goes to this private temporary file.
    with tempfile.TemporaryDirectory(prefix="cma-bell-") as folder:
        path = Path(folder) / "ring.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(tone())
        while browser_open():
            start = asyncio.get_running_loop().time()
            proc = await asyncio.create_subprocess_exec(
                PLAYER,
                "-v",
                VOLUME,
                str(path),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                if await proc.wait():
                    raise OSError("Mac audio player failed")
            finally:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.terminate()
                    await proc.wait()
            await asyncio.sleep(max(0.1, 2.7 - (asyncio.get_running_loop().time() - start)))

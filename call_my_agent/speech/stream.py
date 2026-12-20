"""Continuous mono PCM from the local codec. Keep a 10 ms filter overlap."""

import time
from collections import deque
from contextlib import closing


def resample(blocks):
    """44.1 kHz to 16 kHz on the same sample grid across chunk boundaries."""
    import numpy as np
    from scipy.signal import resample_poly

    source, target = 441, 160
    tail = np.zeros(source, dtype="f")
    for block in blocks:
        samples = np.concatenate([tail, block])
        # Keep an input guard on each side, plus any partial 10 ms frame.
        frames = len(samples) // source - 2
        if frames < 1:
            tail = samples
            continue
        converted = resample_poly(samples, target, source)
        yield converted[target : target * (frames + 1)]
        tail = samples[frames * source :]
    if len(tail) > source:
        yield resample_poly(tail, target, source)[target:]


def compact_pauses(blocks, *, prime=0.0, clock=time.monotonic):
    """Shorten excess quiet in synthetic s16le, never in the caller's microphone.

    Keep the first 140 ms and the last 40 ms, including soft consonant onsets.
    In live mode the renderer must be ahead of playback to skip any samples.
    """
    import numpy as np

    pending = deque()
    quiet = emitted = 0
    started = None
    tail = b""
    for block in blocks:
        data = tail + block
        whole = len(data) // 320 * 320
        tail = data[whole:]
        if not whole:
            continue
        samples = np.frombuffer(data, "<i2", count=whole // 2).reshape(-1, 160).astype("f")
        # Ten-millisecond frames. Check both energy and peaks to protect attacks.
        silent = (np.mean(samples**2, axis=1) < 170**2) & (np.max(np.abs(samples), axis=1) < 900)
        out = bytearray()
        now = clock()
        for i, low in enumerate(silent):
            frame = data[i * 320 : (i + 1) * 320]
            quiet = quiet + 1 if low else 0
            if quiet <= 14:
                while pending:
                    out.extend(pending.popleft())
                out.extend(frame)
                continue
            pending.append(frame)
            if len(pending) > 4:
                oldest = pending.popleft()
                if prime and (
                    started is None or (emitted + len(out)) / 32000 - (now - started) < 0.24
                ):
                    out.extend(oldest)
        if out:
            emitted += len(out)
            if started is None and emitted >= prime * 32000:
                started = now
            yield bytes(out)
    if pending or tail:
        yield b"".join(pending) + tail


def line_pcm(backend, sentences, reference=None):
    """Buffer the first two MLX chunks. Keep the gain constant across boundaries."""

    def samples():
        for sentence in sentences:
            stream = (
                backend.chunks(sentence)
                if reference is None
                else backend.chunks(sentence, reference)
            )
            with closing(stream) as blocks:
                yield from blocks

    with closing(samples()) as source:
        yield from phone_pcm(source, prime=0.5)


def phone_pcm(source, *, prime):
    """Downsample, shorten generated silence, and prime once per reply."""
    import numpy as np

    def frames():
        for y in resample(source):
            if not np.isfinite(y).all():
                raise ValueError("Invalid audio")
            yield np.clip(y * 32767, -32768, 32767).astype("<i2").tobytes()

    start = bytearray()
    for pcm in compact_pauses(frames(), prime=prime):
        if prime:
            start.extend(pcm)
            if len(start) < prime * 32000:
                continue
            pcm = bytes(start)
            start.clear()
            prime = 0
        for i in range(0, len(pcm), 32000):
            yield pcm[i : i + 32000]
    if start:
        yield bytes(start)

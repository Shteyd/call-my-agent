"""Measure one production speech worker at a time on macOS. No calls or API keys."""

import argparse
import ctypes
import io
import json
import os
import statistics
import sys
import threading
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from call_my_agent.desk import phone_audio
from call_my_agent.speech import CACHE, Speech
from call_my_agent.speech.backends import BACKENDS, DISPATCHER_MODELS, REFERENCE_MODELS
from call_my_agent.speech.models import GIGA_FILES
from call_my_agent.speech.voices import CATALOG, references

TEXT = "Сейчас на связи восьмая линия. Хочешь, я тебя соединю?"
ENGLISH = "Line eight is available. Would you like me to put you through?"
CORES = os.cpu_count()
MIB = 1024**2


class Usage:
    """Read only the test worker's counters from the macOS rusage_info_v4 structure."""

    def __init__(self):
        self.proc = ctypes.CDLL("/usr/lib/libproc.dylib")
        self.proc.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        timebase = (ctypes.c_uint32 * 2)()
        ctypes.CDLL("/usr/lib/libSystem.dylib").mach_timebase_info(ctypes.byref(timebase))
        self.seconds = timebase[0] / timebase[1] * 1e-9

    def read(self, pid):
        # UUID (16 bytes), followed by 35 uint64_t fields. See sys/resource.h.
        data = (ctypes.c_uint64 * 64)()
        if self.proc.proc_pid_rusage(pid, 4, ctypes.byref(data)):
            raise ProcessLookupError(pid)
        return (
            time.monotonic(),
            (data[2] + data[3]) * self.seconds,
            data[8] / MIB,
            data[9] / MIB,
            data[30] / MIB,
        )


def peak_cpu(rows, window=0.25):
    left, peak = 0, 0.0
    for i, (time_s, cpu_s, *_) in enumerate(rows):
        while left + 1 < i and time_s - rows[left + 1][0] >= window:
            left += 1
        elapsed = time_s - rows[left][0]
        if elapsed >= window:
            peak = max(peak, (cpu_s - rows[left][1]) / elapsed)
    return round(peak / CORES * 100, 2)


def measure(voice, repeats, reference_engine=None):
    usage = Usage()
    speech = Speech()
    rows = []
    finished = threading.Event()

    def monitor():
        while not finished.wait(0.01):
            pid = speech.worker_pid
            if pid:
                rows.append(usage.read(pid))

    def render():
        start = time.monotonic()
        text = ENGLISH if CATALOG[voice].language == "en" else TEXT
        audio = (
            speech.reference(reference_engine, text, voice)
            if reference_engine
            else speech.synthesize_as(text, voice)
        )
        elapsed = time.monotonic() - start
        with wave.open(io.BytesIO(audio)) as w:
            duration = w.getnframes() / w.getframerate()
        return elapsed, duration, audio

    thread = threading.Thread(target=monitor)
    thread.start()
    try:
        start = time.monotonic()
        speech.prepare_engine(reference_engine or CATALOG[voice].engine)
        verify = time.monotonic() - start
        cold, _, _ = render()
        begin = usage.read(speech.worker_pid)
        samples = [render()[:2] for _ in range(repeats)]
        end = usage.read(speech.worker_pid)
        # Load the recognizer and decode actual speech before measuring call memory.
        speech.warm()
        _, _, audio = render()
        speech.recognize(phone_audio(audio, cue=False))
        active = usage.read(speech.worker_pid)
        finished.set()
        thread.join()
        return {
            "voice": voice,
            "engine": reference_engine or CATALOG[voice].engine,
            "verify_s": round(verify, 3),
            "cold_s": round(cold, 3),
            "warm_s": round(statistics.median(t for t, d in samples), 3),
            "audio_s": round(statistics.median(d for t, d in samples), 2),
            "tts_mib": round(end[3]),
            "peak_tts_mib": round(end[4]),
            "with_asr_mib": round(active[3]),
            "peak_mib": round(active[4]),
            "max_sampled_rss_mib": round(max(row[2] for row in rows)),
            "avg_cpu_pct": round(100 * (end[1] - begin[1]) / (end[0] - begin[0]) / CORES, 2),
            "peak_warm_cpu_pct": peak_cpu([row for row in rows if begin[0] <= row[0] <= end[0]]),
            "peak_cpu_pct": peak_cpu(rows),
        }
    finally:
        finished.set()
        thread.join()
        speech.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("voices", nargs="*")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument(
        "--studio",
        action="store_true",
        help="Compare dispatcher models with the same Russian reference voice",
    )
    parser.add_argument(
        "--model",
        action="append",
        choices=REFERENCE_MODELS.keys(),
        help="Choose a studio model explicitly. Repeat to compare specific models.",
    )
    opts = parser.parse_args()
    if opts.model and not opts.studio:
        parser.error("--model requires --studio")
    if sys.platform != "darwin" or opts.repeats < 1:
        parser.error("Requires macOS and a positive repeat count")
    print(
        json.dumps(
            {"text": TEXT, "english": ENGLISH, "cores": CORES, "repeats": opts.repeats},
            ensure_ascii=False,
        ),
        flush=True,
    )
    weights = [(b.folder, b.files) for b in BACKENDS.values()]
    for path, files in [*weights, ("gigaam", GIGA_FILES)]:
        if all((CACHE / path / name).is_file() for name in files):
            size = sum((CACHE / path / name).stat().st_size for name in files)
            print(
                json.dumps({"model": path or "piper", "disk_mib": round(size / MIB, 2)}), flush=True
            )
    if opts.studio:
        presets = references()
        if not presets:
            parser.error("--studio requires a locally installed reference voice")
        for voice in opts.voices or [next(iter(presets))]:
            if voice not in presets:
                parser.error("Choose an installed Russian reference voice for --studio")
            for key in opts.model or DISPATCHER_MODELS:
                if not Speech.available(key):
                    parser.error(f"Unavailable engine: {key}")
                print(json.dumps(measure(voice, opts.repeats, key)), flush=True)
        return
    for voice in opts.voices or CATALOG:
        if voice not in CATALOG:
            parser.error(f"Unknown voice: {voice}")
        if not CATALOG[voice].has_source:
            if opts.voices:
                parser.error(f"Local voice reference missing: {voice}")
            continue
        engine = CATALOG[voice].engine
        if not Speech.available(engine):
            if opts.voices:
                parser.error(f"Unavailable engine: {engine}")
            continue
        print(json.dumps(measure(voice, opts.repeats)), flush=True)


if __name__ == "__main__":
    main()

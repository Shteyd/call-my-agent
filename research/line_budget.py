"""Profile an installed personal line voice on macOS. Never dial or write audio."""

import asyncio
import json
import plistlib
import statistics
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from call_my_agent.speech import Speech
from call_my_agent.speech.personal import PERSONAL
from research.voice_budget import CORES, Usage, peak_cpu

SENTENCES = (
    "Привет! Я на связи и отлично тебя слышу.",
    "До закрытия музея остался час. Успеем посмотреть ещё один зал.",
    "В субботу в парке откроется выставка. Вход свободный, экскурсия начнётся в полдень.",
    "Да, я слушаю. Что у тебя нового?",
    "Ну что, начинаем? Я уже на связи и отлично тебя слышу.",
    (
        "Проверяю длинную фразу. Нам нужно услышать начало, середину и конец. "
        "Приготовьте всё для урока рисования. Возьмите бумагу, линейку и карандаш."
    ),
)


def gpu_percent():
    """IORegistry reports whole-device utilization, including unrelated apps."""
    data = subprocess.check_output(
        ["ioreg", "-a", "-r", "-c", "AGXAccelerator", "-d", "1"],
        timeout=2,
    )
    for node in plistlib.loads(data):
        value = node.get("PerformanceStatistics", {}).get("Device Utilization %")
        if isinstance(value, (int, float)):
            return value
    return None


def stats(gpu, start, end):
    values = [v for at, v in gpu if start <= at < end]
    if values:
        return {
            "samples": len(values),
            "median": statistics.median(values),
            "mean": round(statistics.mean(values), 1),
            "max": max(values),
        }
    return None


async def measure(speech):
    if not speech.personal:
        raise SystemExit("Нужен установленный личный голос для звонков на Mac.")
    speech.voice_id = PERSONAL
    usage = Usage()
    cpu, gpu = [], []
    finished = threading.Event()

    def sample_worker():
        while not finished.wait(0.02):
            if pid := speech.worker_pid:
                try:
                    cpu.append(usage.read(pid))
                except ProcessLookupError:
                    continue

    def sample_gpu():
        while not finished.wait(0.14):
            try:
                value = gpu_percent()
            except (OSError, subprocess.SubprocessError, ValueError):
                return
            if value is None:
                return
            gpu.append((time.monotonic(), value))

    watchers = [threading.Thread(target=fn, daemon=True) for fn in (sample_worker, sample_gpu)]
    for watcher in watchers:
        watcher.start()
    try:
        before = time.monotonic()
        speech.prepare_voice(PERSONAL)
        cold = time.monotonic()
        speech.warm()
        warm = time.monotonic()
        phrases = []
        for text in SENTENCES:
            data = bytearray()
            start = time.monotonic()
            first = None
            reserve = []
            async for pcm in speech.stream(text):
                now = time.monotonic()
                if first is None:
                    first = now
                else:
                    reserve.append(len(data) / 32000 - (now - first))
                data.extend(pcm)
            end = time.monotonic()
            if not data or not speech.recognize(bytes(data)):
                raise RuntimeError("Пустой результат синтеза или распознавания")
            phrases.append(
                {
                    "first_s": round(first - start, 3),
                    "render_s": round(end - start, 3),
                    "audio_s": round(len(data) / 32000, 3),
                    "min_buffer_s": round(min(reserve), 3) if reserve else None,
                    "cpu_peak_percent": peak_cpu([r for r in cpu if start <= r[0] < end]),
                    "gpu_system_percent": stats(gpu, start, end),
                }
            )
        done = time.monotonic()
        final = usage.read(speech.worker_pid)
        active = [row for row in cpu if warm <= row[0] <= done]
        return {
            "cores": CORES,
            "model_verification_s": round(cold - before, 3),
            "warmup_s": round(warm - cold, 3),
            "peak_mib": round(final[-1]),
            "resident_after_mib": round(final[-2]),
            "cpu_load_peak_percent": peak_cpu([r for r in cpu if r[0] < warm]),
            "cpu_active_peak_percent": peak_cpu(active),
            "cpu_active_mean_percent": round(
                100 * (active[-1][1] - active[0][1]) / (active[-1][0] - active[0][0]) / CORES, 2
            ),
            "gpu_system_before_percent": stats(gpu, before, cold),
            "gpu_system_active_percent": stats(gpu, warm, done),
            "phrases": phrases,
        }
    finally:
        finished.set()
        for watcher in watchers:
            watcher.join(3)


if __name__ == "__main__":
    with closing(Speech()) as speech:
        print(json.dumps(asyncio.run(measure(speech)), indent=2))

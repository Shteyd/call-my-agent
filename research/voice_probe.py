# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = [
#   "numpy==2.4.6",
#   "onnxruntime==1.32.0",
#   "piper-tts==1.9.2",
#   "sherpa-onnx==2.0.4",
#   "soundfile==0.13.1",
# ]
# ///
"""Offline ARM64 speech benchmark. See README.md for inputs and interpretation."""

import argparse
import csv
import io
import json
import math
import re
import resource
import sys
import tarfile
from pathlib import Path
from statistics import median
from time import perf_counter, process_time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from call_my_agent.speech.models import GIGA_FILES, HF, PIPER_FILES, VOICE, fetch_files

FLEURS = f"{HF}/datasets/google/fleurs/resolve/70bb2e84b976b7e960aa89f1c648e09c59f894dd/data/ru_ru"
ZIP = (
    f"{HF}/csukuangfj/sherpa-onnx-streaming-zipformer-small-ru-vosk-int8-2025-08-16"
    "/resolve/31fa603e4f31279c6e1f7600fed13dc4312663ab"
)
COMMON = {
    "dev.tsv": (FLEURS, "25d9dc88a7533fc0f303354a8e6d3c8186c557229c9a0024487090a11226171e"),
    "audio/dev.tar.gz": (
        FLEURS,
        "4dc533cd0f312f749bd6d0fe968f3183288d938e07ed97dc141d9f10570457f9",
    ),
    **PIPER_FILES,
}
MODELS = {
    "zipformer": {
        "encoder.int8.onnx": (
            ZIP,
            "e0db705e94ec35d803b1df4f40cda23d064e1142977c80ab288430b109777a9d",
        ),
        "decoder.onnx": (ZIP, "89b3088a9e20e1ef7f2e85ce1a3478afe6a9c4ac57369cabcc4beb8e95328ea0"),
        "joiner.int8.onnx": (
            ZIP,
            "b55784b071ab7512eab4c7c44e4f5478284ef33c83562cc6a249b972515a31e5",
        ),
        "tokens.txt": (ZIP, "93bbbc0bae6b78c0bbb743d4aa9fded3bb5ff3aac5f0200e3a769a5a05e0fdf6"),
    },
    "gigaam": GIGA_FILES,
}
PROMPTS = (
    "Тесты завершились. Где сохранить отчёт?",
    "Есть два варианта. Можно исправить ошибку сейчас или отложить до следующей версии.",
    (
        "Мне нужен твой совет. После обновления три проверки завершились с ошибкой, "
        "а остальные прошли. Предлагаю оставить главную ветку без изменений. "
        "Проверить ещё раз на отдельной ветке?"
    ),
    "Напомнить через десять минут?",
    "Готово. Перезвоню, когда будет результат.",
)


def prepare(cache, engine, download):
    fetch_files(cache, COMMON, download)
    fetch_files(cache / engine, MODELS[engine], download)


def recordings(cache):
    import numpy as np
    import soundfile as sf

    # Pick one recording per sentence ID before looking at recognition results.
    rows = {}
    with (cache / "dev.tsv").open(encoding="utf-8") as f:
        for row in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            rows.setdefault(row[0], (row[1], row[3]))
            if len(rows) == 50:
                break
    selected = dict(rows.values())
    with tarfile.open(cache / "audio/dev.tar.gz", "r|gz") as archive:
        for entry in archive:
            name = Path(entry.name).name
            if not entry.isfile() or name not in selected:
                continue
            data = io.BytesIO(archive.extractfile(entry).read())
            samples, rate = sf.read(data, dtype="float32")
            if rate != 16000 or samples.ndim != 1:
                raise ValueError(f"Expected mono at 16 kHz: {name}")
            pcm = np.rint(samples * 32768).clip(-32768, 32767) / 32768
            yield pcm.astype(np.float32), selected.pop(name)
    if selected or len(rows) != 50:
        raise ValueError("Incomplete FLEURS sample")


def words(text):
    return re.findall(r"[a-zа-я0-9]+", text.lower().replace("ё", "е"))


def edits(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            row.append(min(row[-1] + 1, prev[j] + 1, prev[j - 1] + (x != y)))
        prev = row
    return prev[-1]


def recognizer(engine, folder):
    import sherpa_onnx

    tokens = str(folder / "tokens.txt")
    if engine == "gigaam":
        return sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
            model=str(folder / "model.int8.onnx"),
            tokens=tokens,
            num_threads=3,
            feature_dim=64,
            sample_rate=16000,
        )
    return sherpa_onnx.OnlineRecognizer.from_transducer(
        encoder=str(folder / "encoder.int8.onnx"),
        decoder=str(folder / "decoder.onnx"),
        joiner=str(folder / "joiner.int8.onnx"),
        tokens=tokens,
        num_threads=2,
        sample_rate=16000,
    )


def recognize(engine, model, samples):
    import numpy as np

    stream = model.create_stream()
    if engine == "gigaam":
        start = perf_counter()
        stream.accept_waveform(16000, samples)
        model.decode_stream(stream)
        text = stream.result.text
        elapsed = perf_counter() - start
        return text, elapsed, elapsed

    # Replay 100 ms chunks without sleeping. Account for work that would overlap
    # with capture, then include the actual cost of flushing the streaming decoder.
    elapsed = pending = 0.0
    for offset in range(0, len(samples), 1600):
        chunk = samples[offset : offset + 1600]
        start = perf_counter()
        stream.accept_waveform(16000, chunk)
        while model.is_ready(stream):
            model.decode_stream(stream)
        cost = perf_counter() - start
        pending = max(0.0, pending - len(chunk) / 16000) + cost
        elapsed += cost
    start = perf_counter()
    stream.accept_waveform(16000, np.zeros(12800, dtype=np.float32))
    stream.input_finished()
    while model.is_ready(stream):
        model.decode_stream(stream)
    text = model.get_result(stream)
    flush = perf_counter() - start
    return text, elapsed + flush, pending + flush


def benchmark_phone(cache):
    """Measure the exact phone decoder, including its PCM validation and silence trim."""
    from call_my_agent.speech.engine import Engine

    model = Engine(cache)
    _ = model.recognizer
    model.select("piper")
    errors = total = 0
    times = []
    cpu = 0.0
    for samples, reference in recordings(cache):
        pcm = (samples * 32768).astype("<i2").tobytes()
        start = perf_counter()
        cpu_start = process_time()
        text = model.recognize(pcm)
        cpu += process_time() - cpu_start
        times.append(1000 * (perf_counter() - start))
        expected = words(reference)
        errors += edits(expected, words(text))
        total += len(expected)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "engine": "phone",
        "recordings": len(times),
        "edits": errors,
        "words": total,
        "wer_pct": round(errors * 100 / total, 2),
        "median_ms": round(median(times)),
        "p95_ms": round(sorted(times)[math.ceil(0.95 * len(times)) - 1]),
        "cpu_seconds": round(cpu, 2),
        "peak_rss_mib": round(rss / (1048576 if sys.platform == "darwin" else 1024), 1),
    }


def benchmark(engine, cache):
    from piper_tts import PiperVoice

    model = recognizer(engine, cache / engine)
    voice = PiperVoice.load(cache / VOICE)
    errors = total = 0
    seconds = 0.0
    asr_rtf, tts_rtf, tail, first = [], [], [], []
    for i, (samples, reference) in enumerate(recordings(cache)):
        start = perf_counter()
        chunks = iter(voice.synthesize(PROMPTS[i % len(PROMPTS)]))
        chunk = next(chunks)
        first.append(perf_counter() - start)
        size = len(chunk.audio_int16_bytes) + sum(len(c.audio_int16_bytes) for c in chunks)
        tts_rtf.append((perf_counter() - start) / (size / (2 * chunk.sample_rate)))
        text, elapsed, pending = recognize(engine, model, samples)
        duration = len(samples) / 16000
        seconds += duration
        asr_rtf.append(elapsed / duration)
        tail.append(pending)
        expected = words(reference)
        errors += edits(expected, words(text))
        total += len(expected)

    def p95(values):
        return round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 4)

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "engine": engine,
        "recordings": len(tail),
        "audio_s": round(seconds, 2),
        "edits": errors,
        "words": total,
        "wer_pct": round(errors * 100 / total, 2),
        "asr_rtf_p95": p95(asr_rtf),
        "tts_rtf_p95": p95(tts_rtf),
        "estimated_asr_tail_s_p95": p95(tail),
        "first_tts_chunk_s_p95": p95(first),
        "peak_rss_mib": round(rss / (1048576 if sys.platform == "darwin" else 1024), 1),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=[*MODELS, "phone"])
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/call-my-agent/phase-0")
    parser.add_argument(
        "--download", action="store_true", help="Fetch missing public data, verify and exit"
    )
    args = parser.parse_args()
    prepare(args.cache, "gigaam" if args.engine == "phone" else args.engine, args.download)
    if not args.download:
        result = (
            benchmark_phone(args.cache)
            if args.engine == "phone"
            else benchmark(args.engine, args.cache)
        )
        print(json.dumps(result, indent=2))

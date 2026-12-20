"""Optional local round trip through ASR, a user-selected clip, TTS and ASR again."""

import argparse
import asyncio
import base64
import io
import tempfile
import time
import wave
from pathlib import Path

import httpx2
import numpy as np
from scipy.signal import resample_poly

from call_my_agent.inbox import Inbox
from call_my_agent.server import create_app
from call_my_agent.speech import Speech
from call_my_agent.speech.voices import DISPATCHER


def read(wav):
    with wave.open(wav, "rb") as source:
        assert source.getsampwidth() == 2 and source.getnchannels() == 1
        return source.readframes(source.getnframes()), source.getframerate()


def mono16(data, rate):
    return (
        resample_poly(np.frombuffer(data, dtype="<i2").astype("float32"), 16000, rate)
        .clip(-32768, 32767)
        .astype("<i2")
        .tobytes()
    )


async def smoke(model, reference):
    if not reference.is_file():
        raise SystemExit("Pass --reference with a local 3–10 second, 24 kHz mono PCM16 WAV.")
    data, rate = read(str(reference))
    assert rate == 24000 and 3 <= len(data) / (2 * rate) <= 10
    headers = {"X-Call-My-Agent": "voices"}
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "test.sqlite3"
        speech = Speech()
        if not (speech.available(model) and speech.cached(model)):
            raise SystemExit("Select an installed model. This check never downloads a voice model.")
        app = create_app(speech=speech, inbox=Inbox(db))
        line = app.state.line
        line.inbox.register("Демо", "8")
        route = line.inbox.by_number("8")
        try:
            async with httpx2.AsyncClient(
                base_url="http://127.0.0.1", transport=httpx2.ASGITransport(app=app)
            ) as http:
                result = await http.post(
                    "/api/studio/recognize",
                    content=mono16(data, rate),
                    headers={
                        "X-Call-My-Agent": "studio",
                        "Content-Type": "application/octet-stream",
                    },
                )
                assert result.is_success, result.status_code
                words = result.json()["text"]
                assert words
                print("Local ASR accepted the reference.", flush=True)
                save = await http.post(
                    "/api/voices/save",
                    headers=headers,
                    json={
                        "name": "Демо голос",
                        "engine": model,
                        "pcm": base64.b64encode(data).decode(),
                        "transcript": words,
                    },
                )
                assert save.is_success, save.status_code
                key = save.json()["new_voice"]
                assignment = await http.post(
                    "/api/voices/assign",
                    headers=headers,
                    json={"line_id": route["id"], "voice": key},
                )
                assert assignment.is_success, assignment.status_code
        finally:
            await line.shutdown()
        app = create_app(speech=Speech(), inbox=Inbox(db))
        line = app.state.line
        try:
            assert line.voice_for(route["id"]) == key and line.speech.voice_id == "piper"
            start = time.perf_counter()
            # No desk, relay or external account is connected to this isolated line.
            audio = await line._render(
                "Привет! Проверяю новую линию. Как меня слышно?", voice=line.voice_for(route["id"])
            )
            assert audio.startswith(b"RIFF")
            out, hz = read(io.BytesIO(audio))
            print(
                f"{model} rendered {len(out) / (2 * hz):.1f} s in {time.perf_counter() - start:.1f} s",
                flush=True,
            )
            heard = await asyncio.to_thread(line.speech.recognize, mono16(out, hz))
            print("Recognized:", heard, flush=True)
            assert "лини" in heard.lower() and "слыш" in heard.lower(), heard
            if line.speech.streams_for(key):
                chunks = []
                start = time.perf_counter()
                async for block in line.speech.stream(
                    "Доброе утро! Я слышу тебя отлично.", voice=key
                ):
                    if not chunks:
                        print(
                            f"Warm stream first PCM in {time.perf_counter() - start:.2f} s",
                            flush=True,
                        )
                    chunks.append(block)
                assert len(chunks) > 1
                heard = await asyncio.to_thread(line.speech.recognize, b"".join(chunks))
                print("Stream:", heard, flush=True)
                assert "утро" in heard.lower() and "отлично" in heard.lower()
        finally:
            await line.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", default="qwen", nargs="?")
    parser.add_argument("--reference", type=Path, default=DISPATCHER["mia"].reference[0])
    args = parser.parse_args()
    asyncio.run(smoke(args.model, args.reference))

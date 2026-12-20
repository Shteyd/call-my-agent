"""Explicit local text to WAV. Never ring, call a provider or change the active profile."""

import re
import subprocess
import sys
from pathlib import Path

from .service import Speech
from .voices import CATALOG


def validate(text, voice):
    if not isinstance(voice, str) or voice not in CATALOG:
        raise ValueError("Неизвестный голос.")
    if not CATALOG[voice].has_source:
        raise ValueError("Нет локального образца этого голоса. Выберите другой голос.")
    if not isinstance(text, str) or not text.strip() or len(text) > 180 or not text.isprintable():
        raise ValueError("Укажите короткую фразу до 180 знаков.")
    if CATALOG[voice].language == "en":
        if not re.search("[a-zA-Z]", text) or re.search(r"[^\W\d_a-zA-Z]", text):
            raise ValueError(
                "Этот голос говорит по-английски. Для русской речи выберите русский голос."
            )
    elif not any(c.isalnum() for c in text):
        raise ValueError("Введите текст для озвучки.")


def arguments(commands):
    parser = commands.add_parser("audio", help="Озвучить короткую фразу в WAV без звонка")
    parser.add_argument("text", help="Фраза до 180 знаков")
    voices = [key for key, voice in CATALOG.items() if voice.has_source]
    parser.add_argument(
        "--voice", choices=voices, help="Мия при наличии образца и MLX, иначе Дмитрий"
    )
    parser.add_argument("-o", "--output", type=Path, required=True, help="Новый WAV-файл")


def run(args):
    try:
        voice = args.voice or (
            "mia" if CATALOG["mia"].has_source and Speech.available("qwen") else "piper"
        )
        validate(args.text, voice)
        if args.output.suffix.lower() != ".wav" or args.output.exists():
            raise ValueError("Укажите путь к новому файлу с расширением .wav.")
        speech = Speech(calls=False)
        try:
            if not speech.available(CATALOG[voice].engine):
                raise ValueError(
                    "На Mac с Apple Silicon выполните uv sync --locked --inexact --extra mlx."
                )
            data = speech.synthesize_as(args.text.strip(), voice)
        finally:
            speech.close()
        with args.output.open("xb") as f:
            f.write(data)
        print(args.output)
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Озвучка · {exc}", file=sys.stderr)
        return 2

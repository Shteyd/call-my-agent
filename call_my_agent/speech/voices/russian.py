"""Keep IDs for optional local presets. The distribution contains no reference clips."""

from pathlib import Path

from .base import Voice

PROMPT = "Привет! Рада тебя слышать. Ну, рассказывай, как прошёл день?"


def synthetic(key, name, description):
    return Voice(
        name,
        "qwen",
        reference=(Path(__file__).with_name(key + ".wav"), PROMPT),
        sample=key + ".mp3",
        description=description,
    )


LINES = {
    "M2": Voice("Марк", "supertonic"),
    "M4": Voice("Лев", "supertonic"),
    "F1": Voice("Ира", "supertonic", sample="ira.mp3", description="Ровная, чёткая речь"),
    "F5": Voice("Вера", "supertonic", sample="vera.mp3", description="Спокойная манера речи"),
    "piper": Voice("Дмитрий", "piper"),
}
DISPATCHER = {
    "mia": synthetic("mia", "Мия", "Мягкая, с улыбкой"),
    "anya": synthetic("anya", "Аня", "Тёплый голос, чуть ниже и сдержаннее"),
    "sofi": synthetic("sofi", "Софи", "Светлый голос, быстрый темп"),
    "katya": synthetic("katya", "Катя", "Выразительная, с отчётливыми паузами"),
    "F5": LINES["F5"],
    "F1": LINES["F1"],
}

"""Kokoro v1.0, quantized ONNX. Reuse the eSpeak-NG data shipped with Piper."""

import json
from functools import cached_property

from ..models import KOKORO_DIR, KOKORO_FILES
from ..voices import CATALOG
from .base import Synthesizer
from .onnx import cpu_session


def phonemes(phonemizer, text):
    # The Kokoro vocabulary has its own one-character diphthongs and affricates.
    sentences = phonemizer.phonemize("en-us", text)
    phones = " ".join("".join(sentence) for sentence in sentences)
    for sound, symbol in (
        ("tʃ", "ʧ"),
        ("dʒ", "ʤ"),
        ("oʊ", "O"),
        ("eɪ", "A"),
        ("aɪ", "I"),
        ("aʊ", "W"),
        ("ɔɪ", "Y"),
        ("ɫ", "l"),
    ):
        phones = phones.replace(sound, symbol)
    return phones


class Kokoro(Synthesizer):
    title = "Kokoro-82M"
    size = "89 МиБ"
    folder = KOKORO_DIR
    files = KOKORO_FILES

    def __init__(self, cache):
        self.folder = cache / self.folder
        self.model = cpu_session(self.folder / "onnx" / "model_quantized.onnx")
        self.vocab = json.loads((self.folder / "tokenizer.json").read_text())["model"]["vocab"]
        self.styles = {}

    @cached_property
    def phonemizer(self):
        from piper_tts.phonemize_espeak import EspeakPhonemizer

        return EspeakPhonemizer()

    def synthesize(self, voice, text, speed):
        import numpy as np

        speaker = CATALOG[voice].speaker
        if speaker not in self.styles:
            path = self.folder / "voices" / (speaker + ".bin")
            self.styles[speaker] = np.fromfile(path, dtype="<f4").reshape(-1, 1, 256)
        styles = self.styles[speaker]
        phones = phonemes(self.phonemizer, text)
        ids = [self.vocab[c] for c in phones if c in self.vocab]
        if not 0 < len(ids) <= 510:
            raise ValueError("Нужна короткая фраза на английском.")
        inputs = {
            "input_ids": np.array([[0, *ids, 0]], dtype=np.int64),
            "style": styles[len(ids)],
            "speed": np.array([speed], dtype=np.float32),
        }
        return self.model.run(None, inputs)[0], 24_000

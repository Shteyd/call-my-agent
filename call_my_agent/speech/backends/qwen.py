"""On-demand MLX inference for Qwen3 voices."""

import json

from ..models import QWEN_DIR, QWEN_FILES, studio_weights
from .base import ReferenceSynthesizer


def embedding_table(path):
    """Map the pinned BF16 embedding table read-only and preserve its exact bits."""
    import numpy as np

    with path.open("rb") as source:
        size = int.from_bytes(source.read(8), "little")
        if not 0 < size < 16 * 1024**2:
            raise ValueError("Некорректный заголовок весов Qwen.")
        spec = json.loads(source.read(size))["talker.model.text_embedding.weight"]
    rows, width = spec["shape"]
    start, end = spec["data_offsets"]
    if spec["dtype"] != "BF16" or end - start != 2 * rows * width:
        raise ValueError("Неожиданный формат таблицы Qwen.")
    return np.memmap(path, dtype="<u2", mode="r", shape=(rows, width), offset=8 + size + start)


class Qwen(ReferenceSynthesizer):
    title = "Qwen3-TTS · 0,6B"
    size = "1,59 ГиБ"
    folder = QWEN_DIR
    files = QWEN_FILES

    def __init__(self, cache):
        import mlx.core as mx
        import numpy as np
        from mlx_audio.tts.utils import load_model

        mx.set_cache_limit(96 * 1024**2)
        folder = cache / self.folder
        self.model = load_model(str(folder), lazy=True)
        # The only operation on this large table is a lookup of token IDs.
        # Gather just the rows needed for the utterance before transferring to MLX.
        table = embedding_table(folder / "model.safetensors")

        def embed(ids):
            return mx.array(table[np.asarray(ids)]).view(mx.bfloat16)

        self.model.talker.model.text_embedding = embed
        mx.eval(self.model.parameters())

    def clone(self, audio, prompt, text, speed=1.0):
        if isinstance(audio, str):
            return self._render(audio, prompt, text, speed)
        import mlx.core as mx

        # mlx-audio caches the transcript and reference codes. Do not retain a
        # personal recording in that cache, even if generation fails.
        self.model._icl_cache.clear()
        try:
            return self._render(mx.array(audio), prompt, text, speed)
        finally:
            self.model._icl_cache.clear()

    def _render(self, audio, prompt, text, speed):
        import mlx.core as mx
        import numpy as np

        mx.random.seed(66)
        chunks = []
        for part in self.model.generate(
            text=text,
            lang_code="russian",
            max_tokens=min(450, max(90, len(text) * 2 + 45)),
            temperature=0.66,
            stream=True,
            streaming_interval=0.56,
            ref_text=prompt,
            ref_audio=audio,
        ):
            mx.eval(part.audio)
            chunks.append(np.array(part.audio).reshape(-1))
            rate = part.sample_rate
        if not chunks:
            raise RuntimeError("Пустой ответ синтезатора.")
        return np.concatenate(chunks), round(rate * speed)


class QwenLarge(Qwen):
    title = "Qwen3-TTS · 1,7B"
    size = "2,18 ГиБ"
    folder, files = studio_weights("qwen-large")

"""English Caramel-2 by Cloudy. No output files, remote code or subprocess mastering."""

from ..models import CARAMEL_DIR, CARAMEL_FILES
from .base import Synthesizer


class Caramel(Synthesizer):
    title = "Caramel-2"
    size = "2,23 ГиБ"
    folder = CARAMEL_DIR
    files = CARAMEL_FILES
    mlx_extra = "pyloudnorm"

    def __init__(self, cache):
        from ..vendor.caramel2.caramel import CaramelEngine

        self.model = CaramelEngine(cache / self.folder)

    def synthesize(self, voice, text, speed):
        import mlx.core as mx
        import numpy as np

        from ..vendor.caramel2.caramel import SAMPLE_RATE

        chunks = []
        n = 0
        try:
            for chunk in self.model.stream(text, voice):
                n += chunk.size
                if n > SAMPLE_RATE * 30:
                    raise RuntimeError("Для Caramel-2 нужна более короткая фраза.")
                chunks.append(chunk)
            return np.concatenate(chunks), round(SAMPLE_RATE * speed)
        finally:
            mx.clear_cache()

"""Local Fish Audio S2 Pro trials. Never write or retain a personal prompt."""

import wave
from typing import ClassVar

from ..models import studio_weights
from .base import ReferenceSynthesizer, Style


class FishS2Pro(ReferenceSynthesizer):
    title = "Fish Audio S2 Pro · 8 бит"
    size = "6,27 ГиБ"
    folder, files = studio_weights("fish-s2-pro")
    studio_only = True
    styles: ClassVar[dict[str, Style]] = {
        "cheerful": Style("С улыбкой", "[cheerful] "),
        "brisk": Style("Бодрее · темп +16%", "[speaking quickly and cheerfully] ", 1.16),
    }

    def __init__(self, cache):
        import mlx.core as mx
        from mlx_audio.tts.utils import load_model

        mx.set_cache_limit(96 * 1024**2)
        self.model = load_model(str(cache / self.folder))

    def prepare_reference(self, audio, prompt):
        import mlx.core as mx
        import numpy as np
        from scipy.signal import resample_poly

        if isinstance(audio, str):
            # Only local presets reach this branch. User clips arrive as arrays.
            with wave.open(audio, "rb") as source:
                if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (
                    1,
                    2,
                    self.sample_rate,
                ):
                    raise ValueError("Ожидается голос в формате PCM 24 кГц, моно.")
                pcm = source.readframes(source.getnframes())
            audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        ref = mx.array(resample_poly(audio, self.model.sample_rate, self.sample_rate))
        return self.model.prepare_reference_prompt(ref, prompt)

    def chunks(self, text, reference, speed=1.0):
        import mlx.core as mx
        import numpy as np

        mx.random.seed(66)
        try:
            for part in self.model.generate(
                text="<|speaker:0|>" + text,
                reference_prompt=reference,
                speed=speed,
                stream=True,
                streaming_interval=0.28,
                max_tokens=min(520, max(160, len(text) * 3 + 50)),
                verbose=False,
            ):
                if part.samples:
                    yield np.asarray(part.audio.astype(mx.float32)).ravel().copy()
        finally:
            self.model.codec.reset_streaming_state()

    def clone(self, audio, prompt, text, speed=1.0):
        import numpy as np

        chunks = list(self.chunks(text, self.prepare_reference(audio, prompt), speed))
        if not chunks:
            raise RuntimeError("Синтезатор не вернул звук.")
        return np.concatenate(chunks), self.model.sample_rate

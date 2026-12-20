"""OmniVoice uses diffusion decoding and a local Higgs Audio tokenizer."""

from ..models import studio_weights
from .base import ReferenceSynthesizer


class OmniVoice(ReferenceSynthesizer):
    title = "OmniVoice · BF16"
    size = "1,90 ГиБ"
    folder, files = studio_weights("omnivoice")

    def __init__(self, cache):
        import mlx.core as mx
        from mlx_audio.tts.utils import load_model

        mx.set_cache_limit(96 * 1024**2)
        self.model = load_model(str(cache / self.folder))

    def clone(self, audio, prompt, text, speed=1.0):
        import mlx.core as mx
        import numpy as np

        mx.random.seed(66)
        result = next(
            self.model.generate(
                text=text,
                ref_audio=audio,
                ref_text=prompt,
                language="ru",
                num_steps=32,
            )
        )
        return np.asarray(result.audio).ravel(), round(result.sample_rate * speed)

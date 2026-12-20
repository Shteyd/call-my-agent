"""Short Russian clips with VoxCPM2 using its reference-only mode."""

from ..models import studio_weights
from .base import ReferenceSynthesizer


class VoxCPM(ReferenceSynthesizer):
    title = "VoxCPM2 · 2B"
    size = "2,14 ГиБ"
    folder, files = studio_weights("voxcpm2")
    needs_transcript = False

    def __init__(self, cache):
        import mlx.core as mx
        from mlx_audio.tts.utils import load_model

        mx.set_cache_limit(96 * 1024**2)
        self.model = load_model(str(cache / self.folder))

    def clone(self, audio, prompt, text, speed=1.0):
        import mlx.core as mx
        import numpy as np

        if not isinstance(audio, str):
            # The MLX array input uses the output rate (48 kHz), not the VAE rate.
            from scipy.signal import resample_poly

            audio = resample_poly(audio, self.model.sample_rate, self.sample_rate)
        mx.random.seed(66)
        result = next(
            self.model.generate(
                text=text,
                ref_audio=audio,
                inference_timesteps=10,
                max_tokens=min(340, max(125, len(text) * 2 + 30)),
            )
        )
        return np.asarray(result.audio).ravel(), round(result.sample_rate * speed)

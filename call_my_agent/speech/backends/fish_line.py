"""Isolate the owner's trained voice from the unmodified Fish studio model."""

from ..personal import PERSONAL, LineVoice
from .base import Synthesizer
from .fish import FishS2Pro


class FishLine(Synthesizer):
    title = "Fish Audio S2 Pro · LoRA"
    size = FishS2Pro.size
    folder, files = FishS2Pro.folder, FishS2Pro.files
    mlx_extra = FishS2Pro.mlx_extra
    prewarm = True

    def __init__(self, cache, profile_id=PERSONAL):
        from .fish_lora import install

        self.profile_id = profile_id
        profile = LineVoice.read(cache, profile_id)
        self.model = FishS2Pro(cache).model
        self.reference = install(self.model, profile.weights)

    def chunks(self, text):
        import mlx.core as mx
        import numpy as np

        mx.random.seed(66)
        try:
            for part in self.model.generate(
                text="<|speaker:0|>" + text,
                reference_prompt=self.reference,
                stream=True,
                streaming_interval=0.28,
                max_tokens=min(800, max(265, len(text) * 3 + 50)),
                verbose=False,
            ):
                if part.samples:
                    yield np.asarray(part.audio.astype(mx.float32)).ravel().copy()
        finally:
            self.model.codec.reset_streaming_state()

    def synthesize(self, voice, text, speed):
        import numpy as np

        from ..engine import change_tempo

        audio = np.concatenate(list(self.chunks(text)))
        rate = self.model.sample_rate
        if speed != 1.0:
            audio = change_tempo(audio, rate, speed)
        return audio, rate

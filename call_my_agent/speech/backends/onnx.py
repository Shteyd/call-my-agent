"""Single-threaded inference for Piper, Supertonic and the shared ASR sessions."""

import json

from ..models import PIPER_FILES, SUPERTONIC_FILES, VOICE
from .base import Synthesizer


def cpu_session(filename):
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    opts.add_session_config_entry("session.inter_op.allow_spinning", "0")
    return ort.InferenceSession(
        str(filename), sess_options=opts, providers=["CPUExecutionProvider"]
    )


def trim(samples, rate):
    """Leave guard bands for soft consonants. Never trim the microphone here."""
    import numpy as np

    sound = np.flatnonzero((samples > 48) | (samples < -48))
    if not sound.size:
        return samples
    return samples[max(0, sound[0] - rate // 25) : sound[-1] + rate // 13]


class Piper(Synthesizer):
    title = "Piper"
    size = "60 МиБ"
    folder = ""
    files = PIPER_FILES

    def __init__(self, cache):
        from piper_tts import PiperVoice
        from piper_tts.config import PiperConfig

        cfg = json.loads((cache / (VOICE + ".json")).read_text())
        self.model = PiperVoice(
            session=cpu_session(cache / VOICE), config=PiperConfig.from_dict(cfg)
        )

    def synthesize(self, voice, text, speed):
        import numpy as np
        from piper_tts import SynthesisConfig

        cfg = SynthesisConfig(volume=0.87, sentence_silence=0, length_scale=1.06 / speed)
        chunks = []
        for part in self.model.synthesize(text, cfg):
            rate = part.sample_rate
            if chunks:
                chunks.append(np.zeros(rate // 10, dtype="<i2"))
            chunks.append(trim(np.frombuffer(part.audio_int16_bytes, dtype="<i2"), rate))
        return np.concatenate(chunks), rate


class Supertonic(Synthesizer):
    title = "Supertonic 3"
    size = "383 МиБ"
    folder = "supertonic-3"
    files = SUPERTONIC_FILES

    def __init__(self, cache):
        from supertonic import TTS

        self.model = TTS(
            model_dir=cache / self.folder,
            auto_download=False,
            intra_op_num_threads=1,
            inter_op_num_threads=1,
        )
        self.styles = {}

    def synthesize(self, voice, text, speed):
        if voice not in self.styles:
            self.styles[voice] = self.model.get_voice_style(voice_name=voice)
        data, _ = self.model.synthesize(
            text,
            voice_style=self.styles[voice],
            lang="ru",
            speed=0.98 * speed,
            total_steps=7,
            silence_duration=0.22,
            max_chunk_length=125,
        )
        return data, self.model.sample_rate

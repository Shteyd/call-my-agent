"""Backend constructors stay lightweight until the worker selects one."""

from ..personal import PERSONAL
from .base import ReferenceSynthesizer, Synthesizer
from .caramel import Caramel
from .fish import FishS2Pro
from .fish_line import FishLine
from .kokoro import Kokoro
from .omni import OmniVoice
from .onnx import Piper, Supertonic
from .qwen import Qwen, QwenLarge
from .vox import VoxCPM

BACKENDS: dict[str, type[Synthesizer]] = {
    "piper": Piper,
    "supertonic": Supertonic,
    "qwen": Qwen,
    "qwen-large": QwenLarge,
    "voxcpm2": VoxCPM,
    "omnivoice": OmniVoice,
    "fish-s2-pro": FishS2Pro,
    PERSONAL: FishLine,
    "caramel": Caramel,
    "kokoro": Kokoro,
}

REFERENCE_MODELS = {
    key: cls for key, cls in BACKENDS.items() if issubclass(cls, ReferenceSynthesizer)
}
DISPATCHER_MODELS = {key: cls for key, cls in REFERENCE_MODELS.items() if not cls.studio_only}

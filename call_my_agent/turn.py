"""One spoken reply from the desk. Bound raw audio even for a long dictation."""

import asyncio
import re
from dataclasses import dataclass, field

from .speech import RATE

SECOND = RATE * 2
PROBE_AFTER = 0.30
# Reuse most of the SIP lead-in to check fresh audio before speaking. The
# handset streams 60 ms frames, the first of which can already be in flight.
QUIET_BEFORE_PLAY = int(SECOND * 0.16)

# Only shorten silences for likely complete short utterances. The caller's
# configured pause stays the upper bound and the fallback for dictation.
CONNECTORS = (
    "а без бы в во вот вроде давай давайте для до если ещё же за и или как когда короче к "
    "на над надо не ни но ну о об от по под потому пока потом просто с со есть тут так "
    "то только чтобы через что хочу хотя я это э эм мм"
)
OPEN_ENDS = frozenset(CONNECTORS.split())
HESITATIONS = frozenset({"o", "oh", "о", "э", "эээ", "мм", "м", "эм", "ну", "а"})
SHORT = frozenset(
    {
        "да",
        "нет",
        "понял",
        "поняла",
        "хорошо",
        "окей",
        "спасибо",
        "готово",
        "пока",
        "до связи",
        "до свидания",
        "привет",
        "слышу",
        "всё верно",
        "да спасибо",
    }
)


def suggested_pause(text, seconds, *, desk=False):
    words = re.findall(r"[\w-]+", text.lower())
    if not words:
        return None
    if " ".join(words) in SHORT:
        return 0.48 if seconds <= 8 else None
    if words[-1] in OPEN_ENDS or text.endswith(("...", "…", ",", "-")):
        return None
    if text.endswith((".", "?", "!")):
        # ASR often adds a period at a hesitation. Keep more of the caller's
        # pause on the hands-free phone, except for the short replies above.
        if desk:
            return 0.85 if seconds <= 8 else 1.0
        return 0.54 if seconds <= 8 else 0.74
    return None


@dataclass
class VoiceWindow:
    """Keep the caller's last words until the desk actually starts answering."""

    text: str
    question: str
    quiet: asyncio.Event = field(default_factory=asyncio.Event)
    remaining: int = 0

    async def before_speaking(self):
        self.remaining = max(self.remaining, QUIET_BEFORE_PLAY)
        self.quiet.clear()
        while self.remaining:
            await self.quiet.wait()

    def observe(self, turn, size):
        # Even the first voiced frame blocks playback, before VAD confirms
        # speech. A click never becomes a new message without an ASR result.
        if turn.started or turn.loud:
            self.remaining = QUIET_BEFORE_PLAY
            self.quiet.clear()
        elif self.remaining:
            self.remaining = max(0, self.remaining - size)
            if not self.remaining:
                self.quiet.set()

    def continuation(self, text):
        words = re.findall(r"\w+", text.lower())
        if not words:
            return False
        if all(word in HESITATIONS for word in words):
            # A hesitation buys a little thinking time, without waking the
            # agent up again or throwing away the answer already prepared.
            self.remaining = int(SECOND * 0.8)
            self.quiet.clear()
            return False
        return True


def merge(previous, new, overlap):
    """Trim words recognized on both sides of a forced split."""
    if previous and overlap:

        def normalized(word):
            return re.sub(r"\W", "", word.lower().replace("ё", "е"))

        left = list(map(normalized, previous.rsplit(None, 12)[-12:]))
        words = new.split()
        right = list(map(normalized, words[:12]))
        for n in range(min(len(left), len(right)), 0, -1):
            if all(right[:n]) and left[-n:] == right[:n]:
                new = " ".join(words[n:])
                break
    return (previous + " " + new).strip()


@dataclass
class Turn:
    pause: float
    adaptive: bool = True
    audio: bytearray = field(default_factory=bytearray)
    text: str = ""
    digits: str = ""
    started: bool = False
    loud: int = 0
    quiet: int = 0
    floor: float = 0.002
    overlap: bool = False
    preview: str | None = None
    next_probe: int = 0
    target: float | None = None

    def shorten_pause(self, text, seconds):
        delay = suggested_pause(text, seconds, desk=True)
        if delay:
            self.target = min(self.pause, max(delay, self.pause / 2))

    async def push(self, pcm, speech):
        import numpy as np

        if self.digits:
            return False
        self.audio.extend(pcm)
        samples = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
        rms = float(np.sqrt(np.mean(samples**2)))
        threshold = max(0.008, min(0.032, self.floor * 3.4))
        if not self.started:
            if rms > threshold:
                self.loud += len(pcm)
            else:
                self.loud = 0
                self.floor += (rms - self.floor) * 0.12
            self.started = self.loud >= SECOND * 0.14
            del self.audio[: -SECOND // 2]
            return False
        if rms >= threshold * 0.58:
            self.quiet = 0
            self.preview = self.target = None
        else:
            self.quiet += len(pcm)
        if self.quiet >= SECOND * (self.target or self.pause):
            return True
        gap = self.quiet >= SECOND * 0.19
        if len(self.audio) >= SECOND * (13 if gap else 21):
            await self.decode(speech, keep_tail=not gap)
            if gap and self.adaptive:
                self.shorten_pause(self.text[-200:], 13)
        elif (
            speech is not None
            and self.quiet >= PROBE_AFTER * SECOND
            and self.preview is None
            and (len(self.audio) >= self.next_probe or self.quiet >= SECOND * 0.56)
            and len(self.audio) >= SECOND * 0.4
            and len(self.audio) > self.quiet
        ):
            # Start ASR during silence. If another syllable arrives keep the
            # original PCM, discard the draft, and limit speculative CPU use.
            self.next_probe = len(self.audio) + int(SECOND * 2.5)
            self.preview = await asyncio.to_thread(speech.recognize, bytes(self.audio))
            if self.adaptive:
                self.shorten_pause(self.preview, 13 if self.text else len(self.audio) / SECOND)
        return False

    async def decode(self, speech, keep_tail=False):
        if self.audio:
            piece = self.preview
            if piece is None:
                piece = await asyncio.to_thread(speech.recognize, bytes(self.audio))
            self.preview = self.target = None
            self.next_probe = 0
            self.text = merge(self.text, piece, self.overlap)
            self.overlap = keep_tail
            if keep_tail:
                del self.audio[: -int(SECOND * 1.2)]
            else:
                self.audio.clear()
        return self.text

    def key(self, key):
        if key == "#":
            return True
        if key == "*":
            self.digits = self.digits[:-1]
        elif key.isdigit() and len(self.digits) < 32:
            self.digits += key
        return False

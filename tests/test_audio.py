"""Offline checks for SIP playout and the direction of the reported metrics."""

import io
import unittest
import wave

from call_my_agent.desk import GOODBYE_MS, media_report, phone_audio
from call_my_agent.speech import RATE, phrases


class PlaybackTests(unittest.TestCase):
    def test_goodbye_adds_guard_without_adding_it_to_every_turn(self):
        signal = b"\x38\x10" * RATE
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setparams((1, 2, RATE, 0, "NONE", ""))
            wav.writeframes(signal)
        normal = phone_audio(buf.getvalue(), cue=False)
        last = phone_audio(buf.getvalue(), goodbye=True)
        self.assertEqual(signal, normal)
        self.assertGreaterEqual(GOODBYE_MS, 200)
        self.assertEqual(last, normal + bytes(2 * RATE * GOODBYE_MS // 1000))

    def test_spoken_count_stays_together(self):
        count = "Тридцать один, тридцать два, тридцать три, тридцать четыре, тридцать пять."
        sample = "Номера мест в первом ряду. " + count + " Зал откроется через час."
        parts = phrases(sample)
        self.assertIn(count, " | ".join(parts))
        self.assertEqual(" ".join(parts), sample)

    def test_no_peer_report_does_not_imply_zero_loss(self):
        raw = ["G722", "300", "0", "0", "0", "0", "287", "4", "731", "2198", "2", "0", "1", "24"]
        stats = media_report(raw)
        self.assertIsNone(stats["out_lost"])
        self.assertIsNone(stats["out_jitter_us"])
        self.assertEqual(stats["in_lost"], 4)
        self.assertEqual(stats["playout_underruns"], 1)
        raw[2] = "2"
        self.assertEqual(media_report(raw)["out_lost"], 0)

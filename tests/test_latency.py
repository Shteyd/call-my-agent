"""Call state and ASR edge cases, including the slow-response paths. No model needed."""

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from call_my_agent.inbox import Inbox
from call_my_agent.line import Conflict, Line
from call_my_agent.speech import phrases
from call_my_agent.turn import SECOND, Turn, VoiceWindow, suggested_pause


class CallTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.line = Line(None)
        self.addAsyncCleanup(self.line.shutdown)
        self.key = self.line.inbox.register("Код", "5")["line_key"]
        self.call = self.line.dial("5")
        await self.call.task
        self.line.reply(self.call.id, "Как дела?", "voice")
        self.mid = self.call.message_id

    def request(self):
        self.line.request_callback(self.call.id, self.mid)
        self.assertTrue(self.call.done.is_set())
        self.assertEqual(self.call.state, "queued")

    async def test_callback_moves_with_line_and_retry_does_not_ring_again(self):
        with self.assertRaises(Conflict):
            self.line.request_callback(self.call.id, "stale")
        self.request()
        self.line.inbox.move("5", "2")
        self.line.inbox.register("Новая", "5")
        ack = self.line.acknowledge(self.key, self.mid, "Закончил.", True)
        self.assertTrue(ack["callback"])
        ringing = self.line.call
        await ringing.task
        self.assertEqual(ringing.number, "2")
        self.assertEqual(ringing.line_id, self.call.line_id)
        self.assertEqual(ringing.state, "ringing")
        self.line.finish(ringing)
        ack = self.line.acknowledge(self.key, self.mid, "Снова")
        self.assertTrue(ack["already_acknowledged"])
        self.assertIs(self.line.call, ringing)
        recall = self.line.dial("2")
        await recall.task
        self.assertEqual(recall.question, "Закончил.")
        self.line.shown(recall.id, self.mid)
        self.assertIsNone(self.line.inbox.response(recall.line_id))

    async def test_callback_expires_and_keeps_reply(self):
        self.request()
        until = self.line.callbacks[self.mid]
        with patch("call_my_agent.line.time.time", return_value=until + 1):
            ack = self.line.acknowledge(self.key, self.mid, "Хорошо.")
        self.assertNotIn("callback", ack)
        self.assertEqual(self.line.inbox.response(self.call.line_id)["response"], "Хорошо.")

    async def test_callback_does_not_interrupt_another_call(self):
        self.request()
        busy = self.line.dial("0")
        await busy.task
        ack = self.line.acknowledge(self.key, self.mid, "Хорошо.")
        self.assertNotIn("callback", ack)
        self.assertIs(self.line.call, busy)
        self.assertTrue(self.line.inbox.response(self.call.line_id))

    async def test_ordinary_hangup_never_rings(self):
        self.line.finish(self.call)
        self.line.acknowledge(self.key, self.mid, "Ответ")
        self.assertIs(self.line.call, self.call)

    async def test_progress_is_temporary_and_only_for_the_current_owner(self):
        other = self.line.inbox.register("Другой", "3")["line_key"]
        send = self.line.speak_progress
        self.assertEqual(send(other, self.mid, "Стоп")["status"], "inactive")
        self.assertEqual(send(self.key, "old", "Стоп")["status"], "inactive")
        self.assertEqual(send(self.key, self.mid, "Проверю.")["status"], "accepted")
        self.assertEqual(send(self.key, self.mid, "Снова.")["status"], "already_sent")
        self.assertEqual(self.call.state, "waiting")
        self.assertEqual(self.call.turn, 0)
        self.assertEqual(self.call.progress, "Проверю.")
        self.assertEqual((await self.line.inbox.receive(self.key))["message_id"], self.mid)
        self.assertIsNone(self.line.inbox.response(self.call.line_id))
        self.request()
        self.assertIsNone(self.call.progress)
        self.assertEqual(send(self.key, self.mid, "Стоп")["status"], "inactive")
        self.assertTrue(self.line.acknowledge(self.key, self.mid, "Готово.", True)["callback"])

    async def test_final_answer_cancels_unsent_progress(self):
        self.line.speech = Mock(synthesize=lambda text: text.encode())
        self.line.speak_progress(self.key, self.mid, "Проверю.")
        pending = self.call.progress_task
        self.line.acknowledge(self.key, self.mid, "Готово.")
        await self.call.speaking
        self.assertTrue(pending.cancelled())
        self.assertFalse(self.call.progress_audio)
        self.assertEqual(self.call.audio.decode(), "Готово.")

    async def test_hangup_ends_mcp_wait_and_frees_listener(self):
        task = asyncio.create_task(
            self.line.answer_and_wait(self.key, self.mid, "Алло?", False, 45)
        )
        async with asyncio.timeout(1):
            while not self.line.inbox.waiters:
                await asyncio.sleep(0)
            self.line.finish(self.call)
            result = await task
        self.assertEqual(result["next"]["status"], "hung_up")
        self.assertFalse(self.line.inbox.waiters)

    async def test_cancelled_mcp_wait_preserves_next_message(self):
        task = asyncio.create_task(
            self.line.answer_and_wait(self.key, self.mid, "Алло?", False, 45)
        )
        async with asyncio.timeout(1):
            while not self.line.inbox.waiters:
                await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(self.line.inbox.waiters)
        await self.call.speaking
        self.line.reply(self.call.id, "Осталось пять", "voice")
        self.assertEqual((await self.line.inbox.receive(self.key))["text"], "Осталось пять")

    async def test_parts_are_lazy_cached_and_released(self):
        prompt = "Начальный результат получен. Продолжить проверку второй части проекта в отдельном окне?"
        self.line.speech = Mock(synthesize=Mock(side_effect=lambda s: s.encode()))
        self.line.acknowledge(self.key, self.mid, prompt)
        await self.call.speaking
        self.assertEqual(self.call.audio.decode(), "Начальный результат получен.")
        self.assertEqual(self.line.speech.synthesize.call_count, 1)
        for _ in range(2):
            self.assertEqual((await self.line.part(self.call, 1)).decode(), phrases(prompt)[1])
        self.assertEqual(self.line.speech.synthesize.call_count, 2)
        self.line.finish(self.call)
        self.assertFalse(self.call.parts)


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    def test_hesitation_does_not_replace_the_message_or_hide_a_correction(self):
        window = VoiceWindow("Что дальше?", "Алло")
        for text in ("О.", "O.", "Ну.", "Эм...", "Ну а"):
            self.assertFalse(window.continuation(text))
            self.assertGreaterEqual(window.remaining, SECOND // 2)
        for text in ("Стой!", "нет", "Ну, точнее, завтра.", "Да.", "пять"):
            self.assertTrue(window.continuation(text))

    async def test_fresh_voice_holds_audio_until_quiet_even_before_vad_confirms(self):
        window = VoiceWindow("Начало", "Вопрос")
        turn = Turn(1)
        wait = asyncio.create_task(window.before_speaking())
        await asyncio.sleep(0)
        turn.loud = SECOND // 20
        window.observe(turn, turn.loud)
        turn.loud = 0
        window.observe(turn, SECOND // 10)
        await asyncio.sleep(0)
        self.assertFalse(wait.done())
        turn.started = True
        window.observe(turn, SECOND)
        await asyncio.sleep(0)
        self.assertFalse(wait.done())
        window.observe(Turn(1), SECOND // 5)
        await asyncio.wait_for(wait, 1)

    async def test_desk_pause_inside_sentence_keeps_one_message(self):
        turn = Turn(1)
        speech = Mock()
        speech.recognize.side_effect = ["Мне кажется.", "Мне кажется, пора."]
        for data in [1] * 6 + [0] * 7 + [1] * 4:
            ended = await turn.push((b"\x10\x06" if data else bytes(2)) * 1600, speech)
            self.assertFalse(ended)
        for _ in range(9):
            ended = await turn.push(bytes(3200), speech)
        self.assertTrue(ended)
        self.assertEqual(await turn.decode(speech), "Мне кажется, пора.")

    async def test_continuation_discards_draft(self):
        turn = Turn(1)
        speech = Mock()
        speech.recognize.side_effect = ["Да.", "Да, но не сейчас."]
        for data in [1] * 6 + [0] * 4 + [1] * 4 + [0] * 10:
            ended = await turn.push((b"\x10\x06" if data else bytes(2)) * 1600, speech)
        self.assertTrue(ended)
        self.assertEqual(await turn.decode(speech), "Да, но не сейчас.")
        self.assertEqual(speech.recognize.call_count, 2)

    async def test_reuses_draft_for_fixed_and_short_answer(self):
        for adaptive, count in ((False, 10), (True, 5)):
            turn = Turn(1, adaptive)
            speech = Mock()
            speech.recognize.return_value = "Нет."
            for _ in range(6):
                await turn.push(b"\x80\x07" * 1600, speech)
            for i in range(count):
                self.assertEqual(await turn.push(bytes(3200), speech), i == count - 1)
            self.assertEqual(await turn.decode(speech), "Нет.")
            self.assertEqual(speech.recognize.call_count, 1)

    def test_hesitation_keeps_full_pause(self):
        for text in ("", "А я хочу", "Давай...", "Ну короче", "В пять или.", "Но не…"):
            self.assertIsNone(suggested_pause(text, 3))
        self.assertIsNone(suggested_pause("Да", 9))
        self.assertEqual(suggested_pause("Подготовь черновик.", 12), 0.74)

    def test_migration_preserves_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.sqlite3"
            db = sqlite3.connect(path)
            db.executescript(
                "CREATE TABLE preferences(singleton INTEGER PRIMARY KEY,voice TEXT,speed REAL,pause REAL);INSERT INTO preferences VALUES(1,'F5',0.9,1.7);"
            )
            db.close()
            box = Inbox(path)
            self.assertEqual(
                box.preferences("piper"),
                {"voice": "F5", "speed": 0.9, "pause": 1.7, "adaptive": True},
            )
            box.save_preferences("F5", 0.9, 1.7, False)
            self.assertFalse(box.preferences("piper")["adaptive"])
            box.close()

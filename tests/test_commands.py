"""Dispatcher controls, web results and the same call over two local transports."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx2

from call_my_agent.dispatcher import Dispatcher, Profile
from call_my_agent.inbox import Inbox, RouteError
from call_my_agent.line import Conflict, Line
from call_my_agent.llm import Completion
from call_my_agent.llm.deepseek import DeepSeek, web_sources
from call_my_agent.server import create_app
from call_my_agent.turn import SECOND, Turn


class Commands(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.box = Inbox()
        self.addCleanup(self.box.close)
        self.service = Dispatcher(self.box)
        self.service.save(
            Profile(
                name="Мия",
                enabled=True,
                glossary=[{"term": "PyPI", "say": "Пай Пи Ай", "meaning": "Пакеты"}],
            )
        )
        self.chat = self.service.begin()
        self.key = self.box.register("Codex · Диалоги", "8")["line_key"]
        self.route = self.box.by_number("8")["id"]
        self.new = self.box.register("Новые задачи", "6", reserve=True)
        self.ask = self.service.provider.answer = AsyncMock(
            return_value=Completion("Вопрос принят.")
        )

    async def say(self, text):
        result = await self.chat.plan(text)
        self.chat.accept(text, result)
        return result

    async def test_inventory_and_status_are_local_even_without_a_key(self):
        for phrase in [
            "Какие вообще у меня сейчас есть линии?",
            "Мия, а можешь сказать, кто на линиях?",
            "Ну-ка, расскажи, какие агенты у нас есть",
            "Кому можно позвонить?",
            "К кому можно подключиться?",
            "С кем ты можешь меня соединить?",
            "Какие ещё есть подключения?",
            "Что там с восьмой?",
            "0",
            "Список линий",
            "Какие чаты подключены?",
        ]:
            answer = await self.say(phrase)
            self.assertIn("Диалоги", answer.text, phrase)
            self.assertIsNone(answer.route_id)
        self.assertIn("Новые задачи", (await self.say("Покажи все линии")).text)
        self.assertIn("подключения", (await self.say("Кто на шестой линии?")).text)
        free = await self.say("Скажи, какие кнопки свободны")
        self.assertNotIn("8", free.text)
        self.assertIn("7", free.text)
        self.assertIn("свободна", (await self.say("Кто на 7 линии?")).text)
        self.box.move("8", "7")
        self.assertIn("Диалоги", (await self.say("Кто на седьмой линии?")).text)
        self.assertFalse(self.chat.history)
        self.ask.assert_not_awaited()

    async def test_spoken_numbers_names_and_glossary(self):
        self.box.register("Сборка PyPI", "4")
        for phrase in [
            "Мия, можешь, пожалуйста, переключить меня на восьмую линию?",
            "Свяжи с Кодексом",
            "Переключи на восьмую",
            "Линия номер восемь",
            "Можно меня соединить с восьмой линией, пожалуйста?",
            "Хочу, чтобы ты переключила меня на восьмую.",
            "Я хочу, чтобы ты перевела меня на линию номер восемь",
            "Давай наберём линию номер 8",
            "Хочу поговорить с Кодексом",
            "Набери восьмёрку",
            "Соедини меня с агентом, который на восьмой линии",
            "Соедини меня с 8-й линией",
            "Соедини меня с восьмым агентом",
            "Я хочу позвонить восьмому агенту",
            "Давай ты меня соединишь с восьмой линией",
            "Позвони на линию восемь.",
            "Кнопка 8",
            "А, переведи меня на линию восемь, пожалуйста. О.",
        ]:
            with self.subTest(phrase=phrase):
                self.assertEqual((await self.say(phrase)).route_id, self.route)
        result = await self.say("Соедини с Пай Пи Ай")
        self.assertEqual(result.route_id, self.box.by_number("4")["id"])
        self.assertIsNone((await self.say("Переведи на шестую линию")).route_id)
        mailbox = await self.say("Хочу оставить сообщение на линии 6")
        self.assertTrue(mailbox.mailbox)
        self.assertEqual(mailbox.route_id, self.new["id"])
        self.ask.assert_not_awaited()

    async def test_standalone_goodbye_and_no_false_hangups(self):
        for phrase in [
            "Всё, спасибо, бросай трубку, пожалуйста",
            "Спасибо, до свидания.",
            "Мия, можешь положить трубку?",
            "Можешь, пожалуйста, положить трубку?",
            "Положи, пожалуйста, трубку",
            "Ну, на этом всё, можешь повесить трубку",
            "Всё, давай, пока",
            "Слушай, кидай трубку",
            "Можешь бросать трубку",
            "Да, спасибо, ты можешь положить трубку.",
            "Ну, давай, всё, можешь отключаться",
            "Так, всё, давай на этом закончим, клади трубку",
            "Да, давай, положи трубку сам.",
            "Давай закончим разговор",
            "Всё, отбой!",
            "Повесь трубку",
            "Завершай звонок",
            "Спасибо, пока",
            "#",
        ]:
            with self.subTest(phrase=phrase):
                self.assertTrue((await self.say(phrase)).end)
        self.ask.assert_not_awaited()
        for phrase in [
            "Пока не знаю",
            "Не клади трубку",
            "Да, спасибо, ты можешь пока не класть трубку.",
            "Ты можешь не отключаться",
            "Скажи, зачем класть трубку?",
            "Не надо заканчивать разговор",
            "Заверши звонок. Нет, не надо.",
            "Повтори положи трубку",
            "Зачем класть трубку?",
            "Как по-английски «до свидания»?",
            "Не переключай меня на восьмую",
            "Набери восьмую, нет, я передумал",
            "Переведи слово телефон на английский",
            "Пока я говорю, не отвечай",
            "Создай линию 5. Стоп, не надо",
        ]:
            with self.subTest(phrase=phrase):
                result = await self.say(phrase)
                self.assertFalse(result.end or result.route_id or result.pending or result.change)

    async def test_hangup_capability_and_conditional_action_are_local(self):
        for phrase in [
            "Ты умеешь сам положить трубку?",
            "Мия, можешь ли ты сама завершить вызов?",
            "Скажи, а ты вообще можешь сама положить трубку?",
            "А у тебя есть возможность самостоятельно завершить разговор?",
            "Ты можешь положить трубку сам или нет?",
            "Можешь ли ты завершить наш звонок со своей стороны?",
            "Скажи, пожалуйста, можно ли завершить вызов?",
            "Можешь ли ты положить трубку?",
            "Ты сам можешь сбросить звонок?",
            "А ты уже научился сам трубку класть?",
            "Ты сам можешь просто положить трубку?",
        ]:
            with self.subTest(phrase=phrase):
                answer = await self.service.begin().plan(phrase)
                self.assertFalse(answer.end)
                self.assertIn("могу", answer.text.lower())
                self.assertIn("положи трубку", answer.text.lower())
        for phrase in [
            "Ты умеешь завершать вызов? Если да, то сделай это.",
            "Мия, а ты умеешь сама завершить звонок? Если да, то сделай это.",
            "Подскажи, умеешь ли ты класть трубку, и если умеешь, положи её, пожалуйста.",
            "ты можешь сбросить звонок если можешь то сбрось звонок",
            "Если ты можешь, то положи, пожалуйста, трубку сам.",
            "Если можешь, заверши вызов.",
            "Тогда клади трубку, если можешь.",
            "Ты можешь сама сбросить вызов? Если да, сбрасывай.",
            "Ты умеешь класть трубку? Тогда положи.",
            "Можешь ли ты это сделать, если можешь, то положи трубку.",
            "Если ты можешь это сделать, то заверши наш разговор.",
            "Если ты сам можешь положить трубку, то положи её.",
            "Если умеешь закончить разговор, сделай это.",
            "У тебя есть возможность завершить звонок? Если есть, то заверши.",
            "Давай сам положи трубку.",
        ]:
            with self.subTest(phrase=phrase):
                answer = await self.service.begin().plan(phrase)
                self.assertTrue(answer.end)
                self.assertEqual(answer.text, "До связи!")
        self.ask.assert_not_awaited()

    async def test_hangup_followup_only_after_a_spoken_offer_in_this_call(self):
        question = "Можешь ли ты сам положить трубку?"
        followup = "Ну, если можешь, то сделай это."
        await self.chat.plan(question)  # Caller resumed before the answer played.
        self.assertFalse((await self.chat.plan(followup)).end)
        for phrase in [followup, "Тогда положи.", "Если да, то клади.", "Давай, сделай это."]:
            with self.subTest(phrase=phrase):
                await self.say(question)
                self.assertTrue((await self.chat.plan(phrase)).end)
                self.assertFalse((await self.service.begin().plan(phrase)).end)
        for other in ["Да", "Спасибо", "Не надо", "Который час?", "А какие есть линии?"]:
            with self.subTest(other=other):
                await self.say(question)
                self.assertFalse((await self.say(other)).end)
                self.assertFalse((await self.chat.plan(followup)).end)

    async def test_no_hangup_for_conditions_examples_or_other_actions(self):
        for phrase in [
            "Если можешь, не клади трубку.",
            "Ты можешь положить трубку? Если да, то пока не надо.",
            "Ты можешь положить трубку, если я попрошу?",
            "Если я скажу положи трубку, ты это сделаешь?",
            "Он спросил, умеешь ли ты завершать вызов, и если да, то сделай это.",
            "Повтори, если можешь, положи трубку.",
            "Если можешь, то положи книгу на стол.",
            "Ты можешь положить трубку? Если да, то скажи как.",
            "Если сможешь, то позвони мне завтра.",
            "Положи трубку, если я не отвечу.",
            "Сможешь завершить звонок? Если да, то сделай это. Стой, не надо.",
            "Если да, то положи трубку.",
            "Если можешь, то всё.",
            "Если ты можешь положить трубку, то скажи, как это работает.",
            "Если ты умеешь завершить разговор, не делай этого.",
        ]:
            with self.subTest(phrase=phrase):
                self.assertFalse((await self.service.begin().plan(phrase)).end)

    async def test_general_model_reply_cannot_hang_up_or_arm_a_followup(self):
        self.ask.return_value = Completion("Положи трубку. До связи!", True)
        self.assertFalse((await self.say("Расскажи шутку про телефон.")).end)
        self.assertIn("положи трубку", self.ask.await_args.args[0][0]["content"])
        self.assertFalse((await self.say("Тогда сделай это.")).end)

    async def test_create_is_a_dialogue_with_explicit_acceptance_and_recoverable_invite(self):
        await self.say("Создай новую линию")
        await self.say("Восемь")
        self.assertEqual(self.chat.pending.action, "slot")
        await self.say("пять")
        self.assertEqual(self.chat.pending.action, "name")
        proposal = await self.say("Магазин")
        self.assertIn("Магазин", proposal.text)
        self.assertIsNone(self.box.by_number("5"))
        draft = await self.chat.plan("Да")
        self.assertIsNone(self.box.by_number("5"))
        self.chat.accept("Да", draft)
        row = self.box.by_number("5")
        self.assertEqual(row["label"], "Магазин")
        self.assertIsNone(self.chat.pending)
        invite = self.box.invite(row["id"])
        self.assertNotIn(invite["code"], str(draft))
        owner = self.box.claim(invite["code"])
        self.assertEqual(
            (await self.say("Соедини с магазином")).route_id,
            self.box.owner(owner["line_key"])["id"],
        )
        self.assertFalse(self.chat.history)
        self.ask.assert_not_awaited()

    async def test_cancel_conflicts_duplicates_and_private_names(self):
        for phrase in [
            "Создай линию пять с названием Сверка",
            "Заведи пятую линию Сверка",
            "Мия, давай создадим новую линию Сверка на кнопке пять",
            "Создай линию Сверка на пятой кнопке",
            "Хочу подключить новую линию пять с названием Сверка",
        ]:
            result = await self.say(phrase)
            self.assertEqual(result.pending.number, "5")
            self.assertEqual(result.pending.label, "Сверка")
            await self.say("Нет, отмени.")
            self.assertIsNone(self.chat.pending)
        self.assertIsNone(self.box.by_number("5"))
        for phrase in [
            "Создай линию 0",
            "Создай линию 10",
            "Создай линию 5 и 7",
            "Создай линию пять с названием пароль секретный",
            "Создай линию пять с названием test@host.org",
            "Создай линию пять с названием sk-fakevalue",
        ]:
            self.assertIsNone((await self.say(phrase)).pending, phrase)
        await self.say("Создай линию 5 для теста")
        action = await self.chat.plan("да")
        self.box.register("Чужая", "5")
        with self.assertRaises(RouteError):
            self.chat.accept("да", action)
        self.assertEqual(self.box.by_number("5")["label"], "Чужая")
        self.ask.assert_not_awaited()

    async def test_notes_questions_and_private_labels_dont_become_commands(self):
        note = await self.say("Запомни, что на линии восемь занимаются звонками.")
        self.assertIn("восемь", note.note)
        await self.say("Создай линию пять")
        self.assertIsNone((await self.say("Почта test@example.org")).pending)
        self.assertFalse(self.box.by_number("5"))
        await self.say("Создай линию на первой кнопке с названием Проект")
        self.assertEqual(self.chat.pending.label, "Проект")
        await self.say("Отмена")
        await self.say("Заведи линию на кнопке " + "номером " * 70 + "пять для работы")
        self.assertEqual(self.chat.pending.number, "5")
        self.assertEqual(self.chat.pending.label, "Работы")
        await self.say("Отмена")
        self.ask.assert_not_awaited()
        for question in ["Кто придумал телефонные линии?", "Что такое ИИ агент?"]:
            self.assertEqual((await self.say(question)).text, "Вопрос принят.")

    async def test_move_swap_rename_disconnect_and_replacement(self):
        await self.say("Переименуй линию восемь в Календарь")
        await self.say("Да")
        self.assertEqual(self.box.owner(self.key)["label"], "Календарь")
        await self.say("Перенеси восьмую линию на пятую")
        await self.say("1")
        self.assertEqual(self.box.owner(self.key)["number"], "5")
        result = await self.say("Перенеси линию пять на шесть")
        self.assertIsNone(result.pending)
        await self.say("Поменяй местами линии пять и шесть")
        await self.say("Да, подтверждаю")
        self.assertEqual(self.box.owner(self.key)["number"], "6")
        await self.say("Освободи кнопку пять")
        await self.say("Да")
        self.assertIsNotNone(self.box.by_number("5"))
        await self.say("Подтверждаю отключение")
        self.assertIsNone(self.box.by_number("5"))
        await self.say("Перенеси линию 6 на 7")
        self.box.register("Смежная", "7")
        with self.assertRaises(RouteError):
            await self.say("Да")
        self.assertEqual(self.box.owner(self.key)["number"], "6")
        await self.say("Отключи линию 6")
        self.box.move("6", "3")
        self.box.register("Другая сессия", "6")
        with self.assertRaises(RouteError):
            await self.say("Подтверждаю отключение")
        self.assertEqual(self.box.by_number("6")["label"], "Другая сессия")
        self.ask.assert_not_awaited()

    async def test_online_capability_and_requests_for_changing_facts(self):
        self.service.provider.set_key("not-a-real-test-key")
        self.assertIn("включ", (await self.say("А у тебя есть доступ в интернет?")).text)
        self.assertIn("включ", (await self.say("У тебя интернет есть или нет?")).text)
        self.ask.assert_not_awaited()
        self.ask.return_value = Completion("Неверный ответ без источников", True)
        self.assertIn("подтвердить", (await self.say("Поищи в интернете последние новости")).text)
        messages, search = self.ask.await_args.args
        self.assertTrue(search)
        self.assertNotIn("Codex", str(messages))
        self.assertNotIn(self.key, str(messages))
        self.ask.return_value = Completion("Тепло.", True, [{"url": "https://example.org"}])
        self.assertTrue((await self.say("Проверь погоду в Париже")).sources)
        self.ask.return_value = Completion("Холодно", True)
        self.assertIn("подтвердить", (await self.say("А завтра?")).text)
        self.ask.return_value = Completion("Тепло.", True, [{"url": "https://example.org"}])
        await self.say("Проверь погоду в Париже")
        self.ask.return_value = Completion("Хорошо!", True)
        self.assertEqual((await self.say("А как у тебя дела?")).text, "Хорошо!")


class WebTools(unittest.IsolatedAsyncioTestCase):
    async def test_completed_search_without_inline_citations(self):
        tool = {
            "type": "deepseek_web_search",
            "kind": "search",
            "status": "completed",
            "sources": [
                {
                    "type": "url",
                    "url": "https://example.org/weather",
                    "title": "Прогноз",
                    "snippet": "Private snippet",
                },
                {"type": "url", "url": "https://example.org/weather"},
                {"url": "javascript:alert(1)"},
                {"url": "http://localhost:8765"},
                {"url": "http://192.168.1.50/"},
                {"url": "https://key@host.org"},
                {"url": "https://127.0.0.1/"},
                {"url": "https://[invalid"},
                {"url": "file:///tmp"},
            ],
        }
        msg = {"content": "Солнечно.", "server_tool_calls": [{"calls": [tool]}]}
        references = web_sources(msg)
        self.assertEqual(
            references,
            [{"title": "Прогноз", "url": "https://example.org/weather", "kind": "search"}],
        )
        self.assertFalse(
            web_sources({"server_tool_calls": [{"calls": [tool | {"status": "failed"}]}]})
        )
        provider = DeepSeek()
        provider.set_key("not-a-real-test-key")
        with patch("call_my_agent.llm.deepseek.httpx2.AsyncClient") as client:
            post = client.return_value.__aenter__.return_value.post
            post.return_value = Mock(
                status_code=200,
                json=lambda: {"choices": [{"message": msg, "finish_reason": "stop"}]},
            )
            result = await provider.answer([], True)
            self.assertEqual(result.sources, references)
            self.assertFalse((await provider.answer([], False)).sources)
        msg["annotations"] = [{"url_citation": {"url": "https://example.org/reference"}}]
        self.assertEqual(
            web_sources(msg),
            [{"url": "https://example.org/reference", "title": "https://example.org/reference"}],
        )


class ControlEvents(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.desk = Mock(ring=AsyncMock())
        self.line = Line(
            Mock(
                synthesize=lambda text: b"line", synthesize_as=lambda text, voice, engine: b"local"
            ),
            self.desk,
        )
        self.addAsyncCleanup(self.line.shutdown)
        self.line.inbox.register("Бюро", "8")
        self.line.dispatcher.save(Profile(enabled=True))
        with patch("call_my_agent.line.DESK_PICKUP_SECONDS", 0):
            self.call = self.line.dial("0", desk_id="i0")
            await self.call.task
            self.line.pickup(self.call.id, "desk")

    async def test_extended_yes_cannot_commit_a_cancelled_change(self):
        c = self.call
        self.line.reply(c.id, "Создай линию 5 с названием Оплата", "voice", "desk")
        await c.speaking
        self.assertEqual(c.dialogue.pending.number, "5")
        self.line.reply(c.id, "Да", "voice", "desk", listen_for_more=True)
        async with asyncio.timeout(1):
            while not c.voice_window.remaining:
                await asyncio.sleep(0.001)
            self.assertIsNone(self.line.inbox.by_number("5"))
            self.line.extend_voice(c, "Нет, погоди, ничего не меняй.")
            while not c.voice_window.remaining:
                await asyncio.sleep(0.001)
            c.voice_window.observe(Turn(1), SECOND)
            await c.speaking
        self.assertIsNone(self.line.inbox.by_number("5"))
        self.assertIsNone(c.dialogue.pending)
        self.assertEqual(c.state, "connected")

    async def test_resuming_a_capability_question_can_request_or_cancel_hangup(self):
        c = self.call
        self.line.dispatcher.provider.answer = AsyncMock(return_value=Completion("Слушаю."))
        for cancel in (True, False):
            self.line.reply(
                c.id, "Ты умеешь завершать вызов?", "voice", "desk", listen_for_more=True
            )
            async with asyncio.timeout(2):
                while not c.voice_window.remaining:
                    await asyncio.sleep(0.001)
                self.assertFalse(c.dialogue.offered_hangup or c.end_call)
                self.line.extend_voice(c, "Если да, то сделай это.")
                while not c.voice_window.remaining:
                    await asyncio.sleep(0.001)
                if cancel:
                    self.line.extend_voice(c, "Нет, не надо.")
                    while not c.voice_window.remaining:
                        await asyncio.sleep(0.001)
                c.voice_window.observe(Turn(1), SECOND)
                await c.speaking
            self.assertEqual(c.end_call, not cancel)
            self.assertFalse(c.done.is_set())
        self.assertEqual(c.question, "До связи!")
        self.line.shown(c.id, c.response_id, "desk")
        self.assertEqual(c.state, "received")

    async def test_key_interrupts_slow_provider_and_no_late_action(self):
        started = asyncio.Event()

        async def uncooperative(*_):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                return Completion("Поздний ответ", True)

        self.line.dispatcher.provider.answer = uncooperative
        c = self.call
        self.line.reply(c.id, "Что нового в мире?", "voice", "desk", listen_for_more=True)
        await asyncio.wait_for(started.wait(), 1)
        old = c.speaking
        self.line.dispatcher_key(c, "8")
        await asyncio.wait_for(asyncio.gather(old, c.speaking), 1)
        self.assertEqual(c.source, "inbox")
        self.assertEqual(c.audio, b"line")
        self.assertNotIn("Поздний", c.question)
        self.assertIsNone(self.line.inbox.peek(c.line_id))
        self.line.return_to_dispatcher(c, "desk")
        await c.speaking
        self.assertEqual(c.source, "dispatcher")
        self.assertIsNone(c.line_id)
        self.assertFalse(c.dialogue.history)
        self.line.dispatcher_key(c, "#")
        await c.speaking
        self.assertTrue(c.end_call)
        self.assertFalse(c.done.is_set())
        with self.assertRaises(Conflict):
            self.line.dispatcher_key(c, "8")
        self.line.shown(c.id, c.response_id, "desk")
        self.assertEqual(c.state, "received")
        self.assertIsNone(c.dialogue)

    async def test_late_failure_after_transfer_cannot_overwrite_the_active_line(self):
        started = asyncio.Event()
        done = asyncio.Event()

        async def delayed_failure(*_):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                await done.wait()
                raise RuntimeError("Delayed provider failure") from None

        self.line.dispatcher.provider.answer = delayed_failure
        c = self.call
        self.line.reply(c.id, "Расскажи новости", "voice", "desk")
        await asyncio.wait_for(started.wait(), 1)
        old = c.speaking
        self.line.dispatcher_key(c, "8")
        await c.speaking
        self.assertEqual(c.source, "inbox")
        previous = c.turn, c.question, c.audio
        done.set()
        await asyncio.wait_for(old, 1)
        self.assertEqual((c.turn, c.question, c.audio), previous)


class WebCall(unittest.IsolatedAsyncioTestCase):
    async def test_web_session_can_transfer_and_return_without_sharing_dialogue(self):
        app = create_app()
        line = app.state.line
        self.addAsyncCleanup(line.shutdown)
        line.dispatcher.save(Profile(enabled=True))
        key = line.inbox.register("Проект", "8")["line_key"]
        owner = {"X-CMA-Tab": "a" * 32}
        other = {"X-CMA-Tab": "b" * 32}
        async with httpx2.AsyncClient(
            base_url="http://127.0.0.1", transport=httpx2.ASGITransport(app=app)
        ) as http:
            test = await http.post(
                "/api/dispatcher/test",
                headers={"X-Call-My-Agent": "dispatcher"},
                json={"text": "Создай линию 3 с названием Черновики"},
            )
            self.assertIn("не меняются", test.json()["text"])
            self.assertFalse(line.inbox.by_number("3"))
            self.assertIsNone(line.call)
            res = await http.post(
                "/api/dial", json={"number": "0", "dispatcher": True}, headers=owner
            )
            self.assertTrue(res.is_success)
            c = line.call
            await c.task
            self.assertEqual(c.source, "dispatcher")
            path = f"/api/calls/{c.id}/"

            async def say(text):
                resp = await http.post(path + "reply", json={"reply": text}, headers=owner)
                self.assertTrue(resp.is_success, resp.status_code)
                await c.speaking

            await say("Повтори личный тест")
            for headers, expected in [(owner, True), (other, False), ({}, False)]:
                state = (await http.get("/api/state", headers=headers)).json()
                self.assertEqual("личный" in state["call"]["question"], expected)
            await say("Переключи на восьмую")
            self.assertEqual(c.source, "inbox")
            self.assertTrue(c.transferred)
            self.assertIsNone(line.inbox.peek(line.inbox.owner(key)["id"]))
            reply = await http.post(path + "dispatcher", headers=other, json={})
            self.assertEqual(reply.status_code, 409)
            reply = await http.post(path + "dispatcher", headers=owner, json={})
            self.assertTrue(reply.is_success)
            await c.speaking
            self.assertEqual(c.source, "dispatcher")
            await say("Ты умеешь сама завершить звонок?")
            self.assertFalse(c.end_call)
            self.assertIn("могу", c.question)
            await say("Если да, то сделай это")
            self.assertTrue(c.end_call)
            await http.post(path + "shown", headers=owner, json={"response_id": c.response_id})
            self.assertTrue(c.done.is_set())
            self.assertEqual(c.question, "")

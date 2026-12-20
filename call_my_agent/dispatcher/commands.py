"""Local phone commands. Never give the model handles to lines or pending changes."""

import re
from dataclasses import dataclass, field

from ..inbox import NUMBERS, RouteError
from .profile import normalize

DIGITS = (
    "ноль нуль нулевая нулевую нулевой",
    "один одна единица единицу первую первый первой первая первом",
    "два две двойка двойку вторую второй вторая втором",
    "три тройка тройку третью третий третьей третья третьем",
    "четыре четверка четверку четвертую четвертой четвертый четвертая четвертом",
    "пять пятую пятый пятой пятая пятерка пятерку пятом",
    "шесть шестую шестой шестая шестерка шестерку шестом",
    "семь седьмую седьмой седьмая семерка семерку седьмом",
    "восемь восьмую восьмой восьмая восьмерка восьмерку восьмом",
    "девять девятую девятой девятая девятка девятку девятом",
)
BUTTONS = {word: str(i) for i, words in enumerate(DIGITS) for word in [str(i), *words.split()]}
for index, ordinal in enumerate(
    ("перв", "втор", "треть", "четверт", "пят", "шест", "седьм", "восьм", "девят"), 1
):
    for suffix in ("его", "ему", "им") if ordinal == "треть" else ("ого", "ому", "ым"):
        BUTTONS[ordinal + suffix] = str(index)
SLOT = r"(?:лини[яиюй]|линией|кнопк(?:[аеиу]|ой)|цифр(?:[аеуы]|ой)|номер(?:ом)?|канал(?:а|е)?)"
DIRECTORY = r"\b(?:лини[яиюй]|линиях|линий|линиями|линией|агент(?:ы|ов|а|ом|ам|ами)?|кноп(?:ки|ок|ка|ку|ках|ке|ками)|чат(?:ы|ов|ами)?|сесси[ийя]|сеансы?|номера?|каналы?)\b"
CANCEL = {
    "отмена",
    "отмени",
    "нет",
    "не надо",
    "не нужно",
    "отбой команды",
    "я передумал",
    "передумал",
    "не хочу",
    "давай отменим",
    "оставь как есть",
    "ничего не меняй",
    "не сейчас",
    "ноль",
    "0",
}
AFFIRM = {
    "да",
    "да да",
    "да подтверждаю",
    "да верно",
    "все верно",
    "верно",
    "подтверждаю",
    "согласен",
    "окей",
    "ага",
    "конечно",
    "хорошо",
    "давай",
    "да давай",
    "1",
    "один",
    "да создай",
    "создавай",
    "да перенеси",
    "да переименуй",
}


@dataclass(frozen=True)
class Change:
    action: str
    number: str = ""
    label: str = ""
    line_id: str = ""
    previous: str = ""
    target: str = ""
    other_id: str = ""
    other_name: str = ""
    unpaired: bool = False

    def apply(self, inbox):
        """Apply only a confirmed operation to the exact routes the caller heard."""
        current = inbox.by_number(self.number)
        if self.action == "create":
            if current:
                raise RouteError("Кнопку уже заняли. Выбери другую.")
            # The owner issues the usable invitation in the local UI. No plaintext
            # credential is spoken, saved in a conversation or sent to a provider.
            inbox.register(self.label, self.number, reserve=True)
            return
        if not current or current["id"] != self.line_id or current["label"] != self.previous:
            raise RouteError("Линия изменилась. Повтори команду.")
        if self.action == "rename":
            inbox.rename(self.line_id, self.label)
        elif self.action in {"move", "swap"}:
            other = inbox.by_number(self.target)
            if ((other["id"], other["label"]) if other else ("", "")) != (
                self.other_id,
                self.other_name,
            ):
                raise RouteError("Назначение второй кнопки изменилось. Повтори команду.")
            inbox.move(self.number, self.target, self.line_id)
        elif self.action == "release":
            if not any(
                r["id"] == self.line_id and r["unpaired"] == self.unpaired
                for r in inbox.directory()
            ):
                raise RouteError("Подключение линии изменилось. Повтори команду.")
            inbox.admin(self.number, "release")
        else:
            raise RouteError("Неизвестное действие с линией.")


@dataclass
class Answer:
    text: str
    end: bool = False
    route_id: str | None = None
    note: str | None = None
    forget: int | None = None
    remember_turn: bool = False
    sources: list = field(default_factory=list)
    pending: Change | None = None
    change: Change | None = None
    route_number: str | None = None
    mailbox: bool = False
    offers_hangup: bool = False


def spoken_command(text, name, *, keep_modal=False):
    """Strip polite wrappers, not words in a label or the question sent to the LLM."""
    if text.strip() == "#":
        return "#"
    # Both "на 8-ю линию" and "к 8-му агенту" occur in transcripts.
    value = normalize(
        re.sub(r"\b([0-9])[-‑–](?:й|я|ю|ой|ый|ую|ом|м|му|го)\b", r"\1", text, flags=re.IGNORECASE)
    )
    title = re.escape(normalize(name))
    prefix = rf"{title}|алло|ну ка|ну|а|так|окей|слушай|смотри|короче|пожалуйста|будь добра|будь добр|давай ка"
    if not keep_modal:
        prefix += r"|ты можешь|можешь ли ты|можешь|могла бы ты|не могла бы ты|можно ли|можно"
    prefix = rf"(?:{prefix})"
    ending = rf"(?:{title}|пожалуйста|если можно|будь добра|будь добр|спасибо тебе|спасибо|о|o)"
    # A configured name can itself be a polite word. Possessive repeats
    # prevent ambiguous matches from backtracking on long ASR fragments.
    stripped = re.sub(rf"^(?:{prefix} )++", "", value)
    return re.sub(rf"(?: {ending})++$", "", stripped).strip()


def goodbye(value, *, explicit=False):
    """A standalone farewell or explicit request, never a quoted or negated example."""
    if re.search(r"\b(?:не|нельзя|если|вместо|зачем|почему|как|когда)\b", value):
        return False
    value = " ".join(word for word in value.split() if word not in {"пожалуйста", "ты"})
    if value in {"все", "все спасибо", "спасибо все", "это все", "на этом все", "до связи", "#"}:
        return not explicit
    closing = re.sub(
        r"^(?:(?:ну|все|это все|на этом все|на этом закончим|на этом|спасибо большое|спасибо|большое спасибо|хорошо|ладно|понял|понятно|окей|да|давай|тогда|теперь|уже|можешь|сам|сама|пожалуйста) )++",
        "",
        value,
    )
    closing = re.sub(
        r"(?: (?:сама|сам|пожалуйста|теперь|уже|тогда|давай|спасибо|пока|до связи))+$", "", closing
    )
    if not explicit and re.fullmatch(
        r"пока(?: пока)?|до связи|до свидания|до встречи|прощай|увидимся|"
        r"заканчиваем|закончим|завершаем|все на этом",
        closing,
    ):
        return True
    return bool(
        re.fullmatch(
            r"(?:отбой|отключайся|отключаться|отсоединяйся|"
            r"(?:положи|положить|положим|класть|клади|кладите|положите|повесь|повесить|вешай|вешать|брось|бросай|бросить|бросать|кинь|кинь ка|кидай|кидать|опусти|сбрось|сбрасывай|убери)(?: уже| сама| сам)? (?:телефон|трубку)|"
            r"(?:закончим|завершим|завершай|заверши|завершите|завершить|закончить|заканчивай|закончи|прерви|отключи|отмени|сбрось|сбрасывай|сбросить|скинь|скидывай|закрой)(?: этот| наш| текущий)? (?:вызов|звонок|разговор|связь|соединение|сеанс|диалог)|"
            r"сбрасывай)",
            closing,
        )
    )


def button(text):
    """Parse one entire destination. A number inside a sentence is never enough."""
    text = re.sub(r"\b(?:агентом|агенту|агента|чатом|чату) котор(?:ый|ого|ому) на\b", "на", text)
    name = re.sub(
        rf"\b(?:{SLOT}|под|на|с|со|к|ко|агентом|агенту|агента|чатом|чату|чат|цифрой|сессию|сессией|по)\b",
        " ",
        text,
    )
    return BUTTONS.get(" ".join(name.split()))


def status(row):
    if row["unpaired"]:
        return "ждёт подключения чата"
    if row["has_response"]:
        return "есть ответ"
    if row["direct"]:
        return "прямой чат"
    if row["waiting"]:
        return "агент на связи"
    return "принимает сообщения"


def show_lines(query, lines):
    if re.search(
        r"\b(?:что (?:такое|значит|означает)|зачем|почему|история|придумал\w*|параллельн\w+|"
        r"электропередач\w*|геометрии|горячей|горячая|интернет\w*|поищи|загугли|переведи слово)\b",
        query,
    ):
        return None
    asks = bool(
        re.search(
            r"\b(?:каки[ехм]|какой|какая|какую|какое|перечисли|перечислить|список|покажи|показать|скажи|назови|назвать|расскажи|сколько|кто|что|где|занят[аы]?|свободн[аы]?|доступн[аы]?|подключены|есть ли|есть у|у нас есть|состояние|статус|проверь)\b",
            query,
        )
    )
    simple = " ".join(
        word for word in query.split() if word not in {"ты", "меня", "мне", "сейчас", "тут", "еще"}
    )
    call_options = re.fullmatch(
        r"(?:кого|кому|куда|с кем|к кому|на кого) (?:(?:можно|можешь|могу|умеешь) )?"
        r"(?:соединить|соединиться|перевести|переключить|переключиться|позвонить|набрать|"
        r"поговорить|связаться|подключиться|подключить|вызвать)",
        simple,
    )
    by_digit = re.fullmatch(r"(?:кто|что)(?: там)? (?:у нас )?(?:на|с) (\w+)", simple)
    directory = bool(re.search(DIRECTORY, query))
    if not (
        (directory and asks)
        or call_options
        or (by_digit and by_digit[1] in BUTTONS)
        or simple in {"какие есть подключения", "покажи подключения", "список подключений"}
        or query
        in {
            "линии",
            "мои линии",
            "все линии",
            "агенты",
            "свободные кнопки",
            "кто на связи",
            "кто сейчас на связи",
            "кто подключен",
            "кто сейчас подключен",
            "кто у нас на связи",
            "список контактов",
        }
    ):
        return None
    numbers = [BUTTONS[x] for x in query.split() if x in BUTTONS]
    if len(numbers) == 1 and not re.search(r"\b(?:сколько|перечисли)\b", query):
        number = numbers[0]
        if number == "0":
            return Answer("На нуле диспетчер. Ты уже здесь.")
        row = next((r for r in lines if r["number"] == number), None)
        if not row:
            return Answer(f"Кнопка {number} свободна.")
        return Answer(f"Линия {number}. {row['label']}. {status(row).capitalize()}.")
    free = [n for n in NUMBERS if not any(row["number"] == n for row in lines)]
    if re.search(r"\b(?:свободн\w*|незанят\w*|не занят\w*|пуст\w*)\b", query):
        return Answer(
            "Свободные кнопки. " + ", ".join(free) + "." if free else "Все девять кнопок заняты."
        )
    if not lines:
        return Answer("Кнопки с первой по девятую свободны. Можно создать линию.")
    if "сколько" in query:
        return Answer(
            f"Занято кнопок — {len(lines)}. Свободно — {len(free)}. Ждут подключения чата — {sum(bool(r['unpaired']) for r in lines)}."
        )
    full = bool(re.search(r"\b(?:все|всех|занят\w+|статус|состояние|ожидают|ждут)\b", query))
    listing = []
    for row in lines:
        label = row["label"] if full or not row["unpaired"] else ""
        info = status(row) if full or row["unpaired"] or row["has_response"] else ""
        listing.append(" — ".join(filter(None, (row["number"], label, info))))
    return Answer(". ".join(listing) + ".")


def alias_tokens(value, glossary):
    aliases = {
        "codex": "кодекс",
        "opencode": "опенкод",
        "orca": "орка",
        "оркой": "орка",
        "орку": "орка",
        "орке": "орка",
    }
    value = normalize(value)
    for item in glossary:
        if item.get("say"):
            value = re.sub(
                rf"\b{re.escape(normalize(item['say']))}\b", normalize(item["term"]), value
            )
    value = re.sub(r"\bо(?:у)?пен код", "опенкод", value)
    words = (aliases.get(w, w) for w in value.split())
    return {re.sub(r"(?<=[а-я]{4})(?:ями|ой|ом|ем|ам|ах|а|у|ы|е|и|ой|ю)$", "", w) for w in words}


def route_request(utterance, lines, glossary=()):
    """Only a routing verb, an explicit destination or a single key can transfer."""
    value = re.sub(
        r"^(?:(?:давай|тогда|сейчас|теперь|еще|я хочу|хочу|чтобы ты|мне нужно|нужно|надо|мне надо|пожалуйста|меня|мне|ты сможешь|ты) )+",
        "",
        utterance,
    )
    if re.match(r"^(?:переведи|перевести|открой|включи|набери) ", value) and not (
        re.search(DIRECTORY, value)
        or any(word in BUTTONS for word in value.split())
        or re.search(r"\b(?:на|с|к|со|в) (?:кодекс\w*|орка|codex|opencode)\b", value)
    ):
        return None
    mailbox = bool(
        re.match(r"(?:оставь|оставить|передай|записать) (?:голосовое )?сообщение ", value)
    )
    verb = re.match(
        r"(?:(?:соедин(?:и|ите|ить|иться|яй|ила|ишь)|переключ(?:и|ите|ить|иться|ай|ила|ишь)|перев(?:еди|едите|ести|оди|ела|едешь)|"
        r"перекинь|перебрось|перенаправь|набери|наберем|набрать|позови|подключи(?:ть|ться)?|подсоедини|"
        r"свяжи|связаться|позвони(?:ть|м)?|вызови|дозвонись|поговорить|дай поговорить|включи|открой)|"
        r"(?:оставь|оставить|передай|записать) (?:голосовое )?сообщение)"
        r"(?: меня| мне| нас| вызов| звонок)?(?: пожалуйста)?(?: на| с| к| со| по| ко| для| в)? ",
        value,
    )
    if verb:
        target = value[verb.end() :]
    elif value in BUTTONS or re.fullmatch(
        rf"(?:(?:на|к|с|по) )?(?:{SLOT} (?:номер )?[\w ]+|\w+ {SLOT})", value
    ):
        target = value
    else:
        return None
    if re.search(r"\b(?:не|нет|отмена|передумал|вместо|погоди|подожди|стоп)\b", target):
        return Answer("Остаюсь на линии.")
    number = button(target)
    if number == "0":
        return Answer("Ты уже у диспетчера.")
    if number is not None:
        matches = [row for row in lines if row["number"] == number]
    else:
        target = re.sub(
            rf"\b(?:{SLOT}|агента|агентом|агенту|чатом|чат|сессией|сессию|пожалуйста)\b",
            " ",
            target,
        )
        words = alias_tokens(target, glossary)
        matches = [r for r in lines if words and words <= alias_tokens(r["label"], glossary)]
    if len(matches) == 1:
        row = matches[0]
        if row["unpaired"] and not mailbox:
            return Answer(
                f"Линия {row['number']} ждёт подключения чата. Можно сказать «оставить сообщение на линии {row['number']}»."
            )
        return Answer(
            f"Соединяю с линией {row['number']}.",
            route_id=row["id"],
            route_number=row["number"],
            mailbox=mailbox,
        )
    if matches:
        return Answer(
            "Подходят несколько линий. Нужен номер. "
            + ". ".join(f"{r['number']} — {r['label']}" for r in matches)
        )
    return Answer("Такой линии нет. Можно попросить список линий.")

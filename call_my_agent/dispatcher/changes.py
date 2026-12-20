"""Build reversible conversational drafts. Only accepted confirmations may mutate a line."""

import re
from dataclasses import replace

from ..inbox import NUMBERS
from .commands import AFFIRM, BUTTONS, CANCEL, SLOT, Answer, Change, button
from .profile import private

CREATE = r"(?:создай|создайте|создать|создаем|создадим|добавь|добавить|заведи|завести|открой|сделай|выдели|зарезервируй|займи|подключи(?:ть)?(?= (?:мне )?(?:новую|еще одну) ))"
RESOURCE = r"(?:лини[яиюей]|кнопк[ауие]|канал|слот|номер|сессию)"
NAME_PREFIX = r"(?:(?:с (?:названием|именем)|под (?:названием|именем)|назови(?: ее)?|для|это|название|пусть будет|назовем|имя|в) )+"
CANCEL_ACTION = re.compile(
    r"\b(?:не надо|не нужно|нет|не хочу|не делай|не создавай|не меняй|не удаляй|отмени|отмена|передумал[аи]?|подожди|погоди|стоп)\b"
)


def label(value):
    value = re.sub("^" + NAME_PREFIX, "", value).strip()
    if not value or value in {
        "без имени",
        "без названия",
        "любая",
        "любую",
        "новая",
        "новую",
        "первую свободную",
    }:
        return ""
    if not 1 <= len(value) <= 36 or private(value) or not any(c.isalnum() for c in value):
        return None
    return value[0].upper() + value[1:]


def parse_destination(value):
    """Remove the spoken slot at either edge. Keep the other words as a label."""
    value = re.sub(r"\b(?:пожалуйста|мне|нам|новую|отдельную)\b", " ", value)
    value = " ".join(value.split())
    if re.search(r"\b(?:\d{2,}|десять|десятую|десятая)\b", value):
        return "?", ""
    words = value.split()
    numbers = [i for i, w in enumerate(words) if w in BUTTONS]
    if not numbers:
        return "", re.sub(rf"^(?:{SLOT}|под номером|на кнопке)\b", "", value).strip()
    if len(numbers) != 1:
        return "?", ""
    # Walk out from the one spoken digit. This accepts both "линию пять
    # для покупок" and "линию покупки на пятую кнопку" in linear time.
    start = i = numbers[0]
    end = i + 1
    while start and re.fullmatch(rf"(?:на|под|за|к|{SLOT})", words[start - 1]):
        start -= 1
    if end < len(words) and re.fullmatch(SLOT, words[end]):
        end += 1
    rest = " ".join(words[:start] + words[end:])
    rest = re.sub(rf"^(?:{SLOT}|для линии)\b", "", rest).strip()
    return BUTTONS[words[i]], rest


def free_options(rows):
    return ", ".join(n for n in NUMBERS if n not in rows)


def propose_create(rows, number="", name=""):
    free = free_options(rows)
    if not free:
        return Answer("Свободных кнопок нет. Все девять заняты.")
    if name is None:
        return Answer("Нужно короткое название до тридцати шести знаков без кодов и паролей.")
    if number and number not in NUMBERS:
        return Answer("Для новой линии выбери одну кнопку от одного до девяти.")
    if number in rows:
        return Answer(
            f"Кнопка {number} уже занята. Свободны {free}.", pending=Change("slot", label=name)
        )
    if not number:
        return Answer(
            "На какую кнопку? Назови или нажми свободную цифру. Свободны " + free + ".",
            pending=Change("slot", label=name),
        )
    if not name:
        return Answer(
            f"Как назвать линию {number}? Можно сказать «без названия».",
            pending=Change("name", number),
        )
    return Answer(
        f"Создать линию {number} «{name}»? Скажи да или нет.",
        pending=Change("create", number, name),
    )


def confirmation(draft, query, rows):
    if query in CANCEL or CANCEL_ACTION.search(query):
        return Answer("Отмена. Линии не изменились.")
    if draft.action == "slot":
        if query in {"первую свободную", "первую свободную кнопку", "любую", "любую свободную"}:
            number = next((n for n in NUMBERS if n not in rows), "")
            return propose_create(rows, number, draft.label)
        number = button(query)
        if number:
            return propose_create(rows, number, draft.label)
        return Answer("Нужна одна свободная цифра или слово «отмена».", pending=draft)
    if draft.action == "name":
        if query in AFFIRM or not query or len(query) > 80 or private(query):
            return Answer("Скажи название без личных данных или скажи «отмена».", pending=draft)
        name = label(query)
        if name == "":
            name = f"Линия {draft.number}"
        return propose_create(rows, draft.number, name)
    if draft.action == "release":
        if query not in {"подтверждаю отключение", "да отключи", "подтверждаю отключение линии"}:
            return Answer(
                "Чтобы отключить чат, скажи «подтверждаю отключение». Для отмены скажи «нет».",
                pending=draft,
            )
        return Answer(f"Кнопка {draft.number} освобождена.", change=draft)
    if query not in AFFIRM:
        return Answer("Повтори, пожалуйста. Скажи да или нет.", pending=draft)
    if draft.action == "create":
        return Answer(
            f"Линия {draft.number} создана. Для подключения чата получи код в разделе «Линии».",
            change=draft,
        )
    if draft.action == "rename":
        return Answer(f"Теперь линия {draft.number} называется «{draft.label}».", change=draft)
    if draft.action == "move":
        return Answer(f"Готово. Теперь «{draft.previous}» на кнопке {draft.target}.", change=draft)
    return Answer(
        f"Готово. Кнопки {draft.number} и {draft.target} поменялись местами.", change=draft
    )


def change_request(value, lines, pending):
    rows = {row["number"]: row for row in lines}
    query = re.sub(
        r"^(?:(?:давай|теперь|я хочу|хочу|мне надо|мне нужно|надо|нужно|просьба|пожалуйста) )+",
        "",
        value,
    )
    if re.match(
        r"^не (?:созда|добав|переимен|перен|удал|меня|отключ|освобо|переключ|соедин|звон|заверш|сбрас|брос|клади|полож|вешай)",
        query,
    ):
        return Answer("Хорошо, оставлю всё как есть.")
    create = re.match(
        rf"^{CREATE} (?:(?:мне|нам|еще|одну|новую|отдельную|свободную|пожалуйста) )*(?:(\w+) )?{RESOURCE}(?: |$)",
        query,
    )
    if create:
        if CANCEL_ACTION.search(query):
            return Answer("Хорошо, ничего не меняю.")
        if private(query):
            return Answer("Не буду использовать личные данные для названия.")
        raw = " ".join(filter(None, [create.group(1), query[create.end() :]]))
        first_free = re.match(r"^(?:(?:первую|любую) )?свободную(?: |$)", raw)
        if first_free:
            number = next((n for n in NUMBERS if n not in rows), "")
            name = raw[first_free.end() :]
        else:
            number, name = parse_destination(raw)
        return propose_create(rows, number, label(name))
    command = re.match(
        r"^(переименуй|переименовать|назови|перенеси|перенести|переставь|перемести|переназначь|прикрепи|закрепи|поменяй местами|поменяй|обменяй|освободи|отключи|удали|убери) (.+)$",
        query,
    )
    if command:
        verb, rest = command.groups()
        numbers = [BUTTONS[x] for x in rest.split() if x in BUTTONS]
        if not re.search(rf"\b{SLOT}\b", rest) and not (
            numbers and verb != "назови" and rest.split()[0] in BUTTONS
        ):
            return None
        if not numbers and verb == "назови":
            return None
        if CANCEL_ACTION.search(query) or private(query):
            return Answer("Хорошо, ничего не меняю.")
        if not numbers or any(n not in NUMBERS for n in numbers):
            return Answer("Укажи номер линии от одного до девяти.")
        number = numbers[0]
        row = rows.get(number)
        if not row:
            return Answer(f"Кнопка {number} свободна.")
        draft = Change("", number, line_id=row["id"], previous=row["label"])
        if verb in {"переименуй", "переименовать", "назови"}:
            _, name = parse_destination(rest)
            name = label(name)
            if not name or len(numbers) != 1:
                return Answer(
                    "Скажи номер и новое имя. Например, переименуй линию пять в «Проект»."
                )
            return Answer(
                f"Переименовать линию {number} в «{name}»? Скажи да или нет.",
                pending=replace(draft, action="rename", label=name),
            )
        if verb in {"освободи", "отключи", "удали", "убери"}:
            if len(numbers) != 1 or button(rest) != number:
                return Answer("Укажи одну кнопку, которую хочешь освободить.")
            if row["pending"] or row["has_response"]:
                return Answer("На линии есть сообщения. Сначала забери их.")
            return Answer(
                f"Отключить «{row['label']}» от кнопки {number}? Скажи «подтверждаю отключение» или «нет».",
                pending=replace(draft, action="release", unpaired=row["unpaired"]),
            )
        if len(numbers) != 2 or numbers[1] == number:
            return Answer("Назови две разные кнопки. Например, перенеси линию пять на шесть.")
        target = numbers[1]
        if other := rows.get(target):
            if verb not in {"поменяй местами", "поменяй", "обменяй"}:
                return Answer(
                    f"Кнопка {target} занята. Если нужен обмен, скажи «поменяй местами линии {number} и {target}»."
                )
            return Answer(
                f"Поменять местами линии {number} «{row['label']}» и {target} «{other['label']}»? Скажи да или нет.",
                pending=replace(
                    draft,
                    action="swap",
                    target=target,
                    other_id=other["id"],
                    other_name=other["label"],
                ),
            )
        return Answer(
            f"Перенести «{row['label']}» с кнопки {number} на {target}? Скажи да или нет.",
            pending=replace(draft, action="move", target=target),
        )
    if pending:
        return confirmation(pending, value, rows)
    return None

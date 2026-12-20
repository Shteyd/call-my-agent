"""Distinguish a request to hang up from a question about that capability."""

import re

from .commands import Answer, goodbye, spoken_command
from .profile import Profile

# ASR can join the question and the request without any punctuation. Require
# the *whole* question to refer to this phone, and an explicit action after it.
HANDSET_VERB = r"(?:положить|класть|бросить|бросать|кинуть|кидать|повесить|вешать)"
HANDSET = rf"(?:{HANDSET_VERB} (?:трубку|телефон)|трубку {HANDSET_VERB})"
CALL = (
    r"(?:завершить|закончить|сбросить|прервать|отключить|сбрасывать|завершать) "
    r"(?:этот |наш |текущий )?(?:звонок|вызов|разговор|связь|соединение)"
)
QUESTION = re.compile(
    r"(?:(?:скажи|подскажи)(?: мне)? (?:а )?|если )?"
    r"(?:(?:можешь|умеешь|сможешь|сумеешь|способен|способна|можете|умеете|научился|научилась)(?: ли)?|можно ли|"
    r"(?:есть ли у тебя|у тебя есть|есть у тебя) (?:такая )?возможность|в состоянии) "
    rf"(?P<action>{HANDSET}|{CALL}|отключиться|отсоединиться)"
    r"(?: со своей стороны)?(?: или нет)?(?: (?:то )?(?P<rest>.+))?"
)
CONDITION = r"если (?:(?:можешь|сможешь|умеешь|сумеешь)(?: это сделать)?|это возможно|получится)"
REQUEST = re.compile(
    r"(?:(?:можешь|умеешь)(?: ли)? это сделать )?"
    rf"(?:(?:и|а|ну) )?(?:(?P<condition>{CONDITION}|если да|если есть) (?:то )?)?"
    r"(?:(?:да|тогда|давай|ну) )*+"
    rf"(?P<action>.+?)(?: (?P<suffix>{CONDITION}))?"
)
SHORT_ACTION = re.compile(
    r"(?:(?:положи|клади|брось|бросай|повесь|вешай|кинь|кидай|сбрось|сбрасывай|"
    r"заверши|завершай|закончи|заканчивай)(?: ее|его)?|сделай(?: это)?)"
)
MODIFIERS = {
    "ты",
    "вы",
    "сам",
    "сама",
    "сами",
    "самостоятельно",
    "вообще",
    "сейчас",
    "пожалуйста",
    "уже",
    "теперь",
    "просто",
}


def requested_action(rest: str, *, context: bool) -> bool:
    """'Если да' and 'сделай это' need a clear antecedent in this call."""
    if not context and "если" not in rest.split():
        return False
    request = REQUEST.fullmatch(rest)
    if not request:
        return False
    condition = request["condition"] or request["suffix"]
    if not context and condition in {None, "если да", "если есть"}:
        return False
    action = request["action"]
    return bool(context and SHORT_ACTION.fullmatch(action)) or goodbye(action, explicit=True)


def hangup_request(text: str, profile: Profile, command: str, offered: bool) -> Answer | None:
    """Resolve short imperatives only in this question or just after an accepted offer."""
    opening = spoken_command(text, profile.name, keep_modal=True)
    simple = " ".join(word for word in opening.split() if word not in MODIFIERS)
    question = QUESTION.fullmatch(simple)
    # Keep the conventional polite request "можешь положить трубку?". A
    # capability question such as "можешь ли ты..." never hangs up on its own.
    if question and not question["rest"]:
        polite = opening.replace(" пожалуйста", "") == "можешь " + question["action"]
        if polite and goodbye(command):
            return Answer("До связи!", end=True)
        say = "Скажите" if profile.form == "вы" else "Скажи"
        return Answer(f"Да, могу. {say} «положи трубку», и я завершу звонок.", offers_hangup=True)
    rest = question["rest"] if question else simple
    if goodbye(command) or requested_action(rest, context=bool(question) or offered):
        return Answer("До связи!", end=True)
    return None

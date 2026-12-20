"""A phone call can allocate one free speed dial. No credentials in the call snapshot."""

from dataclasses import dataclass

from .inbox import NUMBERS, RouteError

DIGITS = ("ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")


def choices(inbox, own_id):
    taken = {r["number"] for r in inbox.directory() if r["id"] != own_id}
    options = [n for n in NUMBERS if n not in taken]
    if not options:
        return None
    if len(taken) == 0:
        return "Нажмите цифру от одного до девяти."
    if len(taken) <= 3:
        busy = ", ".join(DIGITS[int(n)] for n in sorted(taken))
        occupied = f"Кнопка {busy} занята." if len(taken) == 1 else f"Заняты кнопки {busy}."
        return f"{occupied} Нажмите свободную цифру от одного до девяти."
    available = ", ".join(DIGITS[int(n)] for n in options)
    return f"Выберите кнопку. Доступны {available}."


@dataclass
class Pairing:
    session: str
    key_hash: str
    label: str
    previous_id: str | None = None
    selected: str | None = None
    status: str | None = None

    def invitation(self, inbox, intro):
        options = choices(inbox, self.previous_id)
        if not options:
            raise RouteError("Все девять линий заняты. Сначала освободите кнопку.")
        return f"{intro.rstrip(' .!?')}. На какую линию меня поставить? {options} Ноль для отмены."

    def choose(self, inbox, button):
        if button == "0":
            self.status = "cancelled"
            return "Подключение отменено."
        slot = inbox.by_number(button)
        if slot and slot["id"] != self.previous_id:
            options = choices(inbox, self.previous_id)
            if not options:
                self.status = "full"
                return "Свободных линий больше нет."
            return f"Линия {DIGITS[int(button)]} занята. {options} Ноль для отмены."
        try:
            inbox.select_button(self.session, self.key_hash, self.label, button, self.previous_id)
        except RouteError:
            self.status = "conflict"
            return "Настройки изменились. Повторите подключение из чата."
        self.status = "connected"
        self.selected = button
        return f"Готово. Для связи нажмите кнопку {DIGITS[int(button)]}. До встречи!"

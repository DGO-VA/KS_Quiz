from datetime import datetime

from app.timeutil import to_local

KIND_LABEL = {
    "single": "Один вариант",
    "multi": "Несколько вариантов",
    "text": "Текст",
    "audio": "Запись голоса",
}

FLOW_LABEL = {
    "together": "Все вопросы сразу",
    "listen": "Аудирование",
    "board": "Можно переключаться",
    "speak": "Спикинг",
}

MODE_LABEL = {
    "sync": "Все вместе",
    "free": "Свободный старт",
    "paper": "Бумага и проектор",
}

STATUS_LABEL = {
    "draft": "Черновик",
    "live": "Идёт",
    "closed": "Завершено",
    "archived": "Архив",
    "in_progress": "Заполняет",
    "submitted": "Сдан",
    "wait": "Ожидание",
    "ready": "Можно начинать",
    "section": "Идёт раздел",
    "done": "Время вышло",
    "submitted_view": "Сдан",
}


def fmt_points(value) -> str:
    if value is None:
        return "—"
    number = float(value)
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return f"{number:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def format_dt(value: datetime | None) -> str:
    local = to_local(value)
    if local is None:
        return "—"
    return local.strftime("%d.%m.%Y %H:%M")


def format_duration(seconds: int) -> str:
    seconds = int(seconds)
    minutes, rest = divmod(seconds, 60)
    if minutes and rest:
        return f"{minutes} мин {rest} с"
    if minutes:
        return f"{minutes} мин"
    return f"{rest} с"


def minutes_value(seconds: int) -> str:
    number = seconds / 60
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return f"{number:.2f}".rstrip("0").rstrip(".")

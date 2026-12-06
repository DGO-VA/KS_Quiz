from __future__ import annotations

from app.scoring import KINDS, fold


class FormError(Exception):
    pass


def parse_points(raw, default: float = 0) -> float:
    text = str(raw if raw is not None else "").strip().replace(",", ".")
    if not text:
        return float(default)
    try:
        value = float(text)
    except ValueError as exc:
        raise FormError("Баллы должны быть числом.") from exc
    if value < -100 or value > 1000:
        raise FormError("Баллы должны быть в пределах от -100 до 1000.")
    return round(value, 2)


def parse_minutes(raw) -> int:
    text = str(raw or "").strip().replace(",", ".")
    if not text:
        raise FormError("Укажите длительность раздела в минутах.")
    try:
        minutes = float(text)
    except ValueError as exc:
        raise FormError("Длительность должна быть числом.") from exc
    seconds = int(round(minutes * 60))
    if seconds < 15 or seconds > 24 * 3600:
        raise FormError("Таймер раздела: от 15 секунд до 24 часов.")
    return seconds


def parse_team_limit(raw) -> int:
    try:
        value = int(str(raw or "10").strip())
    except ValueError as exc:
        raise FormError("Лимит команд должен быть целым числом.") from exc
    if value < 1 or value > 500:
        raise FormError("Лимит команд: от 1 до 500.")
    return value


def parse_audio_limit(raw) -> int:
    try:
        value = int(str(raw or "60").strip())
    except ValueError as exc:
        raise FormError("Лимит записи должен быть целым числом секунд.") from exc
    if value < 5 or value > 600:
        raise FormError("Лимит записи: от 5 до 600 секунд.")
    return value


def parse_span(raw, low: int, high: int, label: str) -> int:
    text = str(raw if raw is not None else "").strip().replace(",", ".")
    if not text:
        return 0
    try:
        value = int(round(float(text)))
    except ValueError as exc:
        raise FormError(f"{label}: укажите число секунд.") from exc
    if value < low or value > high:
        raise FormError(f"{label}: от {low} до {high} секунд.")
    return value


def clean_text(raw, limit: int, label: str) -> str:
    text = str(raw or "").replace("\r\n", "\n").strip()
    if len(text) > limit:
        raise FormError(f"{label}: максимум {limit} символов.")
    return text


def draft_from_form(form) -> dict:
    choice_text = form.getlist("choice_text")
    choice_points = form.getlist("choice_points")
    accepted_text = form.getlist("accepted_text")
    accepted_points = form.getlist("accepted_points")
    choices = []
    for index, text in enumerate(choice_text):
        points = choice_points[index] if index < len(choice_points) else "0"
        choices.append({"text": text, "points": points})
    accepted = []
    for index, text in enumerate(accepted_text):
        points = accepted_points[index] if index < len(accepted_points) else "1"
        accepted.append({"text": text, "points": points})
    if not choices:
        choices = [{"text": "", "points": "0"}, {"text": "", "points": "0"}]
    if not accepted:
        accepted = [{"text": "", "points": "1"}]
    return {
        "prompt": form.get("prompt") or "",
        "answer_kind": form.get("answer_kind") or "single",
        "audio_limit_sec": form.get("audio_limit_sec") or "60",
        "audio_max_points": form.get("audio_max_points") or "1",
        "prep_sec": form.get("prep_sec") or "0",
        "answer_sec": form.get("answer_sec") or "0",
        "play_with_record": form.get("play_with_record") == "1",
        "choices": choices,
        "accepted": accepted,
    }


def draft_from_question(question) -> dict:
    choices = [{"text": item.text, "points": item.points} for item in question.choices]
    accepted = [{"text": item.text, "points": item.points} for item in question.accepted]
    return {
        "prompt": question.prompt,
        "answer_kind": question.answer_kind,
        "audio_limit_sec": question.audio_limit_sec,
        "audio_max_points": question.audio_max_points,
        "prep_sec": question.prep_sec,
        "answer_sec": question.answer_sec,
        "play_with_record": bool(question.play_with_record),
        "choices": choices or [{"text": "", "points": 0}, {"text": "", "points": 0}],
        "accepted": accepted or [{"text": "", "points": 1}],
    }


def empty_draft() -> dict:
    return {
        "prompt": "",
        "answer_kind": "single",
        "audio_limit_sec": 60,
        "audio_max_points": 1,
        "prep_sec": 0,
        "answer_sec": 0,
        "play_with_record": False,
        "choices": [{"text": "", "points": 0}, {"text": "", "points": 0}],
        "accepted": [{"text": "", "points": 1}],
    }


def validate_question(draft: dict, has_media: bool) -> dict:
    kind = draft.get("answer_kind")
    if kind not in KINDS:
        raise FormError("Выберите, как принимается ответ.")
    prompt = clean_text(draft.get("prompt"), 5000, "Текст вопроса")
    if not prompt and not has_media:
        raise FormError("Нужен текст вопроса, картинка или другое медиа.")
    cleaned = {
        "prompt": prompt,
        "answer_kind": kind,
        "audio_limit_sec": parse_audio_limit(draft.get("audio_limit_sec")),
        "audio_max_points": parse_points(draft.get("audio_max_points"), default=1),
        "choices": [],
        "accepted": [],
    }
    if kind in {"single", "multi"}:
        seen = set()
        for item in draft.get("choices") or []:
            text = clean_text(item.get("text"), 500, "Вариант")
            if not text:
                continue
            key = fold(text)
            if key in seen:
                raise FormError("Одинаковые варианты в одном вопросе не нужны.")
            seen.add(key)
            cleaned["choices"].append({"text": text, "points": parse_points(item.get("points"))})
        if len(cleaned["choices"]) < 2:
            raise FormError("Нужны хотя бы два варианта ответа.")
    if kind == "text":
        seen = set()
        for item in draft.get("accepted") or []:
            text = clean_text(item.get("text"), 300, "Формулировка")
            if not fold(text):
                continue
            key = fold(text)
            if key in seen:
                raise FormError("В списке правильных ответов есть повтор.")
            seen.add(key)
            cleaned["accepted"].append({"text": text, "points": parse_points(item.get("points"), default=1)})
    return cleaned

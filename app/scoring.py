from __future__ import annotations

import re

KINDS = ("single", "multi", "text", "audio")


def fold(text: str | None) -> str:
    value = (text or "").replace("\u00a0", " ").strip().casefold()
    value = value.replace("ё", "е")
    return re.sub(r"\s+", " ", value)


def score_question(
    question: dict,
    *,
    text: str = "",
    selected: list[int] | None = None,
    has_audio: bool = False,
) -> tuple[float | None, bool]:
    """Вернуть (автобаллы, нужна ли ручная проверка).

    None в баллах значит, что число появится только после ведущего.
    """
    kind = question.get("answer_kind")
    if kind == "audio":
        if has_audio:
            return None, True
        return 0.0, False
    if kind == "text":
        folded = fold(text)
        if not folded:
            return 0.0, False
        for item in question.get("accepted") or []:
            if fold(item.get("text")) == folded and fold(item.get("text")):
                return float(item.get("points") or 0), False
        return None, True
    if kind in {"single", "multi"}:
        chosen = [int(item) for item in (selected or [])]
        if kind == "single":
            chosen = chosen[:1]
        points = {int(choice["id"]): float(choice.get("points") or 0) for choice in question.get("choices") or []}
        total = sum(points.get(item, 0.0) for item in chosen)
        return round(max(total, 0.0), 2), False
    return 0.0, False


def question_max(question: dict) -> float:
    kind = question.get("answer_kind")
    if kind == "audio":
        return round(float(question.get("audio_max_points") or 0), 2)
    if kind == "text":
        accepted = [float(item.get("points") or 0) for item in question.get("accepted") or []]
        return round(max(accepted, default=0.0), 2)
    if kind == "single":
        values = [float(choice.get("points") or 0) for choice in question.get("choices") or []]
        return round(max(values, default=0.0), 2)
    if kind == "multi":
        total = sum(
            float(choice.get("points") or 0)
            for choice in question.get("choices") or []
            if float(choice.get("points") or 0) > 0
        )
        return round(total, 2)
    return 0.0


def points_of(answer) -> float | None:
    if answer is None:
        return 0.0
    if answer.manual_points is not None:
        return round(float(answer.manual_points), 2)
    if answer.needs_review and not answer.reviewed:
        return None
    if answer.auto_points is None:
        return 0.0
    return round(float(answer.auto_points), 2)


def is_pending(answer) -> bool:
    return points_of(answer) is None


def tally(snapshot: dict, answers_by_id: dict) -> dict:
    got = 0.0
    pending = 0
    maximum = 0.0
    for section in snapshot.get("sections") or []:
        for question in section.get("questions") or []:
            maximum += question_max(question)
            points = points_of(answers_by_id.get(question["id"]))
            if points is None:
                pending += 1
            else:
                got += points
    return {"got": round(got, 2), "pending": pending, "max": round(maximum, 2)}


def explain(question: dict, answer) -> str:
    if answer is None:
        return "Ответа нет, в зачёт идёт 0."
    if answer.manual_points is not None:
        return "Балл поставлен вручную."
    kind = question.get("answer_kind")
    if kind == "text":
        if not fold(getattr(answer, "text_value", "")):
            return "Пустой ответ, 0."
        if answer.needs_review and not answer.reviewed:
            return "Этого ответа нет в списке. Нужна проверка."
        return "Ответ совпал со списком."
    if kind == "audio":
        if getattr(answer, "audio_name", None):
            if answer.needs_review and not answer.reviewed:
                return "Есть запись. Балл ставит ведущий."
            return "Запись уже проверена."
        if answer.needs_review and not answer.reviewed:
            return "Балл за этот ответ ставит ведущий."
        return "Записи нет, 0."
    return "Баллы по выбранным вариантам."

from __future__ import annotations

import json
import random
import shutil
import uuid
from pathlib import Path

from app.scoring import fold
from app.stage import planned_duration
from app.storage import media_dir, session_media_dir


def load_snapshot(conduct) -> dict:
    try:
        data = json.loads(conduct.snapshot_json or "{}")
    except json.JSONDecodeError:
        return {"sections": []}
    data.setdefault("sections", [])
    return data


def bonus_map(conduct) -> dict:
    try:
        raw = json.loads(conduct.bonus_json or "{}")
    except json.JSONDecodeError:
        return {}
    if not isinstance(raw, dict):
        return {}
    return raw


def choice_orders(attempt) -> dict:
    if attempt is None:
        return {}
    try:
        raw = json.loads(attempt.choice_order_json or "{}")
    except json.JSONDecodeError:
        return {}
    return raw if isinstance(raw, dict) else {}


def selected_ids(answer) -> list[int]:
    if answer is None:
        return []
    try:
        raw = json.loads(answer.selected_json or "[]")
    except json.JSONDecodeError:
        return []
    return [int(item) for item in raw]


def iter_questions(snapshot: dict):
    for index, section in enumerate(snapshot.get("sections") or []):
        for question in section.get("questions") or []:
            yield index, section, question


def find_question(snapshot: dict, question_id: int):
    for index, section in enumerate(snapshot.get("sections") or []):
        for question in section.get("questions") or []:
            if int(question["id"]) == int(question_id):
                return index, section, question
    return None, None, None


def question_ids(snapshot: dict) -> set[int]:
    return {int(question["id"]) for _, _, question in iter_questions(snapshot)}


def build_orders(snapshot: dict) -> dict:
    rng = random.SystemRandom()
    orders = {}
    for _, _, question in iter_questions(snapshot):
        if question.get("answer_kind") in {"single", "multi"}:
            ids = [int(choice["id"]) for choice in question.get("choices") or []]
            rng.shuffle(ids)
            orders[str(question["id"])] = ids
    return orders


def ordered_choices(question: dict, order_ids: list[int] | None) -> list[dict]:
    choices = list(question.get("choices") or [])
    if not order_ids:
        return choices
    by_id = {int(choice["id"]): choice for choice in choices}
    ordered = [by_id[item] for item in order_ids if item in by_id]
    tail = [choice for choice in choices if int(choice["id"]) not in set(order_ids)]
    return ordered + tail


def client_question(question: dict, order_ids: list[int] | None = None) -> dict:
    return {
        "id": int(question["id"]),
        "prompt": question.get("prompt") or "",
        "answer_kind": question.get("answer_kind"),
        "audio_limit_sec": int(question.get("audio_limit_sec") or 60),
        "media": [
            {
                "kind": item.get("kind"),
                "file": item.get("file"),
                "mime": item.get("mime") or "",
                "name": item.get("name") or "",
            }
            for item in question.get("media") or []
        ],
        "choices": [
            {"id": int(choice["id"]), "text": choice.get("text") or ""}
            for choice in ordered_choices(question, order_ids)
        ],
    }


def build_snapshot(quiz, conduct_id: int) -> dict:
    folder = session_media_dir(conduct_id)
    sections = []
    for section in sorted(quiz.sections, key=lambda item: (item.position, item.id)):
        questions = []
        for question in sorted(section.questions, key=lambda item: (item.position, item.id)):
            media = []
            for item in question.media:
                source = media_dir() / item.stored_name
                if not source.is_file():
                    continue
                ext = Path(item.stored_name).suffix.lower().lstrip(".") or "bin"
                name = f"{uuid.uuid4().hex}.{ext}"
                shutil.copy2(source, folder / name)
                media.append(
                    {
                        "kind": item.kind,
                        "file": name,
                        "mime": item.mime,
                        "name": item.original_name,
                    }
                )
            questions.append(
                {
                    "id": question.id,
                    "prompt": question.prompt,
                    "answer_kind": question.answer_kind,
                    "audio_limit_sec": question.audio_limit_sec,
                    "audio_max_points": question.audio_max_points,
                    "prep_sec": question.prep_sec,
                    "answer_sec": question.answer_sec,
                    "play_with_record": bool(question.play_with_record),
                    "media_sec": question.media_sec,
                    "media": media,
                    "choices": [
                        {"id": choice.id, "text": choice.text, "points": choice.points}
                        for choice in sorted(question.choices, key=lambda item: (item.position, item.id))
                    ],
                    "accepted": [
                        {"text": item.text, "points": item.points}
                        for item in question.accepted
                        if fold(item.text)
                    ],
                }
            )
        block = {
            "id": section.id,
            "title": section.title,
            "flow": section.flow or "together",
            "duration_sec": section.duration_sec,
            "questions": questions,
        }
        planned = planned_duration(block)
        if planned:
            block["duration_sec"] = planned
        sections.append(block)
    return {
        "title": quiz.title,
        "description": quiz.description,
        "team_limit": quiz.team_limit,
        "exam_limit_sec": quiz.exam_limit_sec or 0,
        "sections": sections,
    }


def snapshot_has_questions(snapshot: dict) -> bool:
    return any(section.get("questions") for section in snapshot.get("sections") or [])


def given_text(question: dict, answer) -> str:
    if answer is None:
        return "—"
    kind = question.get("answer_kind")
    if kind == "text":
        return (answer.text_value or "").strip() or "—"
    if kind == "audio":
        if answer.audio_name:
            return "Запись голоса"
        note = (answer.text_value or "").strip()
        return note or "—"
    picked = set(selected_ids(answer))
    texts = [choice.get("text") or "" for choice in question.get("choices") or [] if int(choice["id"]) in picked]
    return ", ".join(texts) if texts else "—"

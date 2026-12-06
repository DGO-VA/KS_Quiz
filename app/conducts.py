from __future__ import annotations

import json

from app.clock import locate, writable_question_ids
from app.scoring import score_question
from app.snapshot import (
    bonus_map,
    build_orders,
    client_question,
    find_question,
    load_snapshot,
    ordered_choices,
    selected_ids,
)
from app.timeutil import as_utc, now_utc


def conduct_clock(conduct, attempt=None, now=None):
    now = as_utc(now or now_utc())
    snapshot = load_snapshot(conduct)
    if conduct.mode == "free":
        started = attempt.started_at if attempt is not None else None
    else:
        started = conduct.started_at
    return locate(snapshot, started, now, bonus_map(conduct))


def open_question_ids(conduct, attempt, now=None) -> set[int]:
    if conduct.mode == "free":
        started = attempt.started_at if attempt is not None else None
    else:
        started = conduct.started_at
    return writable_question_ids(load_snapshot(conduct), started, now or now_utc(), bonus_map(conduct))


def public_phase(conduct, attempt, now=None) -> dict:
    now = as_utc(now or now_utc())
    snapshot = load_snapshot(conduct)
    if attempt is not None and attempt.status == "submitted":
        return {"phase": "submitted", "snapshot": snapshot, "clock": None}
    if conduct.status in {"closed", "archived"}:
        return {"phase": "closed", "snapshot": snapshot, "clock": None}
    if conduct.status != "live":
        return {"phase": "wait", "snapshot": snapshot, "clock": None}
    if conduct.mode == "paper":
        return {"phase": "paper", "snapshot": snapshot, "clock": conduct_clock(conduct, None, now)}
    if conduct.mode == "free" and (attempt is None or attempt.started_at is None):
        return {"phase": "ready", "snapshot": snapshot, "clock": None}
    if conduct.mode != "free" and conduct.started_at is None:
        return {"phase": "wait", "snapshot": snapshot, "clock": None}
    clock = conduct_clock(conduct, attempt, now)
    if clock["phase"] == "done":
        return {"phase": "overtime", "snapshot": snapshot, "clock": clock}
    return {"phase": "section", "snapshot": snapshot, "clock": clock}


def play_questions(conduct, attempt, clock) -> list[dict]:
    if not clock or not clock.get("section"):
        return []
    orders = {}
    if attempt is not None:
        try:
            orders = json.loads(attempt.choice_order_json or "{}")
        except json.JSONDecodeError:
            orders = {}
    visible = {int(item) for item in clock.get("visible_ids") or []}
    result = []
    for question in clock["section"].get("questions") or []:
        if visible and int(question["id"]) not in visible:
            continue
        order = orders.get(str(question["id"]))
        result.append(client_question(question, order))
    return result


def projector_view(conduct, now=None) -> dict:
    now = as_utc(now or now_utc())
    snapshot = load_snapshot(conduct)
    sections = snapshot.get("sections") or []
    closed = conduct.status in {"closed", "archived"}
    if conduct.status != "live" or not sections:
        return {
            "phase": "closed" if closed else "wait",
            "title": conduct.title,
            "description": snapshot.get("description") or "",
            "section": None,
            "section_index": None,
            "section_count": len(sections),
            "remaining": None,
            "deadline": None,
            "server_now": now,
            "questions": [],
            "show_choices": conduct.mode == "paper",
        }
    if conduct.mode == "free":
        index = max(0, min(conduct.projector_section, len(sections) - 1))
        section = sections[index]
        clock = {"phase": "section", "remaining": None, "deadline": None, "section_index": index}
    else:
        if conduct.started_at is None:
            return {
                "phase": "wait",
                "title": conduct.title,
                "description": snapshot.get("description") or "",
                "section": None,
                "section_index": None,
                "section_count": len(sections),
                "remaining": None,
                "deadline": None,
                "server_now": now,
                "questions": [],
                "show_choices": True,
            }
        clock = locate(snapshot, conduct.started_at, now, bonus_map(conduct))
        section = clock.get("section")
        index = clock.get("section_index")
    questions = []
    if section:
        focus = conduct.focus_question_id
        source = section.get("questions") or []
        if focus:
            focused = [item for item in source if int(item["id"]) == int(focus)]
            source = focused or source
        for question in source:
            item = client_question(question)
            if conduct.mode != "paper":
                item["choices"] = []
            questions.append(item)
    phase = clock["phase"] if conduct.mode != "free" else "section"
    if conduct.mode != "free" and clock["phase"] == "done":
        questions = []
        section = None
    return {
        "phase": phase,
        "title": conduct.title,
        "description": snapshot.get("description") or "",
        "section": section,
        "section_index": index,
        "section_count": len(sections),
        "remaining": clock.get("remaining"),
        "deadline": clock.get("deadline"),
        "server_now": now,
        "questions": questions,
        "show_choices": conduct.mode == "paper",
        "focus_question_id": conduct.focus_question_id,
    }


def apply_payload(
    answer,
    question: dict,
    *,
    text: str | None = None,
    selected: list[int] | None = None,
    audio_changed: bool = False,
    force_review: bool = False,
) -> bool:
    kind = question.get("answer_kind")
    valid_ids = {int(choice["id"]) for choice in question.get("choices") or []}
    if selected is None:
        chosen = selected_ids(answer)
    else:
        chosen = [int(item) for item in selected if int(item) in valid_ids]
    if kind == "single":
        chosen = chosen[:1]
    if kind not in {"single", "multi"}:
        chosen = []
    if text is None:
        text = answer.text_value or ""
    if kind in {"single", "multi"}:
        text = ""
    changed = (answer.text_value or "") != text or selected_ids(answer) != chosen or audio_changed
    answer.text_value = text
    answer.selected_json = json.dumps(chosen)
    auto, needs = score_question(
        question,
        text=answer.text_value or "",
        selected=chosen,
        has_audio=bool(answer.audio_name),
    )
    if force_review:
        auto, needs = None, True
    answer.auto_points = auto
    answer.needs_review = needs
    if changed:
        answer.manual_points = None
        answer.reviewed = False
    return changed


def fresh_orders(snapshot: dict) -> str:
    return json.dumps(build_orders(snapshot))


def released_files(conduct, now=None) -> set[str]:
    """Имена файлов разделов, которые уже начались. Будущие разделы не отдаём."""
    now = as_utc(now or now_utc())
    snapshot = load_snapshot(conduct)
    if conduct.mode == "free":
        sections = snapshot.get("sections") or []
        if conduct.status != "live" or not sections:
            return set()
        index = max(0, min(conduct.projector_section, len(sections) - 1))
        return _files_of(sections[index])
    if conduct.started_at is None or conduct.status != "live":
        return set()
    clock = locate(snapshot, conduct.started_at, now, bonus_map(conduct))
    section = clock.get("section")
    if not section:
        return set()
    return _files_of(section)


def _files_of(section: dict) -> set[str]:
    names = set()
    for question in section.get("questions") or []:
        for media in question.get("media") or []:
            if media.get("file"):
                names.add(media["file"])
    return names


def media_mime(snapshot: dict, filename: str) -> str | None:
    for _, _, question in (
        (index, section, question)
        for index, section in enumerate(snapshot.get("sections") or [])
        for question in section.get("questions") or []
    ):
        for media in question.get("media") or []:
            if media.get("file") == filename:
                return media.get("mime")
    return None


def question_for_team(snapshot, attempt, question_id: int) -> dict | None:
    _, _, question = find_question(snapshot, question_id)
    if question is None:
        return None
    orders = {}
    try:
        orders = json.loads(attempt.choice_order_json or "{}")
    except json.JSONDecodeError:
        orders = {}
    public = client_question(question, orders.get(str(question["id"])))
    public["_full"] = question
    return public


def ordered_for_attempt(question: dict, attempt) -> list[dict]:
    orders = {}
    try:
        orders = json.loads(attempt.choice_order_json or "{}")
    except json.JSONDecodeError:
        orders = {}
    return ordered_choices(question, orders.get(str(question["id"])))

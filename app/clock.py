from __future__ import annotations

from datetime import datetime, timedelta

from app.stage import flow_of, stage_at
from app.timeutil import as_utc, now_utc

GRACE = timedelta(seconds=3)


def windows(snapshot: dict, started_at: datetime, bonus: dict | None = None) -> list[dict]:
    extra_map = {str(key): int(value) for key, value in (bonus or {}).items()}
    cursor = as_utc(started_at)
    result = []
    for index, section in enumerate(snapshot.get("sections") or []):
        extra = max(0, extra_map.get(str(section["id"]), 0))
        duration = max(1, int(section["duration_sec"]) + extra)
        end = cursor + timedelta(seconds=duration)
        result.append({"index": index, "section": section, "start": cursor, "end": end})
        cursor = end
    return result


def exam_deadline(snapshot: dict, started_at: datetime | None, bonus: dict | None = None):
    raw = int(snapshot.get("exam_limit_sec") or 0)
    if raw <= 0 or started_at is None:
        return None
    extra = max(0, int((bonus or {}).get("exam") or 0))
    return as_utc(started_at) + timedelta(seconds=raw + extra)


def locate(snapshot: dict, started_at: datetime | None, now: datetime | None = None, bonus: dict | None = None) -> dict:
    now = as_utc(now or now_utc())
    sections = snapshot.get("sections") or []
    base = {
        "phase": "wait",
        "section": None,
        "section_index": None,
        "section_count": len(sections),
        "remaining": None,
        "deadline": None,
        "server_now": now,
        "mark": "",
        "flow": "",
        "beat_kind": "",
        "visible_ids": [],
        "record_ids": [],
        "play_audio": False,
    }
    whole = exam_deadline(snapshot, started_at, bonus)
    if whole is not None:
        base["exam_deadline"] = whole
        base["exam_remaining"] = max(0, int((whole - now).total_seconds() + 0.999))
    if started_at is None:
        return base
    slots = windows(snapshot, started_at, bonus)
    if not slots:
        base["phase"] = "done"
        base["remaining"] = 0
        return base
    if now < slots[0]["start"]:
        return base

    def paint(slot: dict, *, at_end: bool = False) -> dict:
        stage = stage_at(slot["section"], max(0, (now - slot["start"]).total_seconds()))
        if at_end or flow_of(slot["section"]) in {"together", "board"}:
            deadline = slot["end"]
        else:
            beat_end = slot["start"] + timedelta(seconds=float(stage["offset"]) + int(stage["seconds"]))
            deadline = min(slot["end"], beat_end)
        remaining = 0 if at_end else max(0, int((deadline - now).total_seconds() + 0.999))
        return {
            **base,
            "phase": "section",
            "section": slot["section"],
            "section_index": slot["index"],
            "remaining": remaining,
            "deadline": deadline,
            "mark": stage["mark"],
            "flow": stage["flow"],
            "beat_kind": stage["kind"],
            "visible_ids": stage["visible_ids"],
            "record_ids": stage["record_ids"],
            "play_audio": stage["play_audio"],
        }

    found = None
    for slot in slots:
        if slot["start"] <= now < slot["end"]:
            found = paint(slot)
            break
    if found is None:
        last = slots[-1]
        if last["end"] <= now < last["end"] + GRACE:
            found = paint(last, at_end=True)
        else:
            base["phase"] = "done"
            base["remaining"] = 0
            base["deadline"] = last["end"]
            found = base
    if whole is not None and now >= whole and found.get("phase") == "section":
        found = {
            **found,
            "phase": "done",
            "section": None,
            "section_index": None,
            "remaining": 0,
            "deadline": whole,
            "mark": "exam",
            "visible_ids": [],
            "record_ids": [],
            "play_audio": False,
        }
    return found


def writable_question_ids(snapshot: dict, started_at: datetime | None, now: datetime | None = None, bonus: dict | None = None) -> set[int]:
    if started_at is None:
        return set()
    now = as_utc(now or now_utc())
    whole = exam_deadline(snapshot, started_at, bonus)
    if whole is not None and now >= whole:
        return set()
    allowed: set[int] = set()
    for slot in windows(snapshot, started_at, bonus):
        if now < slot["start"] or now >= slot["end"] + GRACE:
            continue
        section = slot["section"]
        flow = flow_of(section)
        if flow in {"together", "board"}:
            for question in section.get("questions") or []:
                allowed.add(int(question["id"]))
            continue
        if now >= slot["end"]:
            moment = max(0, (slot["end"] - slot["start"]).total_seconds() - 0.01)
        else:
            moment = (now - slot["start"]).total_seconds()
        stage = stage_at(section, moment)
        earlier = stage_at(section, max(0, moment - GRACE.total_seconds()))
        if flow == "speak":
            allowed.update(stage["record_ids"])
            allowed.update(earlier["record_ids"])
        else:
            allowed.update(stage["visible_ids"])
            allowed.update(earlier["visible_ids"])
    return allowed

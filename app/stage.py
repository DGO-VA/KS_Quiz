"""Как внутри раздела сменяются аудио, подготовка и запись."""

from __future__ import annotations

FLOWS = ("together", "listen", "board", "speak")


def flow_of(section: dict) -> str:
    value = section.get("flow") or "together"
    return value if value in FLOWS else "together"


def has_audio(question: dict) -> bool:
    return any(item.get("kind") == "audio" for item in question.get("media") or [])


def listen_clips(section: dict) -> list[dict]:
    questions = list(section.get("questions") or [])
    clips = []
    index = 0
    while index < len(questions):
        question = questions[index]
        measured = int(question.get("media_sec") or 0)
        if has_audio(question) and measured > 0:
            group = [question]
            index += 1
            while index < len(questions):
                nxt = questions[index]
                if has_audio(nxt):
                    break
                group.append(nxt)
                index += 1
            clips.append(
                {
                    "questions": group,
                    "seconds": measured,
                    "measured": True,
                    "audio_id": int(question["id"]),
                }
            )
            continue
        index += 1
    if not clips:
        return [
            {
                "questions": questions,
                "seconds": max(1, int(section.get("duration_sec") or 60)),
                "measured": False,
                "audio_id": None,
            }
        ]
    placed = {int(question["id"]) for clip in clips for question in clip["questions"]}
    orphans = [question for question in questions if int(question["id"]) not in placed]
    if orphans:
        clips[0]["questions"] = orphans + clips[0]["questions"]
    return clips


def speak_phases(section: dict) -> list[dict]:
    phases = []
    for question in section.get("questions") or []:
        prep = max(0, int(question.get("prep_sec") or 0))
        simultaneous = bool(question.get("play_with_record"))
        if simultaneous:
            seconds = int(question.get("media_sec") or 0) or max(1, int(question.get("answer_sec") or 60))
        else:
            seconds = max(1, int(question.get("answer_sec") or question.get("audio_limit_sec") or 60))
        if prep:
            phases.append({"question": question, "kind": "prep", "seconds": prep, "play_audio": False})
        phases.append(
            {
                "question": question,
                "kind": "record",
                "seconds": seconds,
                "play_audio": simultaneous and has_audio(question),
            }
        )
    return phases


def planned_duration(section: dict) -> int | None:
    flow = flow_of(section)
    if flow == "listen":
        clips = listen_clips(section)
        if not clips or not clips[0].get("measured"):
            return None
        return max(1, sum(int(item["seconds"]) for item in clips))
    if flow == "speak":
        phases = speak_phases(section)
        if not phases:
            return None
        return max(1, sum(int(item["seconds"]) for item in phases))
    return None


def _pick(items: list[dict], elapsed: float) -> tuple[dict, float]:
    cursor = 0.0
    chosen = items[0]
    offset = 0.0
    for item in items:
        seconds = int(item["seconds"])
        if elapsed < cursor + seconds or item is items[-1]:
            return item, cursor
        cursor += seconds
        chosen = item
        offset = cursor
    return chosen, offset


def stage_at(section: dict, elapsed: float) -> dict:
    flow = flow_of(section)
    questions = list(section.get("questions") or [])
    ids = [int(question["id"]) for question in questions]
    duration = max(1, int(section.get("duration_sec") or 1))
    elapsed = max(0.0, float(elapsed))
    if flow == "listen" and questions:
        clip, offset = _pick(listen_clips(section), elapsed)
        visible = [int(question["id"]) for question in clip["questions"]]
        return {
            "flow": flow,
            "kind": "listen",
            "mark": f"s{section.get('id')}:listen:{clip.get('audio_id') or 0}",
            "offset": offset,
            "seconds": int(clip["seconds"]),
            "visible_ids": visible,
            "record_ids": [],
            "play_audio": clip.get("audio_id") is not None,
        }
    if flow == "speak":
        phases = speak_phases(section)
        if phases:
            phase, offset = _pick(phases, elapsed)
            question_id = int(phase["question"]["id"])
            return {
                "flow": flow,
                "kind": phase["kind"],
                "mark": f"s{section.get('id')}:speak:{question_id}:{phase['kind']}",
                "offset": offset,
                "seconds": int(phase["seconds"]),
                "visible_ids": [question_id],
                "record_ids": [question_id] if phase["kind"] == "record" else [],
                "play_audio": bool(phase["play_audio"]),
            }
    return {
        "flow": flow,
        "kind": flow,
        "mark": f"s{section.get('id')}:{flow}",
        "offset": 0,
        "seconds": duration,
        "visible_ids": ids,
        "record_ids": [int(question["id"]) for question in questions if question.get("answer_kind") == "audio"],
        "play_audio": False,
    }

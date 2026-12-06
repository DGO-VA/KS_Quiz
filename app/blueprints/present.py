from __future__ import annotations

from flask import Blueprint, abort, jsonify, render_template, url_for
from sqlalchemy import select

from app.conducts import media_mime, projector_view, released_files
from app.extensions import db
from app.models import Conduct
from app.snapshot import load_snapshot
from app.storage import send_named, session_media_dir
from app.timeutil import now_utc

bp = Blueprint("present", __name__)


def _conduct(token: str) -> Conduct:
    conduct = db.session.scalar(select(Conduct).where(Conduct.present_token == token))
    if conduct is None:
        abort(404)
    return conduct


def _iso(value) -> str:
    if value is None:
        return ""
    return value.isoformat()


@bp.get("/p/<token>")
def screen(token):
    conduct = _conduct(token)
    return render_template("present.html", conduct=conduct, token=token)


@bp.get("/p/<token>/state")
def state(token):
    conduct = _conduct(token)
    view = projector_view(conduct)
    section = view.get("section")
    questions = []
    for question in view.get("questions") or []:
        media = []
        for item in question.get("media") or []:
            media.append(
                {
                    "kind": item.get("kind"),
                    "name": item.get("name") or "",
                    "url": url_for("present.media", token=token, filename=item.get("file")),
                }
            )
        questions.append(
            {
                "id": question["id"],
                "prompt": question.get("prompt") or "",
                "choices": question.get("choices") or [],
                "media": media,
            }
        )
    return jsonify(
        phase=view["phase"],
        title=view["title"],
        description=view.get("description") or "",
        section_title="" if section is None else (section.get("title") or ""),
        section_id="" if section is None else str(section.get("id")),
        section_index=view.get("section_index"),
        section_count=view.get("section_count") or 0,
        remaining=view.get("remaining"),
        deadline=_iso(view.get("deadline")),
        server_now=now_utc().isoformat(),
        show_choices=bool(view.get("show_choices")),
        focus_question_id=view.get("focus_question_id"),
        questions=questions,
    )


@bp.get("/p/<token>/media/<filename>")
def media(token, filename):
    conduct = _conduct(token)
    if filename not in released_files(conduct):
        abort(404)
    mime = media_mime(load_snapshot(conduct), filename)
    response = send_named(session_media_dir(conduct.id), filename, mime)
    response.headers["Cache-Control"] = "private, max-age=3600"
    return response

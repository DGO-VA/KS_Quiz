from __future__ import annotations

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.conducts import apply_payload, fresh_orders, open_question_ids, play_questions, public_phase
from app.extensions import db
from app.forms import FormError, clean_text
from app.models import Answer, Attempt, Conduct
from app.scoring import fold
from app.security import hash_token, new_rejoin_code, new_token
from app.snapshot import find_question, load_snapshot, selected_ids
from app.storage import answers_dir, delete_named, kind_of, send_named, sniff, store_bytes
from app.timeutil import now_utc

bp = Blueprint("play", __name__)


def _conduct(token: str) -> Conduct:
    conduct = db.session.scalar(select(Conduct).where(Conduct.public_token == token))
    if conduct is None or conduct.status == "archived":
        abort(404)
    return conduct


def _attempt(conduct: Conduct) -> Attempt | None:
    raw = request.cookies.get("attempt")
    if not raw:
        return None
    return db.session.scalar(
        select(Attempt).where(Attempt.conduct_id == conduct.id, Attempt.token_hash == hash_token(raw))
    )


def _remember(response, token: str, raw: str):
    response.set_cookie(
        "attempt",
        raw,
        max_age=14 * 24 * 3600,
        httponly=True,
        samesite="Lax",
        secure=current_app.config["SESSION_COOKIE_SECURE"],
        path=f"/q/{token}",
    )
    return response


def _forget(response, token: str):
    response.delete_cookie("attempt", path=f"/q/{token}")
    return response


def _json():
    return request.headers.get("X-Requested-With") == "fetch"


def _fail(message: str, code: int = 403):
    if _json():
        return jsonify(ok=False, error=message), code
    flash(message, "error")
    return None


def _join(conduct: Conduct, team_name: str, code: str) -> tuple[Attempt, str]:
    name = clean_text(team_name, 60, "Название команды")
    key = fold(name)
    if not key:
        raise FormError("Введите название команды.")
    existing = db.session.scalar(select(Attempt).where(Attempt.conduct_id == conduct.id, Attempt.team_key == key))
    if existing is not None:
        if not code.strip():
            raise FormError("Такая команда уже есть. Если это вы, введите код возврата.")
        if code.strip().upper() != existing.rejoin_code:
            raise FormError("Код не подошёл.")
        raw = new_token()
        existing.token_hash = hash_token(raw)
        db.session.commit()
        return existing, raw
    if conduct.status not in {"draft", "live"}:
        raise FormError("Приём команд закрыт.")
    count = db.session.scalar(select(func.count(Attempt.id)).where(Attempt.conduct_id == conduct.id)) or 0
    if count >= conduct.team_limit:
        raise FormError(f"На это проведение уже зарегистрировано максимум команд ({conduct.team_limit}).")
    raw = new_token()
    attempt = Attempt(
        conduct=conduct,
        team_name=name,
        team_key=key,
        rejoin_code=new_rejoin_code(),
        token_hash=hash_token(raw),
        choice_order_json=fresh_orders(load_snapshot(conduct)),
        status="in_progress",
    )
    db.session.add(attempt)
    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise FormError("Такая команда уже есть. Если это вы, введите код возврата.") from exc
    return attempt, raw


def _read(question: dict, form) -> tuple[str, list[int]]:
    key = f"q-{question['id']}"
    kind = question.get("answer_kind")
    if kind == "text":
        return (form.get(key) or "")[:5000], []
    if kind == "single":
        raw = form.get(key)
        return "", [int(raw)] if raw and str(raw).isdigit() else []
    if kind == "multi":
        return "", [int(item) for item in form.getlist(key) if str(item).isdigit()]
    return "", []


def _save_open(conduct: Conduct, attempt: Attempt) -> None:
    if attempt.status == "submitted" or conduct.status != "live":
        return
    allowed = open_question_ids(conduct, attempt)
    snapshot = load_snapshot(conduct)
    existing = {item.question_id: item for item in attempt.answers}
    for question_id in allowed:
        _, _, question = find_question(snapshot, question_id)
        if question is None or question.get("answer_kind") == "audio":
            continue
        text, selected = _read(question, request.form)
        row = existing.get(question_id)
        if row is None:
            row = Answer(attempt=attempt, question_id=question_id)
            db.session.add(row)
            existing[question_id] = row
        apply_payload(row, question, text=text, selected=selected)


@bp.route("/q/<token>", methods=["GET", "POST"])
def entry(token):
    conduct = _conduct(token)
    if request.method == "POST":
        action = request.form.get("action") or "join"
        if action == "leave":
            return _forget(redirect(url_for("play.entry", token=token)), token)
        if action == "join":
            if conduct.mode == "paper":
                flash("Этот запуск бумажный: команда смотрит на проектор, бланк заполняет ведущий.", "error")
                return redirect(url_for("play.entry", token=token))
            try:
                attempt, raw = _join(conduct, request.form.get("team_name") or "", request.form.get("rejoin_code") or "")
            except FormError as exc:
                flash(str(exc), "error")
                return redirect(url_for("play.entry", token=token))
            return _remember(redirect(url_for("play.entry", token=token)), token, raw)
        attempt = _attempt(conduct)
        if attempt is None:
            return _fail("Сначала введите команду.") or redirect(url_for("play.entry", token=token))
        if action == "start":
            if conduct.mode != "free" or conduct.status != "live" or attempt.status == "submitted":
                return _fail("Старт сейчас недоступен.") or redirect(url_for("play.entry", token=token))
            if attempt.started_at is None:
                attempt.started_at = now_utc()
                db.session.commit()
            return redirect(url_for("play.entry", token=token))
        if action in {"save", "finish"}:
            if attempt.status == "submitted":
                return _fail("Бланк уже сдан.") or redirect(url_for("play.entry", token=token))
            if conduct.status != "live":
                return _fail("Приём ещё не открыт или уже закрыт.") or redirect(url_for("play.entry", token=token))
            phase = public_phase(conduct, attempt)
            if action == "finish" and phase["phase"] not in {"section", "overtime"}:
                return _fail("Сдать бланк можно после старта.") or redirect(url_for("play.entry", token=token))
            if phase["phase"] == "section":
                _save_open(conduct, attempt)
            if action == "finish":
                attempt.status = "submitted"
                attempt.submitted_at = now_utc()
            db.session.commit()
            if _json():
                if action == "finish":
                    return jsonify(ok=True, next=url_for("play.entry", token=token))
                return jsonify(ok=True)
            if action == "save":
                flash("Ответы сохранены.", "ok")
            return redirect(url_for("play.entry", token=token))
        abort(400)

    attempt = _attempt(conduct)
    phase = public_phase(conduct, attempt)
    clock = phase.get("clock") or {}
    section = clock.get("section")
    questions = play_questions(conduct, attempt, clock) if phase["phase"] == "section" else []
    saved = {item.question_id: item for item in attempt.answers} if attempt else {}
    saved_map = {}
    for question in questions:
        answer = saved.get(question["id"])
        saved_map[question["id"]] = {
            "text": (answer.text_value if answer else "") or "",
            "selected": set(selected_ids(answer)),
            "audio": bool(answer and answer.audio_name),
        }
    deadline = clock.get("deadline")
    exam_deadline = clock.get("exam_deadline")
    return render_template(
        "play.html",
        conduct=conduct,
        attempt=attempt,
        phase=phase["phase"],
        questions=questions,
        saved_map=saved_map,
        section=section,
        section_index=clock.get("section_index"),
        section_count=len(load_snapshot(conduct).get("sections") or []),
        deadline_iso=deadline.isoformat() if deadline else "",
        exam_deadline_iso=exam_deadline.isoformat() if exam_deadline else "",
        server_now_iso=now_utc().isoformat(),
        token=token,
        flow=clock.get("flow") or "together",
        mark=clock.get("mark") or "",
        beat_kind=clock.get("beat_kind") or "",
        play_audio=bool(clock.get("play_audio")),
        remaining=clock.get("remaining") or 0,
    )


@bp.get("/q/<token>/state")
def state(token):
    conduct = _conduct(token)
    attempt = _attempt(conduct)
    phase = public_phase(conduct, attempt)
    clock = phase.get("clock") or {}
    section = clock.get("section")
    deadline = clock.get("deadline")
    exam_deadline = clock.get("exam_deadline")
    return jsonify(
        phase=phase["phase"],
        section_id="" if section is None else str(section.get("id")),
        deadline="" if deadline is None else deadline.isoformat(),
        exam_deadline="" if exam_deadline is None else exam_deadline.isoformat(),
        server_now=now_utc().isoformat(),
        remaining=clock.get("remaining"),
        mark=clock.get("mark") or "",
    )


@bp.post("/q/<token>/audio/<int:question_id>")
def audio(token, question_id):
    conduct = _conduct(token)
    attempt = _attempt(conduct)
    if attempt is None:
        return jsonify(ok=False, error="Сначала войдите командой."), 403
    if attempt.status == "submitted" or conduct.status != "live":
        return jsonify(ok=False, error="Запись уже не принимается."), 403
    if question_id not in open_question_ids(conduct, attempt):
        return jsonify(ok=False, error="Этот раздел уже закрыт."), 403
    _, _, question = find_question(load_snapshot(conduct), question_id)
    if question is None or question.get("answer_kind") != "audio":
        abort(404)
    upload = request.files.get("audio")
    if upload is None:
        return jsonify(ok=False, error="Файл записи не пришёл."), 400
    data = upload.read()
    limit = int(question.get("audio_limit_sec") or 60)
    ceiling = min(8_000_000, max(400_000, limit * 80_000))
    if len(data) > ceiling:
        return jsonify(ok=False, error="Запись длиннее лимита, который задал ведущий."), 400
    mime = sniff(data, upload.mimetype or "")
    if kind_of(mime or "") != "audio":
        return jsonify(ok=False, error="Нужен аудиофайл."), 400
    row = next((item for item in attempt.answers if item.question_id == question_id), None)
    if row is None:
        row = Answer(attempt=attempt, question_id=question_id)
        db.session.add(row)
    if row.audio_name:
        delete_named(answers_dir(), row.audio_name)
    row.audio_name = store_bytes(answers_dir(), data, mime)
    apply_payload(row, question, audio_changed=True)
    db.session.commit()
    return jsonify(ok=True)


@bp.post("/q/<token>/audio/<int:question_id>/delete")
def audio_delete(token, question_id):
    conduct = _conduct(token)
    attempt = _attempt(conduct)
    if attempt is None or attempt.status == "submitted" or conduct.status != "live":
        return jsonify(ok=False, error="Удалить запись уже нельзя."), 403
    if question_id not in open_question_ids(conduct, attempt):
        return jsonify(ok=False, error="Этот раздел уже закрыт."), 403
    _, _, question = find_question(load_snapshot(conduct), question_id)
    if question is None:
        abort(404)
    row = next((item for item in attempt.answers if item.question_id == question_id), None)
    if row and row.audio_name:
        delete_named(answers_dir(), row.audio_name)
        row.audio_name = None
        apply_payload(row, question, audio_changed=True)
        db.session.commit()
    if _json():
        return jsonify(ok=True)
    return redirect(url_for("play.entry", token=token))


@bp.get("/q/<token>/answer-audio/<int:question_id>")
def answer_audio(token, question_id):
    conduct = _conduct(token)
    attempt = _attempt(conduct)
    if attempt is None or question_id not in open_question_ids(conduct, attempt):
        abort(404)
    row = next((item for item in attempt.answers if item.question_id == question_id and item.audio_name), None)
    if row is None:
        abort(404)
    return send_named(answers_dir(), row.audio_name)


@bp.get("/q/<token>/media/<filename>")
def media(token, filename):
    conduct = _conduct(token)
    attempt = _attempt(conduct)
    if attempt is None:
        abort(404)
    snapshot = load_snapshot(conduct)
    allowed = open_question_ids(conduct, attempt)
    mime = None
    for question_id in allowed:
        _, _, question = find_question(snapshot, question_id)
        if question is None:
            continue
        for item in question.get("media") or []:
            if item.get("file") == filename:
                mime = item.get("mime")
    if mime is None:
        abort(404)
    response = send_named(session_media_dir_for(conduct), filename, mime)
    response.headers["Cache-Control"] = "private, max-age=3600"
    return response


def session_media_dir_for(conduct: Conduct):
    from app.storage import session_media_dir

    return session_media_dir(conduct.id)

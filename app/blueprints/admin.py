from __future__ import annotations

import base64
import csv
import io
import json
import shutil

from flask import Blueprint, Response, abort, flash, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.clock import locate
from app.conducts import apply_payload, conduct_clock, fresh_orders
from app.extensions import db
from app.forms import (
    FormError,
    clean_text,
    draft_from_form,
    draft_from_question,
    empty_draft,
    parse_minutes,
    parse_points,
    parse_span,
    parse_team_limit,
    validate_question,
)
from app.exam_template import create_exam_quiz
from app.media_time import audio_seconds
from app.stage import FLOWS, planned_duration
from app.human import fmt_points, format_dt
from app.models import (
    AcceptedAnswer,
    Answer,
    Attempt,
    Choice,
    Conduct,
    Question,
    QuestionMedia,
    Quiz,
    Section,
    SheetPhoto,
)
from app.pdfblank import blanks_pdf, questions_pdf
from app.scoring import explain, fold, is_pending, points_of, question_max, tally
from app.security import clear_login_fail, login_blocked, mark_login_fail, new_rejoin_code, new_token, password_matches, safe_next
from app.snapshot import (
    bonus_map,
    build_snapshot,
    given_text,
    iter_questions,
    load_snapshot,
    selected_ids,
    snapshot_has_questions,
)
from app.storage import (
    answers_dir,
    delete_named,
    kind_of,
    media_dir,
    photos_dir,
    send_named,
    session_media_dir,
    sniff,
    store_bytes,
)
from app.timeutil import now_utc

bp = Blueprint("admin", __name__)


def _live_max(question: Question) -> float:
    return question_max(
        {
            "answer_kind": question.answer_kind,
            "audio_max_points": question.audio_max_points,
            "accepted": [{"points": item.points} for item in question.accepted],
            "choices": [{"points": item.points} for item in question.choices],
        }
    )


@bp.before_request
def guard():
    if request.endpoint == "admin.login":
        return None
    if not session.get("admin"):
        target = request.path if request.method == "GET" else url_for("admin.dashboard")
        return redirect(url_for("admin.login", next=target))
    return None


def _quiz(quiz_id: int) -> Quiz:
    quiz = db.session.get(Quiz, quiz_id)
    if quiz is None:
        abort(404)
    return quiz


def _conduct(conduct_id: int) -> Conduct:
    conduct = db.session.get(Conduct, conduct_id)
    if conduct is None:
        abort(404)
    return conduct


def _attempt(conduct: Conduct, attempt_id: int) -> Attempt:
    attempt = db.session.get(Attempt, attempt_id)
    if attempt is None or attempt.conduct_id != conduct.id:
        abort(404)
    return attempt


def _touch(quiz: Quiz) -> None:
    quiz.updated_at = now_utc()


def _move(items, item_id: int, direction: str) -> None:
    ordered = sorted(items, key=lambda item: (item.position, item.id))
    for index, item in enumerate(ordered, start=1):
        item.position = index
    current = next((index for index, item in enumerate(ordered) if item.id == item_id), None)
    if current is None:
        return
    target = current - 1 if direction == "up" else current + 1
    if target < 0 or target >= len(ordered):
        return
    ordered[current].position, ordered[target].position = ordered[target].position, ordered[current].position


def _unique_token(column) -> str:
    for _ in range(6):
        value = new_token()
        if db.session.scalar(select(Conduct.id).where(column == value)) is None:
            return value
    raise FormError("Не удалось создать ссылку. Попробуйте ещё раз.")


def _qr(url: str) -> str:
    import qrcode

    image = qrcode.make(url)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _pending(conduct: Conduct) -> int:
    return (
        db.session.scalar(
            select(func.count(Answer.id))
            .join(Attempt, Answer.attempt_id == Attempt.id)
            .where(
                Attempt.conduct_id == conduct.id,
                Answer.needs_review.is_(True),
                Answer.reviewed.is_(False),
                Answer.manual_points.is_(None),
            )
        )
        or 0
    )


def _answer_map(attempt: Attempt) -> dict[int, Answer]:
    return {item.question_id: item for item in attempt.answers}


def _scores(conduct: Conduct) -> list[dict]:
    snapshot = load_snapshot(conduct)
    rows = []
    for attempt in sorted(conduct.attempts, key=lambda item: item.team_name.casefold()):
        summary = tally(snapshot, _answer_map(attempt))
        rows.append({"attempt": attempt, "summary": summary})
    rows.sort(key=lambda item: (-item["summary"]["got"], item["attempt"].team_name.casefold()))
    return rows


def _apply_marks(form, answers: list[Answer]) -> None:
    for answer in answers:
        if form.get(f"clear-{answer.id}") == "1":
            answer.manual_points = None
            answer.reviewed = False
        else:
            raw = form.get(f"points-{answer.id}")
            if raw is not None and str(raw).strip() != "":
                answer.manual_points = parse_points(raw)
                answer.reviewed = True
        note = form.get(f"note-{answer.id}")
        if note is not None:
            answer.note = clean_text(note, 1000, "Заметка")


def _save_paper(attempt: Attempt, form) -> None:
    snapshot = load_snapshot(attempt.conduct)
    existing = _answer_map(attempt)
    for _, _, question in iter_questions(snapshot):
        row = existing.get(question["id"])
        if row is None:
            row = Answer(attempt=attempt, question_id=question["id"])
            db.session.add(row)
            existing[question["id"]] = row
        kind = question.get("answer_kind")
        if kind == "audio":
            apply_payload(
                row,
                question,
                text=(form.get(f"q-{question['id']}") or "")[:5000],
                force_review=True,
            )
        elif kind == "text":
            apply_payload(row, question, text=(form.get(f"q-{question['id']}") or "")[:5000], selected=[])
        elif kind == "single":
            raw = form.get(f"q-{question['id']}")
            selected = [int(raw)] if raw and str(raw).isdigit() else []
            apply_payload(row, question, text="", selected=selected)
        else:
            selected = [int(item) for item in form.getlist(f"q-{question['id']}") if str(item).isdigit()]
            apply_payload(row, question, text="", selected=selected)


def _rename(attempt: Attempt, raw: str) -> None:
    name = clean_text(raw, 60, "Название команды")
    key = fold(name)
    if not key:
        raise FormError("Введите название команды.")
    if key == attempt.team_key:
        attempt.team_name = name
        return
    other = db.session.scalar(
        select(Attempt.id).where(
            Attempt.conduct_id == attempt.conduct_id,
            Attempt.team_key == key,
            Attempt.id != attempt.id,
        )
    )
    if other:
        raise FormError("Такое название команды уже есть в этом проведении.")
    attempt.team_name = name
    attempt.team_key = key


def _store_photos(attempt: Attempt) -> None:
    for storage in request.files.getlist("photos"):
        if storage is None or not storage.filename:
            continue
        data = storage.read()
        if not data:
            continue
        if len(data) > 8_000_000:
            raise FormError("Фото больше 8 МБ.")
        mime = sniff(data, storage.mimetype or "")
        if kind_of(mime or "") != "image":
            raise FormError("Нужна фотография бланка: jpg, png, webp или gif.")
        name = store_bytes(photos_dir(), data, mime)
        db.session.add(SheetPhoto(attempt=attempt, stored_name=name, original_name=(storage.filename or "")[:260]))


def _add_team(conduct: Conduct, name: str, *, paper: bool) -> Attempt:
    if conduct.status == "archived":
        raise FormError("Проведение в архиве.")
    cleaned = clean_text(name, 60, "Название команды")
    key = fold(cleaned)
    if not key:
        raise FormError("Введите название команды.")
    count = db.session.scalar(select(func.count(Attempt.id)).where(Attempt.conduct_id == conduct.id)) or 0
    if count >= conduct.team_limit:
        raise FormError(f"Лимит команд уже занят: {conduct.team_limit}.")
    attempt = Attempt(
        conduct=conduct,
        team_name=cleaned,
        team_key=key,
        rejoin_code=new_rejoin_code(),
        token_hash=new_token(),
        choice_order_json=fresh_orders(load_snapshot(conduct)),
        is_paper=paper,
        status="in_progress",
        started_at=now_utc() if paper else None,
    )
    db.session.add(attempt)
    db.session.flush()
    if paper:
        for _, _, question in iter_questions(load_snapshot(conduct)):
            if question.get("answer_kind") == "audio":
                db.session.add(
                    Answer(
                        attempt=attempt,
                        question_id=question["id"],
                        needs_review=True,
                        reviewed=False,
                        auto_points=None,
                    )
                )
    return attempt


def _purge(conduct: Conduct) -> None:
    folder = session_media_dir(conduct.id)
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
    for attempt in list(conduct.attempts):
        for answer in attempt.answers:
            delete_named(answers_dir(), answer.audio_name)
        for photo in attempt.photos:
            delete_named(photos_dir(), photo.stored_name)
    db.session.delete(conduct)


def _bonus_minute(conduct: Conduct) -> None:
    if conduct.status != "live":
        raise FormError("Сначала откройте проведение.")
    snapshot = load_snapshot(conduct)
    sections = snapshot.get("sections") or []
    if not sections:
        raise FormError("В снимке нет разделов.")
    bonus = {str(key): int(value) for key, value in bonus_map(conduct).items()}
    if conduct.mode == "free":
        for section in sections:
            if (section.get("flow") or "together") in {"listen", "speak"}:
                continue
            key = str(section["id"])
            bonus[key] = min(7200, bonus.get(key, 0) + 60)
        if not any((section.get("flow") or "together") not in {"listen", "speak"} for section in sections):
            raise FormError("У аудирования и спикинга длина фиксирована, минуту добавить некуда.")
    else:
        if conduct.started_at is None:
            raise FormError("Сначала запустите таймер.")
        clock = locate(snapshot, conduct.started_at, now_utc(), bonus)
        section = clock.get("section")
        if section is None:
            raise FormError("Сейчас нет открытого раздела, минуту добавить некуда.")
        flow = section.get("flow") or "together"
        if flow in {"listen", "speak"}:
            raise FormError("Аудирование и спикинг идут по своей длине. Минуту можно добавить к письменному блоку.")
        key = str(section["id"])
        bonus[key] = min(7200, bonus.get(key, 0) + 60)
    if snapshot.get("exam_limit_sec"):
        bonus["exam"] = min(7200, int(bonus.get("exam") or 0) + 60)
    conduct.bonus_json = json.dumps(bonus)


def _save_question(quiz: Quiz, section: Section, question: Question | None) -> Question:
    incoming = any(item.filename for item in request.files.getlist("media"))
    has_media = incoming or (question is not None and len(question.media) > len(request.form.getlist("delete_media")))
    cleaned = validate_question(draft_from_form(request.form), has_media=has_media)
    if question is None:
        position = max((item.position for item in section.questions), default=0) + 1
        question = Question(section=section, position=position)
        db.session.add(question)
        db.session.flush()
    question.prompt = cleaned["prompt"]
    question.answer_kind = cleaned["answer_kind"]
    question.audio_limit_sec = cleaned["audio_limit_sec"]
    question.audio_max_points = cleaned["audio_max_points"]
    for choice in list(question.choices):
        db.session.delete(choice)
    for item in list(question.accepted):
        db.session.delete(item)
    db.session.flush()
    if cleaned["answer_kind"] in {"single", "multi"}:
        for index, item in enumerate(cleaned["choices"], start=1):
            db.session.add(Choice(question=question, position=index, text=item["text"], points=item["points"]))
    if cleaned["answer_kind"] == "text":
        for item in cleaned["accepted"]:
            db.session.add(AcceptedAnswer(question=question, text=item["text"], points=item["points"]))
    for raw in request.form.getlist("delete_media"):
        if not str(raw).isdigit():
            continue
        media = db.session.get(QuestionMedia, int(raw))
        if media is None or media.question_id != question.id:
            continue
        delete_named(media_dir(), media.stored_name)
        db.session.delete(media)
    db.session.flush()
    db.session.expire(question, ["media"])
    existing = len(question.media)
    for storage in request.files.getlist("media"):
        if storage is None or not storage.filename:
            continue
        if existing >= 6:
            raise FormError("У вопроса может быть не больше шести файлов.")
        data = storage.read()
        if len(data) > 40 * 1024 * 1024:
            raise FormError("Файл больше 40 МБ.")
        mime = sniff(data, storage.mimetype or "")
        kind = kind_of(mime or "")
        if kind is None:
            raise FormError(f"«{storage.filename}» не похож на картинку, аудио или видео.")
        if kind == "image" and len(data) > 8 * 1024 * 1024:
            raise FormError("Картинка больше 8 МБ.")
        stored = store_bytes(media_dir(), data, mime)
        db.session.add(
            QuestionMedia(
                question=question,
                kind=kind,
                stored_name=stored,
                original_name=(storage.filename or "")[:260],
                mime=mime,
            )
        )
        existing += 1
    question.prep_sec = parse_span(request.form.get("prep_sec"), 0, 600, "Подготовка")
    question.answer_sec = parse_span(request.form.get("answer_sec"), 0, 600, "Ответ")
    question.play_with_record = request.form.get("play_with_record") == "1"
    db.session.flush()
    db.session.expire(question, ["media"])
    _measure_audio(question)
    _sync_section(section)
    _touch(quiz)
    db.session.commit()
    return question


def _flow(raw: str | None) -> str:
    value = (raw or "together").strip()
    if value not in FLOWS:
        raise FormError("Выберите, как идёт раздел.")
    return value


def _measure_audio(question: Question) -> None:
    best = 0
    for media in question.media:
        if media.kind != "audio":
            continue
        best = max(best, audio_seconds(media_dir() / media.stored_name) or 0)
    question.media_sec = best
    if question.play_with_record and best:
        question.answer_sec = best
        question.audio_limit_sec = min(600, max(5, best))


def _sync_section(section: Section) -> None:
    block = {
        "id": section.id,
        "flow": section.flow or "together",
        "duration_sec": section.duration_sec,
        "questions": [
            {
                "id": question.id,
                "answer_kind": question.answer_kind,
                "prep_sec": question.prep_sec,
                "answer_sec": question.answer_sec,
                "play_with_record": bool(question.play_with_record),
                "audio_limit_sec": question.audio_limit_sec,
                "media_sec": question.media_sec,
                "media": [{"kind": media.kind} for media in question.media],
            }
            for question in section.questions
        ],
    }
    planned = planned_duration(block)
    if planned:
        section.duration_sec = planned


@bp.route("/login", methods=["GET", "POST"])
def login():
    if session.get("admin"):
        return redirect(url_for("admin.dashboard"))
    if request.method == "POST":
        if login_blocked():
            flash("Слишком много попыток. Подождите минуту.", "error")
            return render_template("login.html"), 429
        if password_matches(request.form.get("password") or ""):
            clear_login_fail()
            session.clear()
            session["admin"] = True
            session.permanent = True
            return redirect(safe_next(request.form.get("next") or request.args.get("next"), url_for("admin.dashboard")))
        mark_login_fail()
        flash("Неверный пароль.", "error")
    return render_template("login.html", next_url=request.args.get("next") or "")


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("admin.login"))


@bp.get("/")
def dashboard():
    quizzes = db.session.scalars(select(Quiz).where(Quiz.archived.is_(False)).order_by(Quiz.updated_at.desc())).all()
    return render_template("dashboard.html", quizzes=quizzes, pending_of=_pending, archived_page=False)


@bp.get("/archive")
def archive():
    quizzes = db.session.scalars(select(Quiz).where(Quiz.archived.is_(True)).order_by(Quiz.updated_at.desc())).all()
    return render_template("dashboard.html", quizzes=quizzes, pending_of=_pending, archived_page=True)


@bp.route("/quiz/new", methods=["GET", "POST"])
def new_quiz():
    if request.method == "POST":
        title = clean_text(request.form.get("title"), 200, "Название")
        if not title:
            raise FormError("Введите название квиза.")
        quiz = Quiz(title=title, description="", team_limit=10)
        db.session.add(quiz)
        db.session.commit()
        return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))
    return render_template("quiz_new.html")


@bp.post("/quiz/template/exam")
def exam_template():
    quiz = create_exam_quiz()
    db.session.commit()
    flash("Шаблон экзамена создан. Сначала загрузите аудио и фото, потом создайте проведение.", "ok")
    return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))


@bp.get("/quiz/<int:quiz_id>")
def quiz_detail(quiz_id):
    quiz = _quiz(quiz_id)
    active = [item for item in quiz.conducts if item.status != "archived"]
    archived = [item for item in quiz.conducts if item.status == "archived"]
    active.sort(key=lambda item: item.created_at, reverse=True)
    archived.sort(key=lambda item: item.created_at, reverse=True)
    return render_template(
        "quiz.html",
        quiz=quiz,
        active=active,
        archived=archived,
        pending_of=_pending,
        live_max=_live_max,
    )


@bp.post("/quiz/<int:quiz_id>/settings")
def save_quiz(quiz_id):
    quiz = _quiz(quiz_id)
    title = clean_text(request.form.get("title"), 200, "Название")
    if not title:
        raise FormError("Введите название квиза.")
    quiz.title = title
    quiz.description = clean_text(request.form.get("description"), 5000, "Описание")
    quiz.team_limit = parse_team_limit(request.form.get("team_limit"))
    raw_exam = (request.form.get("exam_limit_min") or "").strip()
    quiz.exam_limit_sec = parse_minutes(raw_exam) if raw_exam else None
    _touch(quiz)
    db.session.commit()
    flash("Квиз сохранён.", "ok")
    return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))


@bp.post("/quiz/<int:quiz_id>/archive")
def archive_quiz(quiz_id):
    quiz = _quiz(quiz_id)
    quiz.archived = not quiz.archived
    _touch(quiz)
    db.session.commit()
    return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))


@bp.post("/quiz/<int:quiz_id>/delete")
def delete_quiz(quiz_id):
    quiz = _quiz(quiz_id)
    if quiz.conducts:
        raise FormError("Сначала удалите проведения этого квиза. Сам квиз можно убрать в архив.")
    for section in quiz.sections:
        for question in section.questions:
            for media in question.media:
                delete_named(media_dir(), media.stored_name)
    db.session.delete(quiz)
    db.session.commit()
    flash("Квиз удалён.", "ok")
    return redirect(url_for("admin.dashboard"))


@bp.post("/quiz/<int:quiz_id>/duplicate")
def duplicate_quiz(quiz_id):
    quiz = _quiz(quiz_id)
    copy = Quiz(
        title=(quiz.title + " (копия)")[:200],
        description=quiz.description,
        team_limit=quiz.team_limit,
        exam_limit_sec=quiz.exam_limit_sec,
    )
    db.session.add(copy)
    db.session.flush()
    for section in sorted(quiz.sections, key=lambda item: (item.position, item.id)):
        new_section = Section(
            quiz=copy,
            position=section.position,
            title=section.title,
            duration_sec=section.duration_sec,
            flow=section.flow or "together",
        )
        db.session.add(new_section)
        db.session.flush()
        for question in sorted(section.questions, key=lambda item: (item.position, item.id)):
            new_question = Question(
                section=new_section,
                position=question.position,
                prompt=question.prompt,
                answer_kind=question.answer_kind,
                audio_limit_sec=question.audio_limit_sec,
                audio_max_points=question.audio_max_points,
                prep_sec=question.prep_sec,
                answer_sec=question.answer_sec,
                play_with_record=question.play_with_record,
                media_sec=question.media_sec,
            )
            db.session.add(new_question)
            db.session.flush()
            for media in question.media:
                source = media_dir() / media.stored_name
                if not source.is_file():
                    continue
                stored = store_bytes(media_dir(), source.read_bytes(), media.mime)
                db.session.add(
                    QuestionMedia(
                        question=new_question,
                        kind=media.kind,
                        stored_name=stored,
                        original_name=media.original_name,
                        mime=media.mime,
                    )
                )
            for choice in sorted(question.choices, key=lambda item: (item.position, item.id)):
                db.session.add(Choice(question=new_question, position=choice.position, text=choice.text, points=choice.points))
            for item in question.accepted:
                db.session.add(AcceptedAnswer(question=new_question, text=item.text, points=item.points))
    _touch(copy)
    db.session.commit()
    flash("Копия квиза создана.", "ok")
    return redirect(url_for("admin.quiz_detail", quiz_id=copy.id))


@bp.post("/quiz/<int:quiz_id>/sections")
def add_section(quiz_id):
    quiz = _quiz(quiz_id)
    title = clean_text(request.form.get("title"), 200, "Название раздела")
    if not title:
        title = f"Раздел {len(quiz.sections) + 1}"
    position = max((item.position for item in quiz.sections), default=0) + 1
    db.session.add(
        Section(
            quiz=quiz,
            position=position,
            title=title,
            duration_sec=parse_minutes(request.form.get("duration_min") or "5"),
            flow=_flow(request.form.get("flow")),
        )
    )
    _touch(quiz)
    db.session.commit()
    return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))


@bp.post("/quiz/<int:quiz_id>/sections/<int:section_id>")
def update_section(quiz_id, section_id):
    quiz = _quiz(quiz_id)
    section = db.session.get(Section, section_id)
    if section is None or section.quiz_id != quiz.id:
        abort(404)
    title = clean_text(request.form.get("title"), 200, "Название раздела")
    if not title:
        raise FormError("У раздела должно быть название.")
    section.title = title
    section.flow = _flow(request.form.get("flow"))
    if section.flow != "speak":
        section.duration_sec = parse_minutes(request.form.get("duration_min") or "5")
    _sync_section(section)
    _touch(quiz)
    db.session.commit()
    return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))


@bp.post("/quiz/<int:quiz_id>/sections/<int:section_id>/delete")
def delete_section(quiz_id, section_id):
    quiz = _quiz(quiz_id)
    section = db.session.get(Section, section_id)
    if section is None or section.quiz_id != quiz.id:
        abort(404)
    for question in section.questions:
        for media in question.media:
            delete_named(media_dir(), media.stored_name)
    db.session.delete(section)
    _touch(quiz)
    db.session.commit()
    return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))


@bp.post("/quiz/<int:quiz_id>/sections/<int:section_id>/move")
def move_section(quiz_id, section_id):
    quiz = _quiz(quiz_id)
    _move(quiz.sections, section_id, request.form.get("direction") or "up")
    _touch(quiz)
    db.session.commit()
    return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))


def _question_page(quiz: Quiz, section: Section, question: Question | None):
    if request.method == "POST":
        _save_question(quiz, section, question)
        flash("Вопрос сохранён.", "ok")
        return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))
    draft = draft_from_question(question) if question is not None else empty_draft()
    return render_template("question.html", quiz=quiz, section=section, question=question, draft=draft)


@bp.route("/quiz/<int:quiz_id>/questions/new", methods=["GET", "POST"])
def question_new(quiz_id):
    quiz = _quiz(quiz_id)
    section_id = request.args.get("section") or request.form.get("section_id")
    if not section_id or not str(section_id).isdigit():
        raise FormError("Сначала выберите раздел.")
    section = db.session.get(Section, int(section_id))
    if section is None or section.quiz_id != quiz.id:
        abort(404)
    return _question_page(quiz, section, None)


@bp.route("/quiz/<int:quiz_id>/questions/<int:question_id>", methods=["GET", "POST"])
def question_edit(quiz_id, question_id):
    quiz = _quiz(quiz_id)
    question = db.session.get(Question, question_id)
    if question is None or question.section.quiz_id != quiz.id:
        abort(404)
    return _question_page(quiz, question.section, question)


@bp.post("/quiz/<int:quiz_id>/questions/<int:question_id>/delete")
def delete_question(quiz_id, question_id):
    quiz = _quiz(quiz_id)
    question = db.session.get(Question, question_id)
    if question is None or question.section.quiz_id != quiz.id:
        abort(404)
    for media in question.media:
        delete_named(media_dir(), media.stored_name)
    db.session.delete(question)
    _touch(quiz)
    db.session.commit()
    return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))


@bp.post("/quiz/<int:quiz_id>/questions/<int:question_id>/move")
def move_question(quiz_id, question_id):
    quiz = _quiz(quiz_id)
    question = db.session.get(Question, question_id)
    if question is None or question.section.quiz_id != quiz.id:
        abort(404)
    _move(question.section.questions, question.id, request.form.get("direction") or "up")
    _touch(quiz)
    db.session.commit()
    return redirect(url_for("admin.quiz_detail", quiz_id=quiz.id))


@bp.get("/quiz/<int:quiz_id>/media/<int:media_id>")
def quiz_media(quiz_id, media_id):
    quiz = _quiz(quiz_id)
    media = db.session.get(QuestionMedia, media_id)
    if media is None or media.question.section.quiz_id != quiz.id:
        abort(404)
    return send_named(media_dir(), media.stored_name, media.mime)


@bp.post("/quiz/<int:quiz_id>/conducts")
def create_conduct(quiz_id):
    quiz = _quiz(quiz_id)
    if quiz.archived:
        raise FormError("Квиз в архиве. Верните его, чтобы провести ещё раз.")
    mode = request.form.get("mode")
    if mode not in {"sync", "free", "paper"}:
        raise FormError("Выберите, как проходит квиз.")
    title = clean_text(request.form.get("title"), 240, "Название проведения")
    if not title:
        title = f"{quiz.title}, {format_dt(now_utc())}"
    if not any(section.questions for section in quiz.sections):
        raise FormError("Сначала добавьте хотя бы один вопрос.")
    conduct = Conduct(
        quiz=quiz,
        title=title,
        mode=mode,
        status="draft",
        public_token=_unique_token(Conduct.public_token),
        present_token=_unique_token(Conduct.present_token),
        team_limit=quiz.team_limit,
        snapshot_json="{}",
    )
    db.session.add(conduct)
    db.session.flush()
    try:
        snapshot = build_snapshot(quiz, conduct.id)
        if not snapshot_has_questions(snapshot):
            raise FormError("Сначала добавьте хотя бы один вопрос.")
        conduct.snapshot_json = json.dumps(snapshot, ensure_ascii=False)
        db.session.commit()
    except Exception:
        conduct_id = conduct.id
        db.session.rollback()
        folder = session_media_dir(conduct_id)
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)
        raise
    flash("Проведение создано. Ссылка уже есть, таймер ещё не идёт.", "ok")
    return redirect(url_for("admin.conduct_detail", conduct_id=conduct.id))


@bp.get("/conduct/<int:conduct_id>")
def conduct_detail(conduct_id):
    conduct = _conduct(conduct_id)
    public = url_for("play.entry", token=conduct.public_token, _external=True)
    present = url_for("present.screen", token=conduct.present_token, _external=True)
    clock = None
    if conduct.mode != "free" and conduct.started_at is not None:
        clock = conduct_clock(conduct, None)
    return render_template(
        "conduct.html",
        conduct=conduct,
        public_url=public,
        present_url=present,
        public_qr=_qr(public),
        present_qr=_qr(present),
        rows=_scores(conduct),
        pending=_pending(conduct),
        clock=clock,
        server_now_iso=now_utc().isoformat(),
        snapshot=load_snapshot(conduct),
    )


@bp.get("/conduct/<int:conduct_id>/clock")
def conduct_clock_json(conduct_id):
    conduct = _conduct(conduct_id)
    if conduct.mode == "free":
        return jsonify(phase="free", section_id="", deadline="", server_now=now_utc().isoformat())
    clock = conduct_clock(conduct, None) if conduct.started_at else None
    section = None if clock is None else clock.get("section")
    deadline = None if clock is None else clock.get("deadline")
    phase = "wait" if clock is None else clock["phase"]
    return jsonify(
        phase=phase,
        section_id="" if section is None else str(section.get("id")),
        deadline="" if deadline is None else deadline.isoformat(),
        server_now=now_utc().isoformat(),
    )


@bp.post("/conduct/<int:conduct_id>/action")
def conduct_action(conduct_id):
    conduct = _conduct(conduct_id)
    action = request.form.get("action")
    if action == "open":
        if conduct.status == "archived":
            raise FormError("Сначала верните проведение из архива.")
        conduct.status = "live"
        flash("Приём открыт. Общий таймер ещё не запущен." if conduct.mode != "free" else "Приём открыт. Команды стартуют сами.", "ok")
    elif action == "start":
        if conduct.status == "archived":
            raise FormError("Сначала верните проведение из архива.")
        conduct.status = "live"
        if conduct.mode == "free":
            flash("В свободном старте общий таймер не нужен: команда жмёт «Начать» у себя.", "ok")
        elif conduct.started_at is None:
            conduct.started_at = now_utc()
            flash("Таймер запущен на сервере.", "ok")
        else:
            flash("Таймер уже идёт.", "ok")
    elif action == "close":
        conduct.status = "closed"
        conduct.closed_at = now_utc()
        for attempt in conduct.attempts:
            if attempt.status != "submitted":
                attempt.status = "submitted"
                attempt.submitted_at = attempt.submitted_at or now_utc()
        flash("Приём закрыт, бланки сданы.", "ok")
    elif action == "archive":
        if conduct.status == "live":
            conduct.closed_at = now_utc()
            for attempt in conduct.attempts:
                if attempt.status != "submitted":
                    attempt.status = "submitted"
                    attempt.submitted_at = attempt.submitted_at or now_utc()
        conduct.status = "archived"
        flash("Проведение в архиве.", "ok")
    elif action == "unarchive":
        conduct.status = "closed"
        flash("Проведение возвращено из архива.", "ok")
    elif action == "reset":
        conduct.started_at = None
        conduct.bonus_json = "{}"
        conduct.status = "live"
        for attempt in conduct.attempts:
            if not attempt.is_paper:
                attempt.started_at = None
                if attempt.status == "submitted":
                    attempt.status = "in_progress"
                    attempt.submitted_at = None
        flash("Таймер сброшен. Электронные бланки снова можно заполнять, ответы на месте.", "ok")
    elif action == "bonus":
        _bonus_minute(conduct)
        flash("К таймеру добавлена минута.", "ok")
    else:
        abort(400)
    db.session.commit()
    return redirect(request.referrer or url_for("admin.conduct_detail", conduct_id=conduct.id))


@bp.post("/conduct/<int:conduct_id>/projector")
def projector_control(conduct_id):
    conduct = _conduct(conduct_id)
    snapshot = load_snapshot(conduct)
    sections = snapshot.get("sections") or []
    step = request.form.get("step")
    if step == "prev":
        conduct.projector_section -= 1
    elif step == "next":
        conduct.projector_section += 1
    if sections:
        conduct.projector_section = max(0, min(conduct.projector_section, len(sections) - 1))
    focus = request.form.get("focus")
    if focus == "all":
        conduct.focus_question_id = None
    elif focus in {"prev", "next"} and sections:
        index = max(0, min(conduct.projector_section, len(sections) - 1))
        if conduct.mode != "free" and conduct.started_at is not None:
            clock = conduct_clock(conduct, None)
            if clock.get("section") is not None:
                index = clock["section_index"]
        questions = sections[index].get("questions") or []
        ids = [int(item["id"]) for item in questions]
        if not ids:
            conduct.focus_question_id = None
        elif conduct.focus_question_id not in ids:
            conduct.focus_question_id = ids[0] if focus == "next" else ids[-1]
        else:
            position = ids.index(conduct.focus_question_id)
            position += 1 if focus == "next" else -1
            if position < 0 or position >= len(ids):
                conduct.focus_question_id = None
            else:
                conduct.focus_question_id = ids[position]
    db.session.commit()
    return redirect(request.referrer or url_for("admin.remote", conduct_id=conduct.id))


@bp.post("/conduct/<int:conduct_id>/delete")
def delete_conduct(conduct_id):
    conduct = _conduct(conduct_id)
    quiz_id = conduct.quiz_id
    _purge(conduct)
    db.session.commit()
    flash("Проведение и бланки удалены.", "ok")
    return redirect(url_for("admin.quiz_detail", quiz_id=quiz_id))


@bp.get("/conduct/<int:conduct_id>/remote")
def remote(conduct_id):
    conduct = _conduct(conduct_id)
    clock = conduct_clock(conduct, None) if conduct.mode != "free" and conduct.started_at else None
    return render_template(
        "remote.html",
        conduct=conduct,
        clock=clock,
        server_now_iso=now_utc().isoformat(),
        present_url=url_for("present.screen", token=conduct.present_token, _external=True),
        snapshot=load_snapshot(conduct),
    )


@bp.route("/conduct/<int:conduct_id>/review", methods=["GET", "POST"])
def review(conduct_id):
    conduct = _conduct(conduct_id)
    if request.method == "POST":
        answers = (
            db.session.scalars(select(Answer).join(Attempt).where(Attempt.conduct_id == conduct.id)).all()
        )
        _apply_marks(request.form, list(answers))
        db.session.commit()
        flash("Баллы сохранены.", "ok")
        return redirect(url_for("admin.review", conduct_id=conduct.id, pending=request.args.get("pending")))
    only_pending = request.args.get("pending") == "1"
    snapshot = load_snapshot(conduct)
    cards = []
    for attempt in conduct.attempts:
        answers = _answer_map(attempt)
        for _, section, question in iter_questions(snapshot):
            answer = answers.get(question["id"])
            if answer is None or not is_pending(answer):
                continue
            cards.append(
                {
                    "attempt": attempt,
                    "section": section,
                    "question": question,
                    "answer": answer,
                    "given": given_text(question, answer),
                    "why": explain(question, answer),
                }
            )
    return render_template(
        "review.html",
        conduct=conduct,
        rows=_scores(conduct),
        cards=cards,
        only_pending=only_pending,
        pending=_pending(conduct),
    )


@bp.route("/conduct/<int:conduct_id>/attempts/<int:attempt_id>", methods=["GET", "POST"])
def attempt_detail(conduct_id, attempt_id):
    conduct = _conduct(conduct_id)
    attempt = _attempt(conduct, attempt_id)
    if request.method == "POST":
        if request.form.get("team_name"):
            _rename(attempt, request.form.get("team_name") or "")
        if attempt.is_paper:
            _save_paper(attempt, request.form)
        _apply_marks(request.form, list(attempt.answers))
        _store_photos(attempt)
        db.session.commit()
        flash("Бланк сохранён.", "ok")
        return redirect(url_for("admin.attempt_detail", conduct_id=conduct.id, attempt_id=attempt.id))
    snapshot = load_snapshot(conduct)
    return render_template(
        "attempt.html",
        conduct=conduct,
        attempt=attempt,
        snapshot=snapshot,
        answers=_answer_map(attempt),
        explain=explain,
        given_text=given_text,
        selected_ids=selected_ids,
        is_pending=is_pending,
        fmt_points=fmt_points,
    )


@bp.post("/conduct/<int:conduct_id>/attempts/<int:attempt_id>/delete")
def delete_attempt(conduct_id, attempt_id):
    conduct = _conduct(conduct_id)
    attempt = _attempt(conduct, attempt_id)
    for answer in attempt.answers:
        delete_named(answers_dir(), answer.audio_name)
    for photo in attempt.photos:
        delete_named(photos_dir(), photo.stored_name)
    db.session.delete(attempt)
    db.session.commit()
    flash("Команда удалена, место в лимите свободно.", "ok")
    return redirect(url_for("admin.conduct_detail", conduct_id=conduct.id))


@bp.post("/conduct/<int:conduct_id>/paper")
def add_paper(conduct_id):
    conduct = _conduct(conduct_id)
    try:
        attempt = _add_team(conduct, request.form.get("team_name") or "", paper=True)
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise FormError("Такая команда уже есть.") from exc
    return redirect(url_for("admin.attempt_detail", conduct_id=conduct.id, attempt_id=attempt.id))


@bp.post("/conduct/<int:conduct_id>/photos/<int:photo_id>/delete")
def delete_photo(conduct_id, photo_id):
    conduct = _conduct(conduct_id)
    photo = db.session.get(SheetPhoto, photo_id)
    if photo is None or photo.attempt.conduct_id != conduct.id:
        abort(404)
    attempt_id = photo.attempt_id
    delete_named(photos_dir(), photo.stored_name)
    db.session.delete(photo)
    db.session.commit()
    return redirect(url_for("admin.attempt_detail", conduct_id=conduct.id, attempt_id=attempt_id))


@bp.get("/conduct/<int:conduct_id>/audio/<int:answer_id>")
def answer_audio(conduct_id, answer_id):
    conduct = _conduct(conduct_id)
    answer = db.session.get(Answer, answer_id)
    if answer is None or answer.attempt.conduct_id != conduct.id or not answer.audio_name:
        abort(404)
    return send_named(answers_dir(), answer.audio_name, "audio/webm")


@bp.get("/conduct/<int:conduct_id>/photos/<int:photo_id>")
def photo_file(conduct_id, photo_id):
    conduct = _conduct(conduct_id)
    photo = db.session.get(SheetPhoto, photo_id)
    if photo is None or photo.attempt.conduct_id != conduct.id:
        abort(404)
    return send_named(photos_dir(), photo.stored_name, download_name=photo.original_name or None)


@bp.get("/conduct/<int:conduct_id>/media/<filename>")
def conduct_media(conduct_id, filename):
    conduct = _conduct(conduct_id)
    snapshot = load_snapshot(conduct)
    mime = _snapshot_mime(snapshot, filename)
    if mime is None:
        abort(404)
    return send_named(session_media_dir(conduct.id), filename, mime)


def _snapshot_mime(snapshot: dict, filename: str) -> str | None:
    for _, _, question in iter_questions(snapshot):
        for media in question.get("media") or []:
            if media.get("file") == filename:
                return media.get("mime") or "application/octet-stream"
    return None


@bp.get("/conduct/<int:conduct_id>/attempts/<int:attempt_id>/blank")
def blank(conduct_id, attempt_id):
    conduct = _conduct(conduct_id)
    attempt = _attempt(conduct, attempt_id)
    snapshot = load_snapshot(conduct)
    answers = _answer_map(attempt)
    blocks = []
    number = 0
    for _, section, question in iter_questions(snapshot):
        number += 1
        blocks.append(
            {
                "number": number,
                "section": section.get("title") or "",
                "prompt": question.get("prompt") or "",
                "given": given_text(question, answers.get(question["id"])),
                "audio": answers.get(question["id"]).audio_name if answers.get(question["id"]) else None,
                "answer_id": answers.get(question["id"]).id if answers.get(question["id"]) else None,
            }
        )
    return render_template("blank.html", conduct=conduct, attempt=attempt, blocks=blocks)


@bp.get("/conduct/<int:conduct_id>/export.csv")
def export_answers(conduct_id):
    conduct = _conduct(conduct_id)
    snapshot = load_snapshot(conduct)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Команда", "Бумага", "Раздел", "Вопрос", "Ответ", "Авто", "Вручную", "Итог", "Проверка", "Заметка"])
    for attempt in sorted(conduct.attempts, key=lambda item: item.team_name.casefold()):
        answers = _answer_map(attempt)
        for _, section, question in iter_questions(snapshot):
            answer = answers.get(question["id"])
            points = points_of(answer)
            writer.writerow(
                [
                    attempt.team_name,
                    "да" if attempt.is_paper else "",
                    section.get("title") or "",
                    question.get("prompt") or "",
                    given_text(question, answer),
                    "" if answer is None or answer.auto_points is None else fmt_points(answer.auto_points),
                    "" if answer is None or answer.manual_points is None else fmt_points(answer.manual_points),
                    "" if points is None else fmt_points(points),
                    "нужна" if answer is not None and is_pending(answer) else "готово",
                    "" if answer is None else answer.note,
                ]
            )
    return _csv(buffer.getvalue(), f"answers-{conduct.id}.csv")


@bp.get("/conduct/<int:conduct_id>/summary.csv")
def export_summary(conduct_id):
    conduct = _conduct(conduct_id)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Место", "Команда", "Бумага", "Баллы", "Непроверено", "Максимум"])
    for index, row in enumerate(_scores(conduct), start=1):
        summary = row["summary"]
        attempt = row["attempt"]
        writer.writerow(
            [
                index,
                attempt.team_name,
                "да" if attempt.is_paper else "",
                fmt_points(summary["got"]),
                summary["pending"],
                fmt_points(summary["max"]),
            ]
        )
    return _csv(buffer.getvalue(), f"summary-{conduct.id}.csv")


def _csv(text: str, filename: str) -> Response:
    return Response(
        "\ufeff" + text,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@bp.get("/conduct/<int:conduct_id>/pdf/questions")
def pdf_questions(conduct_id):
    conduct = _conduct(conduct_id)
    try:
        payload = questions_pdf(conduct)
    except FileNotFoundError as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin.conduct_detail", conduct_id=conduct.id))
    return Response(
        payload,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=questions-{conduct.id}.pdf"},
    )


@bp.get("/conduct/<int:conduct_id>/pdf/blanks")
def pdf_blanks(conduct_id):
    conduct = _conduct(conduct_id)
    try:
        payload = blanks_pdf(conduct)
    except FileNotFoundError as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin.conduct_detail", conduct_id=conduct.id))
    return Response(
        payload,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=blanks-{conduct.id}.pdf"},
    )

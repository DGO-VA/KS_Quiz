from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.timeutil import now_utc


class Setting(db.Model):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Quiz(db.Model):
    __tablename__ = "quizzes"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    team_limit: Mapped[int] = mapped_column(Integer, default=10)
    exam_limit_sec: Mapped[int | None] = mapped_column(Integer, nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)

    sections: Mapped[list[Section]] = relationship(
        back_populates="quiz",
        cascade="all, delete-orphan",
        order_by="Section.position",
    )
    conducts: Mapped[list[Conduct]] = relationship(back_populates="quiz")


class Section(db.Model):
    __tablename__ = "sections"

    id: Mapped[int] = mapped_column(primary_key=True)
    quiz_id: Mapped[int] = mapped_column(ForeignKey("quizzes.id"))
    position: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String(200), default="")
    duration_sec: Mapped[int] = mapped_column(Integer, default=300)
    flow: Mapped[str] = mapped_column(String(16), default="together")

    quiz: Mapped[Quiz] = relationship(back_populates="sections")
    questions: Mapped[list[Question]] = relationship(
        back_populates="section",
        cascade="all, delete-orphan",
        order_by="Question.position",
    )


class Question(db.Model):
    __tablename__ = "questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    section_id: Mapped[int] = mapped_column(ForeignKey("sections.id"))
    position: Mapped[int] = mapped_column(Integer, default=1)
    prompt: Mapped[str] = mapped_column(Text, default="")
    answer_kind: Mapped[str] = mapped_column(String(16), default="single")
    audio_limit_sec: Mapped[int] = mapped_column(Integer, default=60)
    audio_max_points: Mapped[float] = mapped_column(Float, default=1)
    prep_sec: Mapped[int] = mapped_column(Integer, default=0)
    answer_sec: Mapped[int] = mapped_column(Integer, default=0)
    play_with_record: Mapped[bool] = mapped_column(Boolean, default=False)
    media_sec: Mapped[int] = mapped_column(Integer, default=0)

    section: Mapped[Section] = relationship(back_populates="questions")
    media: Mapped[list[QuestionMedia]] = relationship(
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="QuestionMedia.id",
    )
    choices: Mapped[list[Choice]] = relationship(
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="Choice.position",
    )
    accepted: Mapped[list[AcceptedAnswer]] = relationship(
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="AcceptedAnswer.id",
    )


class QuestionMedia(db.Model):
    __tablename__ = "question_media"

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(ForeignKey("questions.id"))
    kind: Mapped[str] = mapped_column(String(16))
    stored_name: Mapped[str] = mapped_column(String(80))
    original_name: Mapped[str] = mapped_column(String(260), default="")
    mime: Mapped[str] = mapped_column(String(80), default="")

    question: Mapped[Question] = relationship(back_populates="media")


class Choice(db.Model):
    __tablename__ = "choices"

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(ForeignKey("questions.id"))
    position: Mapped[int] = mapped_column(Integer, default=1)
    text: Mapped[str] = mapped_column(Text, default="")
    points: Mapped[float] = mapped_column(Float, default=0)

    question: Mapped[Question] = relationship(back_populates="choices")


class AcceptedAnswer(db.Model):
    __tablename__ = "accepted_answers"

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(ForeignKey("questions.id"))
    text: Mapped[str] = mapped_column(String(300), default="")
    points: Mapped[float] = mapped_column(Float, default=1)

    question: Mapped[Question] = relationship(back_populates="accepted")


class Conduct(db.Model):
    """Одно проведение квиза. Снимок вопросов хранится отдельно от конструктора."""

    __tablename__ = "conducts"

    id: Mapped[int] = mapped_column(primary_key=True)
    quiz_id: Mapped[int] = mapped_column(ForeignKey("quizzes.id"), index=True)
    title: Mapped[str] = mapped_column(String(240))
    mode: Mapped[str] = mapped_column(String(16), default="sync")
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    public_token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    present_token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    snapshot_json: Mapped[str] = mapped_column(Text, default="{}")
    bonus_json: Mapped[str] = mapped_column(Text, default="{}")
    team_limit: Mapped[int] = mapped_column(Integer, default=10)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    projector_section: Mapped[int] = mapped_column(Integer, default=0)
    focus_question_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    quiz: Mapped[Quiz] = relationship(back_populates="conducts")
    attempts: Mapped[list[Attempt]] = relationship(
        back_populates="conduct",
        cascade="all, delete-orphan",
        order_by="Attempt.created_at",
    )


class Attempt(db.Model):
    __tablename__ = "attempts"
    __table_args__ = (UniqueConstraint("conduct_id", "team_key", name="uq_attempt_team"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    conduct_id: Mapped[int] = mapped_column(ForeignKey("conducts.id"), index=True)
    team_name: Mapped[str] = mapped_column(String(60))
    team_key: Mapped[str] = mapped_column(String(80))
    rejoin_code: Mapped[str] = mapped_column(String(8))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    choice_order_json: Mapped[str] = mapped_column(Text, default="{}")
    is_paper: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="in_progress")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)

    conduct: Mapped[Conduct] = relationship(back_populates="attempts")
    answers: Mapped[list[Answer]] = relationship(
        back_populates="attempt",
        cascade="all, delete-orphan",
    )
    photos: Mapped[list[SheetPhoto]] = relationship(
        back_populates="attempt",
        cascade="all, delete-orphan",
        order_by="SheetPhoto.created_at",
    )


class Answer(db.Model):
    __tablename__ = "answers"
    __table_args__ = (UniqueConstraint("attempt_id", "question_id", name="uq_answer_question"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("attempts.id"), index=True)
    question_id: Mapped[int] = mapped_column(Integer, index=True)
    text_value: Mapped[str] = mapped_column(Text, default="")
    selected_json: Mapped[str] = mapped_column(Text, default="[]")
    audio_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    auto_points: Mapped[float | None] = mapped_column(Float, nullable=True)
    manual_points: Mapped[float | None] = mapped_column(Float, nullable=True)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)
    reviewed: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")

    attempt: Mapped[Attempt] = relationship(back_populates="answers")


class SheetPhoto(db.Model):
    __tablename__ = "sheet_photos"

    id: Mapped[int] = mapped_column(primary_key=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("attempts.id"), index=True)
    stored_name: Mapped[str] = mapped_column(String(80))
    original_name: Mapped[str] = mapped_column(String(260), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)

    attempt: Mapped[Attempt] = relationship(back_populates="photos")

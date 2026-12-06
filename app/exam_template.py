"""Готовая карточка экзамена: аудирование, письменные задания, спикинг."""

from __future__ import annotations

from app.extensions import db
from app.models import Question, Quiz, Section
from app.stage import planned_duration, speak_phases


DESCRIPTION = (
    "Три блока идут по порядку. Сначала аудирование: в первый вопрос загрузите один аудиофайл, "
    "в котором паузы для ответов уже записаны. Поля ответов под ним видны, пока звучит файл. "
    "Длина блока станет равна аудио, и по окончании сам откроется следующий блок. "
    "Переключать аудирование нельзя. Дальше письменные задания: между ними можно переходить, ответы сохраняются. "
    "Спикинг отдельный. Задания 1 и 2: приложите фото текста, 1,5 минуты на подготовку и 1,5 на чтение или ответ. "
    "Задание 3: загрузите аудио, запись голоса идёт одновременно и заканчивается вместе с файлом. "
    "Задание 4: 2,5 минуты подготовка и 3 минуты ответ. "
    "Общий таймер экзамена виден всё время, сейчас это 60 минут, число меняется в карточке. "
    "Сначала приложите файлы и фото, и только потом создавайте проведение."
)


def create_exam_quiz() -> Quiz:
    quiz = Quiz(
        title="Экзамен: аудирование и спикинг",
        description=DESCRIPTION,
        team_limit=10,
        exam_limit_sec=60 * 60,
    )
    db.session.add(quiz)
    db.session.flush()
    listening = _section(quiz, 1, "Аудирование", "listen", 8 * 60)
    _text(
        listening,
        1,
        "Аудио аудирования. Загрузите сюда один файл: паузы на ответы уже внутри записи. "
        "Это поле само по себе не ответ. Когда файл закончится, экзамен сам перейдёт дальше.",
    )
    for number in range(1, 5):
        _text(listening, number + 1, f"Ответ во время аудирования, пауза {number}")
    board = _section(quiz, 2, "Письменные задания", "board", 35 * 60)
    for number in range(1, 4):
        _text(
            board,
            number,
            f"Задание {number}. Замените текст на настоящее. Между этими заданиями можно переключаться, ответы сохраняются.",
        )
    db.session.flush()
    speaking = _section(quiz, 3, "Спикинг", "speak", 60)
    _voice(
        speaking,
        1,
        "Задание 1. Приложите фото текста. 1,5 минуты на подготовку, затем 1,5 минуты чтение вслух.",
        prep=90,
        answer=90,
    )
    _voice(
        speaking,
        2,
        "Задание 2. Приложите фото или текст. 1,5 минуты на подготовку, затем 1,5 минуты устный ответ.",
        prep=90,
        answer=90,
    )
    _voice(
        speaking,
        3,
        "Задание 3. Загрузите аудио. Запись голоса включится вместе с ним и остановится, когда файл кончится. "
        "Пока файла нет, на ответ отведена 1 минута.",
        prep=0,
        answer=60,
        together=True,
    )
    _voice(
        speaking,
        4,
        "Задание 4. 2,5 минуты на подготовку, затем 3 минуты устный ответ.",
        prep=150,
        answer=180,
    )
    db.session.flush()
    spoken = {
        "id": speaking.id,
        "flow": "speak",
        "duration_sec": speaking.duration_sec,
        "questions": [_question_view(item) for item in speaking.questions],
    }
    speaking.duration_sec = planned_duration(spoken) or sum(item["seconds"] for item in speak_phases(spoken))
    db.session.flush()
    return quiz


def _section(quiz: Quiz, position: int, title: str, flow: str, seconds: int) -> Section:
    section = Section(quiz=quiz, position=position, title=title, flow=flow, duration_sec=seconds)
    db.session.add(section)
    db.session.flush()
    return section


def _text(section: Section, position: int, prompt: str) -> None:
    db.session.add(
        Question(
            section=section,
            position=position,
            prompt=prompt,
            answer_kind="text",
        )
    )


def _voice(section: Section, position: int, prompt: str, *, prep: int, answer: int, together: bool = False) -> None:
    db.session.add(
        Question(
            section=section,
            position=position,
            prompt=prompt,
            answer_kind="audio",
            audio_limit_sec=answer,
            audio_max_points=1,
            prep_sec=prep,
            answer_sec=answer,
            play_with_record=together,
        )
    )


def _question_view(question: Question) -> dict:
    return {
        "id": question.id,
        "answer_kind": question.answer_kind,
        "prep_sec": question.prep_sec,
        "answer_sec": question.answer_sec,
        "play_with_record": question.play_with_record,
        "audio_limit_sec": question.audio_limit_sec,
        "media_sec": question.media_sec,
        "media": [],
    }

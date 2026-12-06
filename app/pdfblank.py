from __future__ import annotations

from pathlib import Path

from fpdf import FPDF

from app.human import format_duration
from app.snapshot import load_snapshot
from app.storage import session_media_dir

LETTERS = "АБВГДЕЖЗИКЛМНОПРСТУФХЦЧШЩЭЮЯ"
FONT_DIR = Path(__file__).resolve().parent / "fonts"


class QuizPDF(FPDF):
    def __init__(self):
        super().__init__()
        regular = FONT_DIR / "DejaVuSans.ttf"
        bold = FONT_DIR / "DejaVuSans-Bold.ttf"
        if not regular.is_file() or not bold.is_file():
            raise FileNotFoundError("Не найдены шрифты DejaVu в app/fonts.")
        self.add_font("DejaVu", "", str(regular))
        self.add_font("DejaVu", "B", str(bold))
        self.set_auto_page_break(auto=True, margin=16)

    def footer(self):
        self.set_y(-12)
        self.set_font("DejaVu", size=9)
        self.set_text_color(90, 90, 90)
        self.cell(0, 8, f"{self.page_no()}", align="C", new_x="LMARGIN", new_y="NEXT")

    def paragraph(self, text: str, size: int = 12, bold: bool = False, height: int = 7) -> None:
        self.set_x(self.l_margin)
        self.set_font("DejaVu", "B" if bold else "", size)
        self.multi_cell(0, height, text or "", new_x="LMARGIN", new_y="NEXT")


def _header(pdf: QuizPDF, conduct, subtitle: str) -> None:
    pdf.set_text_color(20, 20, 20)
    pdf.paragraph(conduct.title, size=18, bold=True, height=9)
    pdf.paragraph(subtitle, size=12)
    pdf.ln(1)
    pdf.paragraph("Команда: ________________________________", size=13, height=8)
    pdf.ln(2)


def questions_pdf(conduct) -> bytes:
    snapshot = load_snapshot(conduct)
    pdf = QuizPDF()
    pdf.add_page()
    _header(pdf, conduct, "Бланк с вопросами. Правильные ответы на лист не выводятся.")
    number = 0
    folder = session_media_dir(conduct.id)
    for section in snapshot.get("sections") or []:
        title = section.get("title") or "Раздел"
        pdf.paragraph(f"{title} · {format_duration(section.get('duration_sec') or 0)}", size=14, bold=True, height=8)
        pdf.ln(1)
        for question in section.get("questions") or []:
            number += 1
            prompt = (question.get("prompt") or "").strip() or "Вопрос без текста"
            pdf.paragraph(f"{number}. {prompt}", size=12, bold=True)
            for media in question.get("media") or []:
                _media_line(pdf, folder, media)
            kind = question.get("answer_kind")
            if kind in {"single", "multi"}:
                hint = "Обведите одну букву." if kind == "single" else "Обведите все подходящие буквы."
                pdf.set_text_color(80, 80, 80)
                pdf.paragraph(hint, size=11, height=6)
                pdf.set_text_color(20, 20, 20)
                for index, choice in enumerate(question.get("choices") or []):
                    letter = LETTERS[index] if index < len(LETTERS) else str(index + 1)
                    pdf.paragraph(f"    {letter}. {choice.get('text') or ''}")
            else:
                pdf.paragraph("Ответ: ________________________________")
                pdf.paragraph("________________________________________")
            pdf.ln(2)
    return bytes(pdf.output())


def blanks_pdf(conduct) -> bytes:
    snapshot = load_snapshot(conduct)
    pdf = QuizPDF()
    pdf.add_page()
    _header(pdf, conduct, "Бланк ответов без вопросов. Вопросы смотрите на экране.")
    number = 0
    for section in snapshot.get("sections") or []:
        title = section.get("title") or "Раздел"
        pdf.paragraph(f"{title} · {format_duration(section.get('duration_sec') or 0)}", size=13, bold=True, height=8)
        for _question in section.get("questions") or []:
            number += 1
            pdf.paragraph(f"{number}. ______________________________________________")
        pdf.ln(2)
    return bytes(pdf.output())


def _media_line(pdf: QuizPDF, folder: Path, media: dict) -> None:
    kind = media.get("kind")
    name = media.get("file") or ""
    path = folder / name
    if kind == "image" and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".gif"} and path.is_file():
        try:
            pdf.image(str(path), w=110)
            pdf.ln(1)
            pdf.set_x(pdf.l_margin)
            return
        except Exception:
            pdf.set_x(pdf.l_margin)
    label = {"image": "К вопросу есть изображение, смотрите экран.", "audio": "К вопросу есть аудио, слушайте с экрана.", "video": "К вопросу есть видео, смотрите экран."}.get(
        kind, "К вопросу есть файл, смотрите экран."
    )
    pdf.set_text_color(80, 80, 80)
    pdf.paragraph(label, size=11, height=6)
    pdf.set_text_color(20, 20, 20)

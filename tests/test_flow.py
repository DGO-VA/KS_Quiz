import json
import os
import re
import struct
import tempfile
import unittest
from io import BytesIO

from werkzeug.datastructures import MultiDict


def csrf_from(html: str) -> str:
    match = re.search(r'name="csrf" (?:content|value)="([^"]+)"', html)
    if match is None:
        raise AssertionError(html[:800])
    return match.group(1)


def tiny_wav() -> bytes:
    payload = b"\x00\x00" * 8
    return (
        b"RIFF"
        + struct.pack("<I", 36 + len(payload))
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
        + b"data"
        + struct.pack("<I", len(payload))
        + payload
    )


def tiny_jpeg() -> bytes:
    return b"\xff\xd8\xff\x00\x11\xff\xd9"


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ["SECRET_KEY"] = "test-secret"
        os.environ["ADMIN_PASSWORD"] = "secret-pass"
        os.environ["MODE"] = "local"
        os.environ["TIMEZONE"] = "Europe/Moscow"
        from app import create_app, security

        security._FAILS.clear()
        self.app = create_app()
        self.client = self.app.test_client()
        page = self.client.get("/login")
        token = csrf_from(page.get_data(as_text=True))
        response = self.client.post("/login", data={"csrf": token, "password": "secret-pass"}, follow_redirects=True)
        self.assertIn("Создать новый квиз", response.get_data(as_text=True))

    def tearDown(self):
        from app.extensions import db

        with self.app.app_context():
            db.engine.dispose()
        self.tmp.cleanup()

    def token(self) -> str:
        return csrf_from(self.client.get("/").get_data(as_text=True))

    def test_quiz_hides_the_key_and_keeps_a_blank(self):
        created = self.client.post("/quiz/new", data={"csrf": self.token(), "title": "Кубок"}, follow_redirects=True)
        quiz_html = created.get_data(as_text=True)
        quiz_id = re.search(r"/quiz/(\d+)", quiz_html)
        self.assertIsNotNone(quiz_id)
        quiz_id = quiz_id.group(1)
        self.client.post(
            f"/quiz/{quiz_id}/settings",
            data={"csrf": self.token(), "title": "Кубок", "description": "Вечер", "team_limit": "2"},
            follow_redirects=True,
        )
        self.client.post(
            f"/quiz/{quiz_id}/sections",
            data={"csrf": self.token(), "title": "Разминка", "duration_min": "10"},
            follow_redirects=True,
        )
        self.client.post(
            f"/quiz/{quiz_id}/sections",
            data={"csrf": self.token(), "title": "Финал", "duration_min": "10"},
            follow_redirects=True,
        )
        from app.extensions import db
        from app.models import Section

        with self.app.app_context():
            sections = db.session.query(Section).filter_by(quiz_id=int(quiz_id)).order_by(Section.position).all()
            first, second = sections[0].id, sections[1].id
        self.post_question(
            quiz_id,
            first,
            [
                ("prompt", "Столица?"),
                ("answer_kind", "single"),
                ("choice_text", "Париж"),
                ("choice_points", "7"),
                ("choice_text", "Берлин"),
                ("choice_points", "0"),
                ("audio_limit_sec", "30"),
                ("audio_max_points", "1"),
            ],
        )
        self.post_question(
            quiz_id,
            first,
            [
                ("prompt", "Река?"),
                ("answer_kind", "text"),
                ("accepted_text", "секретныйэталон"),
                ("accepted_points", "3"),
                ("audio_limit_sec", "30"),
                ("audio_max_points", "1"),
            ],
        )
        self.post_question(
            quiz_id,
            first,
            [
                ("prompt", "Спойте"),
                ("answer_kind", "audio"),
                ("audio_limit_sec", "15"),
                ("audio_max_points", "4"),
            ],
        )
        self.post_question(
            quiz_id,
            second,
            [
                ("prompt", "секретбудущего"),
                ("answer_kind", "text"),
                ("accepted_text", "потом"),
                ("accepted_points", "1"),
                ("audio_limit_sec", "30"),
                ("audio_max_points", "1"),
            ],
        )
        self.client.post(
            f"/quiz/{quiz_id}/conducts",
            data={"csrf": self.token(), "title": "Пробный", "mode": "free"},
            follow_redirects=True,
        )
        from app.models import Conduct

        with self.app.app_context():
            conduct = db.session.query(Conduct).one()
            conduct_id = conduct.id
            public = conduct.public_token
            present = conduct.present_token
        self.client.post(
            f"/conduct/{conduct_id}/action",
            data={"csrf": self.token(), "action": "open"},
            follow_redirects=True,
        )
        guest = self.app.test_client()
        page = guest.get(f"/q/{public}")
        html = page.get_data(as_text=True)
        guest.post(
            f"/q/{public}",
            data={"csrf": csrf_from(html), "action": "join", "team_name": "Комета"},
            follow_redirects=True,
        )
        started = guest.post(f"/q/{public}", data=self.play_body(guest, public, "start"), follow_redirects=True)
        play_html = started.get_data(as_text=True)
        self.assertIn("Столица?", play_html)
        self.assertIn("Париж", play_html)
        self.assertNotIn("секретныйэталон", play_html)
        self.assertNotIn("секретбудущего", play_html)
        self.assertNotIn("7 б", play_html)
        code = re.search(r"Код возврата: ([A-Z0-9]{6})", play_html).group(1)
        choice = re.search(r'name="q-(\d+)" value="(\d+)"[^>]*>\s*<span>Париж</span>', play_html)
        text_name = re.search(r'name="(q-\d+)"[^>]*maxlength="5000"', play_html)
        self.assertIsNotNone(choice)
        self.assertIsNotNone(text_name)
        finish = {
            "csrf": csrf_from(play_html),
            "action": "finish",
            f"q-{choice.group(1)}": choice.group(2),
            text_name.group(1): "Волга",
        }
        done = guest.post(f"/q/{public}", data=finish, follow_redirects=True)
        done_html = done.get_data(as_text=True)
        self.assertIn("Ответы приняты", done_html)
        self.assertNotIn("Столица?", done_html)
        self.assertNotIn("Париж", done_html)
        self.assertNotIn("секретныйэталон", done_html)

        fresh = self.app.test_client()
        again = fresh.get(f"/q/{public}")
        rejoined = fresh.post(
            f"/q/{public}",
            data={
                "csrf": csrf_from(again.get_data(as_text=True)),
                "action": "join",
                "team_name": "Комета",
                "rejoin_code": code,
            },
            follow_redirects=True,
        )
        self.assertIn("Ответы приняты", rejoined.get_data(as_text=True))
        self.assertNotIn("Столица?", rejoined.get_data(as_text=True))

        second = self.app.test_client()
        second_page = second.get(f"/q/{public}")
        second.post(
            f"/q/{public}",
            data={"csrf": csrf_from(second_page.get_data(as_text=True)), "action": "join", "team_name": "Вторая"},
            follow_redirects=True,
        )
        third = self.app.test_client()
        third_page = third.get(f"/q/{public}")
        blocked = third.post(
            f"/q/{public}",
            data={"csrf": csrf_from(third_page.get_data(as_text=True)), "action": "join", "team_name": "Третья"},
            follow_redirects=True,
        )
        self.assertIn("максимум команд", blocked.get_data(as_text=True))

        screen = json.dumps(self.client.get(f"/p/{present}/state").get_json(), ensure_ascii=False)
        self.assertNotIn("секретныйэталон", screen)
        self.assertNotIn("секретбудущего", screen)
        self.assertIn("Столица?", screen)

        # A still-open attempt can record. The second team has not started.
        started_second = second.post(f"/q/{public}", data=self.play_body(second, public, "start"), follow_redirects=True)
        second_html = started_second.get_data(as_text=True)
        audio_action = re.search(r'data-upload="([^"]+)"', second_html).group(1)
        uploaded = second.post(
            audio_action,
            data={"audio": (BytesIO(tiny_wav()), "talk.wav")},
            headers={"X-CSRF-Token": csrf_from(second_html), "X-Requested-With": "fetch"},
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.get_data(as_text=True))

        review = self.client.get(f"/conduct/{conduct_id}/review?pending=1")
        review_html = review.get_data(as_text=True)
        self.assertIn("Волга", review_html)
        self.assertIn("секретныйэталон", review_html)
        self.assertIn("pending", review_html)
        points = re.findall(r'name="points-(\d+)"', review_html)
        self.assertGreaterEqual(len(points), 1)
        payload = {"csrf": csrf_from(review_html)}
        for answer_id in points:
            payload[f"points-{answer_id}"] = "2"
        self.client.post(f"/conduct/{conduct_id}/review?pending=1", data=payload, follow_redirects=True)
        cleared = self.client.get(f"/conduct/{conduct_id}/review?pending=1")
        self.assertIn("Непроверенных ответов нет", cleared.get_data(as_text=True))

        pdf = self.client.get(f"/conduct/{conduct_id}/pdf/questions")
        self.assertTrue(pdf.data.startswith(b"%PDF"))
        blanks = self.client.get(f"/conduct/{conduct_id}/pdf/blanks")
        self.assertTrue(blanks.data.startswith(b"%PDF"))
        self.assertNotIn("секретныйэталон".encode(), pdf.data)

        from urllib.parse import urlparse

        from app.models import Attempt

        with self.app.app_context():
            db.session.get(Conduct, conduct_id).team_limit = 3
            db.session.commit()
            paper_count_before = db.session.query(Attempt).count()
        added = self.client.post(
            f"/conduct/{conduct_id}/paper",
            data={"csrf": self.token(), "team_name": "Бумага"},
            follow_redirects=False,
        )
        self.assertEqual(added.status_code, 302, added.get_data(as_text=True))
        attempt_url = urlparse(added.headers["Location"]).path
        photo = self.client.post(
            attempt_url,
            data={"csrf": self.token(), "team_name": "Бумага", "photos": (BytesIO(tiny_jpeg()), "blank.jpg")},
            follow_redirects=True,
        )
        self.assertEqual(photo.status_code, 200)
        self.assertIn("Бумага", photo.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(db.session.query(Attempt).count(), paper_count_before + 1)

    def post_question(self, quiz_id, section_id, fields):
        data = MultiDict([("csrf", self.token()), ("section_id", str(section_id)), *fields])
        response = self.client.post(f"/quiz/{quiz_id}/questions/new?section={section_id}", data=data, follow_redirects=True)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:1000])
        self.assertNotIn("Нужен текст", response.get_data(as_text=True))

    def play_body(self, client, public, action):
        html = client.get(f"/q/{public}").get_data(as_text=True)
        return {"csrf": csrf_from(html), "action": action}


if __name__ == "__main__":
    unittest.main()

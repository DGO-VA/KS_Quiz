import os
import re
import tempfile
import unittest

from tests.test_flow import csrf_from


class ExamTemplateTest(unittest.TestCase):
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
        self.client.post("/login", data={"csrf": token, "password": "secret-pass"})

    def tearDown(self):
        from app.extensions import db

        with self.app.app_context():
            db.engine.dispose()
        self.tmp.cleanup()

    def token(self) -> str:
        return csrf_from(self.client.get("/").get_data(as_text=True))

    def test_template_opens_listening_without_a_switcher(self):
        created = self.client.post("/quiz/template/exam", data={"csrf": self.token()}, follow_redirects=True)
        html = created.get_data(as_text=True)
        self.assertIn("Аудирование", html)
        self.assertIn("Письменные задания", html)
        self.assertIn("Спикинг", html)
        self.assertIn('value="60"', html)
        quiz_id = re.search(r"/quiz/(\d+)", html).group(1)
        conduct = self.client.post(
            f"/quiz/{quiz_id}/conducts",
            data={"csrf": self.token(), "title": "Пробный", "mode": "free"},
            follow_redirects=True,
        )
        page = conduct.get_data(as_text=True)
        link = re.search(r"/q/([A-Za-z0-9_\-]+)", page)
        conduct_id = re.search(r"/conduct/(\d+)", page)
        self.assertIsNotNone(link, page[:800])
        self.assertIsNotNone(conduct_id, page[:800])
        token = link.group(1)
        self.client.post(f"/conduct/{conduct_id.group(1)}/action", data={"csrf": self.token(), "action": "open"})
        joined = self.client.post(
            f"/q/{token}",
            data={"csrf": self.token(), "action": "join", "team_name": "Север"},
            follow_redirects=True,
        )
        started = self.client.post(
            f"/q/{token}",
            data={"csrf": csrf_from(joined.get_data(as_text=True)), "action": "start"},
            follow_redirects=True,
        )
        play = started.get_data(as_text=True)
        self.assertIn("Весь экзамен", play)
        self.assertIn("не переключается", play)
        self.assertNotIn("data-task-switch", play)
        self.assertIn("Ответ во время аудирования, пауза 1", play)
        self.assertNotIn("Задание 1. Замените", play)

        from app.extensions import db
        from app.models import Section

        with self.app.app_context():
            speaking = db.session.query(Section).filter_by(flow="speak").one()
            self.assertEqual(speaking.duration_sec, 90 + 90 + 90 + 90 + 60 + 150 + 180)

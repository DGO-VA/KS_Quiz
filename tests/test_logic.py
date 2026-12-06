import unittest
from datetime import datetime, timedelta, timezone

from app.clock import locate
from app.stage import listen_clips, planned_duration, stage_at
from app.scoring import fold, points_of, question_max, score_question, tally


class ScoreTests(unittest.TestCase):
    def test_text_folds_yo_and_spaces(self):
        question = {"answer_kind": "text", "accepted": [{"text": "  Ёлка ", "points": 2}]}
        auto, review = score_question(question, text="елка")
        self.assertEqual(auto, 2)
        self.assertFalse(review)
        self.assertEqual(fold("Ё  Ж"), "е ж")

    def test_unknown_text_waits_for_a_person(self):
        question = {"answer_kind": "text", "accepted": [{"text": "Нева", "points": 1}]}
        auto, review = score_question(question, text="Волга")
        self.assertIsNone(auto)
        self.assertTrue(review)

    def test_empty_text_is_zero(self):
        question = {"answer_kind": "text", "accepted": [{"text": "Нева", "points": 1}]}
        auto, review = score_question(question, text="   ")
        self.assertEqual(auto, 0)
        self.assertFalse(review)

    def test_choices_do_not_go_below_zero(self):
        question = {
            "answer_kind": "multi",
            "choices": [{"id": 1, "points": 2}, {"id": 2, "points": -5}],
        }
        auto, review = score_question(question, selected=[1, 2])
        self.assertEqual(auto, 0)
        self.assertFalse(review)

    def test_single_keeps_one_choice(self):
        question = {"answer_kind": "single", "choices": [{"id": 5, "points": 3}, {"id": 6, "points": 0}]}
        auto, _review = score_question(question, selected=[6, 5])
        self.assertEqual(auto, 0)

    def test_audio_without_a_file_is_zero(self):
        question = {"answer_kind": "audio", "audio_max_points": 4}
        auto, review = score_question(question, has_audio=False)
        self.assertEqual((auto, review), (0, False))
        auto, review = score_question(question, has_audio=True)
        self.assertIsNone(auto)
        self.assertTrue(review)
        self.assertEqual(question_max(question), 4)

    def test_tally_skips_pending(self):
        class Row:
            def __init__(self, auto, manual, needs, reviewed):
                self.auto_points = auto
                self.manual_points = manual
                self.needs_review = needs
                self.reviewed = reviewed

        snapshot = {
            "sections": [
                {
                    "questions": [
                        {"id": 1, "answer_kind": "text", "accepted": [{"points": 2}]},
                        {"id": 2, "answer_kind": "audio", "audio_max_points": 5},
                    ]
                }
            ]
        }
        summary = tally(
            snapshot,
            {
                1: Row(None, None, True, False),
                2: Row(None, 4, True, True),
            },
        )
        self.assertEqual(summary["got"], 4)
        self.assertEqual(summary["pending"], 1)
        self.assertEqual(summary["max"], 7)
        self.assertIsNone(points_of(Row(None, None, True, False)))


class ClockTests(unittest.TestCase):
    def test_sections_follow_each_other(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        snapshot = {
            "sections": [
                {"id": 5, "duration_sec": 60, "questions": []},
                {"id": 6, "duration_sec": 120, "questions": []},
            ]
        }
        at_thirty = locate(snapshot, start, start + timedelta(seconds=30))
        self.assertEqual(at_thirty["section"]["id"], 5)
        self.assertEqual(at_thirty["remaining"], 30)
        later = locate(snapshot, start, start + timedelta(seconds=70), {"5": 30})
        self.assertEqual(later["phase"], "section")
        self.assertEqual(later["section"]["id"], 5)
        done = locate(snapshot, start, start + timedelta(seconds=200))
        self.assertEqual(done["phase"], "done")

    def test_listening_follows_the_audio_and_the_exam_cap_is_visible(self):
        section = {
            "id": 1,
            "flow": "listen",
            "duration_sec": 15,
            "questions": [
                {"id": 10, "media_sec": 10, "media": [{"kind": "audio"}]},
                {"id": 11, "media_sec": 0, "media": []},
                {"id": 12, "media_sec": 5, "media": [{"kind": "audio"}]},
            ],
        }
        self.assertEqual(planned_duration(section), 15)
        early = stage_at(section, 3)
        self.assertEqual(early["visible_ids"], [10, 11])
        self.assertTrue(early["play_audio"])
        later = stage_at(section, 12)
        self.assertEqual(later["visible_ids"], [12])
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        snapshot = {
            "exam_limit_sec": 30,
            "sections": [
                section,
                {"id": 2, "flow": "board", "duration_sec": 600, "questions": [{"id": 20}]},
            ],
        }
        inside = locate(snapshot, start, start + timedelta(seconds=4))
        self.assertEqual(inside["phase"], "section")
        self.assertEqual(inside["visible_ids"], [10, 11])
        self.assertEqual(inside["exam_remaining"], 26)
        capped = locate(snapshot, start, start + timedelta(seconds=31))
        self.assertEqual(capped["phase"], "done")

    def test_speaking_is_prep_then_record(self):
        section = {
            "id": 3,
            "flow": "speak",
            "duration_sec": 180,
            "questions": [
                {"id": 1, "prep_sec": 90, "answer_sec": 90, "play_with_record": False, "media": []},
            ],
        }
        self.assertEqual(stage_at(section, 10)["kind"], "prep")
        self.assertEqual(stage_at(section, 10)["record_ids"], [])
        spoken = stage_at(section, 100)
        self.assertEqual(spoken["kind"], "record")
        self.assertEqual(spoken["record_ids"], [1])
        self.assertEqual(listen_clips({"duration_sec": 8, "questions": [{"id": 1, "media": []}]})[0]["measured"], False)

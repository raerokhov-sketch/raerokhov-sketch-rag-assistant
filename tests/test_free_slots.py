"""Свободные окошки: расчёт окон из отчёта по занятости, CQG и бот."""

import json
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from datetime import date, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from quality_fixtures import facts_tk

from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content.free_slots import (
    GENERIC_MASTER_PHRASE,
    MAX_WINDOWS,
    BusyInterval,
    OccupancyReport,
    OccupancyReportError,
    build_free_slots_draft,
    build_free_slots_plan_row,
    load_schedule_for_day,
    select_free_windows,
)
from rag_assistant.content.post_source import build_free_slots_row, project_today
from rag_assistant.content.quality_gate import validate_post_draft

DAY = date(2026, 12, 17)
NEXT_DAY = date(2026, 12, 18)
CHAT_ID = 100
USER_ID = 1


def _report(
    day=DAY,
    masters=(),
    busy=(),
    *,
    open_time=time(9, 0),
    close_time=time(21, 0),
) -> OccupancyReport:
    return OccupancyReport(
        day=day,
        open_time=open_time,
        close_time=close_time,
        masters=tuple(masters),
        busy=tuple(BusyInterval(master=m, start=s, end=e) for m, s, e in busy),
    )


class OccupancySelectionTests(unittest.TestCase):
    def test_priority_evening_then_day_then_tomorrow_morning(self) -> None:
        today_report = _report(
            DAY,
            masters=("Анна", "Мария", "Ольга"),
            busy=(
                ("Анна", time(9, 0), time(11, 0)),
                ("Мария", time(12, 0), time(18, 0)),
                ("Ольга", time(12, 0), time(21, 0)),
            ),
        )
        tomorrow_report = _report(
            NEXT_DAY,
            masters=("Ольга",),
            busy=(("Ольга", time(9, 0), time(12, 0)),),
        )

        selection = select_free_windows(today_report, tomorrow_report)

        self.assertEqual(
            [window.master for window in selection.windows],
            ["Мария", "Анна", "Ольга"],
        )
        self.assertEqual(selection.windows[0].segment, "evening")
        self.assertEqual(selection.windows[1].label, "весь день")
        self.assertEqual(selection.windows[2].label, "12:00–14:00")

    def test_empty_day_creates_no_publication(self) -> None:
        today_report = _report(
            DAY,
            masters=("Анна",),
            busy=(("Анна", time(12, 0), time(21, 0)),),
        )

        selection = select_free_windows(today_report, None)
        draft = build_free_slots_draft("TK", today=DAY, today_report=today_report)

        self.assertFalse(selection.has_windows)
        self.assertIsNone(draft)
        self.assertIsNone(
            build_free_slots_plan_row("TK", today=DAY, today_report=today_report)
        )

    def test_only_tomorrow_morning_still_creates_post(self) -> None:
        tomorrow_report = _report(
            NEXT_DAY,
            masters=("Анна",),
            busy=(("Анна", time(9, 0), time(10, 0)),),
        )

        draft = build_free_slots_draft(
            "TK", today=DAY, tomorrow_report=tomorrow_report
        )

        self.assertIsNotNone(draft)
        self.assertIn("Завтра утром", draft.text)
        self.assertNotIn("Сегодня", draft.text)
        self.assertIn("10:00–14:00", draft.text)

    def test_more_than_three_windows_limited_to_three(self) -> None:
        masters = ("Анна", "Борис", "Вера", "Галина")
        today_report = _report(
            DAY,
            masters=masters,
            busy=tuple((name, time(12, 0), time(17, 0)) for name in masters),
        )

        selection = select_free_windows(today_report, None)
        draft = build_free_slots_draft("TK", today=DAY, today_report=today_report)

        self.assertEqual(len(selection.windows), MAX_WINDOWS)
        self.assertEqual(
            [window.master for window in selection.windows],
            ["Анна", "Борис", "Вера"],
        )
        self.assertNotIn("Галина", draft.text)

    def test_master_keeps_at_most_two_intervals(self) -> None:
        today_report = _report(
            DAY,
            masters=("Анна",),
            busy=(
                ("Анна", time(13, 0), time(14, 0)),
                ("Анна", time(15, 0), time(16, 0)),
                ("Анна", time(18, 0), time(19, 0)),
            ),
        )

        selection = select_free_windows(today_report, None)

        # Приоритет вечера: 19:00–21:00 раньше дневного 16:00–18:00.
        self.assertEqual(
            [window.label for window in selection.windows],
            ["19:00–21:00", "16:00–18:00"],
        )

    def test_slot_shorter_than_30_minutes_is_dropped(self) -> None:
        today_report = _report(
            DAY,
            masters=("Анна",),
            busy=(
                ("Анна", time(13, 0), time(14, 0)),
                ("Анна", time(14, 10), time(14, 40)),
            ),
        )

        selection = select_free_windows(today_report, None)

        self.assertEqual(
            [window.label for window in selection.windows],
            ["12:00–13:00", "14:40–21:00"],
        )

    def test_zero_load_master_is_not_named(self) -> None:
        today_report = _report(
            DAY,
            masters=("Анна", "Мария"),
            busy=(("Анна", time(18, 0), time(20, 0)),),
        )

        selection = select_free_windows(today_report, None)
        draft = build_free_slots_draft(
            "TK", today=DAY, today_report=today_report, facts=facts_tk()
        )

        self.assertEqual(selection.generic_sections, ("today",))
        self.assertEqual(today_report.zero_load_masters(), ("Мария",))
        self.assertEqual(today_report.workload_percent("Мария"), 0.0)
        self.assertNotIn("Мария", draft.text)
        self.assertIn(GENERIC_MASTER_PHRASE, draft.text)

    def test_full_day_label(self) -> None:
        today_report = _report(
            DAY,
            masters=("Анна",),
            busy=(("Анна", time(9, 0), time(11, 0)),),
        )

        selection = select_free_windows(today_report, None)
        draft = build_free_slots_draft("TK", today=DAY, today_report=today_report)

        self.assertEqual(selection.windows[0].label, "весь день")
        self.assertIn("весь день", draft.text)
        self.assertNotIn("12:00–21:00", draft.text)

    def test_service_details_never_leak_to_publication(self) -> None:
        today_report = _report(
            DAY,
            masters=("Анна", "Мария"),
            busy=(("Анна", time(12, 0), time(18, 0)),),
        )

        draft = build_free_slots_draft(
            "TK", today=DAY, today_report=today_report, facts=facts_tk()
        )
        lowered = draft.text.lower()

        for marker in ("%", "загруз", "занят", "минут", "0 %", "0%"):
            self.assertNotIn(marker, lowered)
        self.assertNotIn("Мария", draft.text)
        self.assertGreaterEqual(len(draft.text), 200)
        self.assertEqual(draft.format, "Свободные окошки")
        self.assertIn("Свободные окна уточняйте у администратора", draft.text)
        self.assertIn("#БьютиМенжинского", draft.hashtags)

    def test_non_salon_location_is_rejected(self) -> None:
        today_report = _report(DAY, masters=("Анна",), busy=())
        with self.assertRaises(ValueError):
            build_free_slots_draft("ZH_L", today=DAY, today_report=today_report)

    def test_build_free_slots_row(self) -> None:
        row = build_free_slots_row(
            "TK",
            date_value=DAY,
            free_slots_text="Сегодня:\n• Анна — 18:00–20:00",
        )

        self.assertEqual(row["location_id"], "TK")
        self.assertEqual(row["format"], "Свободные окошки")
        self.assertEqual(row["topic"], "Свободные окна")
        self.assertEqual(row["status"], "draft")
        self.assertEqual(row["plan_id"], "")
        self.assertEqual(row["date"], DAY.isoformat())
        self.assertIn("18:00–20:00", row["free_slots"])


class ScheduleLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.path = Path(self._temporary.name) / "schedule.json"

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _write(self, payload) -> None:
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    def test_loads_pair_of_days(self) -> None:
        self._write(
            {
                "schedule": [
                    {
                        "date": "2026-12-17",
                        "open": "09:00",
                        "close": "21:00",
                        "masters": ["Анна", "Мария"],
                        "busy": [
                            {"master": "Анна", "start": "09:00", "end": "11:00"}
                        ],
                    },
                    {
                        "date": "2026-12-18",
                        "open": "10:00",
                        "close": "20:00",
                        "masters": ["Анна"],
                        "busy": [],
                    },
                ]
            }
        )

        today_report, tomorrow_report = load_schedule_for_day(DAY, self.path)

        self.assertIsNotNone(today_report)
        self.assertIsNotNone(tomorrow_report)
        self.assertEqual(today_report.day, DAY)
        self.assertEqual(today_report.open_time, time(9, 0))
        self.assertEqual(today_report.masters, ("Анна", "Мария"))
        self.assertEqual(today_report.workload_percent("Анна"), 16.7)
        self.assertEqual(tomorrow_report.day, NEXT_DAY)
        self.assertEqual(tomorrow_report.zero_load_masters(), ("Анна",))

    def test_missing_file_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_schedule_for_day(DAY, Path(self._temporary.name) / "nope.json")

    def test_broken_schedule_raises_clear_error(self) -> None:
        self._write({"schedule": [{"date": "17.12.2026", "open": "9", "close": "21"}]})
        with self.assertRaises(OccupancyReportError):
            load_schedule_for_day(DAY, self.path)

        self._write({"unexpected": []})
        with self.assertRaises(OccupancyReportError):
            load_schedule_for_day(DAY, self.path)


class FreeSlotsQualityGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.today = project_today()
        self.facts = facts_tk()
        self.today_report = _report(
            self.today,
            masters=("Анна", "Борис"),
            busy=(
                ("Анна", time(9, 0), time(11, 0)),
                ("Борис", time(12, 0), time(18, 0)),
            ),
        )

    def _draft(self):
        return build_free_slots_draft(
            "TK",
            today=self.today,
            today_report=self.today_report,
            facts=self.facts,
        )

    def _row(self):
        return build_free_slots_plan_row(
            "TK", today=self.today, today_report=self.today_report
        )

    def test_confirmed_windows_pass_quality_gate(self) -> None:
        draft = self._draft()

        report = validate_post_draft(
            draft,
            plan_row=self._row(),
            facts=self.facts,
            today=self.today,
            with_judge=False,
        )

        self.assertEqual(
            report.decision,
            "approve",
            [f"{issue.code}: {issue.message}" for issue in report.issues],
        )
        self.assertFalse(
            any(issue.code == "format_not_allowed" for issue in report.issues)
        )
        hours_claims = [
            claim for claim in report.claim_checks if claim.claim_type == "hours"
        ]
        self.assertTrue(hours_claims)
        self.assertTrue(all(claim.confirmed for claim in hours_claims))

    def test_invented_time_is_rejected(self) -> None:
        draft = self._draft()
        broken = replace(draft, text=draft.text + "\n• Анна — 22:00–23:00")

        report = validate_post_draft(
            broken,
            plan_row=self._row(),
            facts=self.facts,
            today=self.today,
            with_judge=False,
        )

        self.assertNotEqual(report.decision, "approve")
        unconfirmed = [
            issue
            for issue in report.issues
            if issue.code == "unconfirmed_claim"
            and "22:00-23:00" in (issue.message or "")
        ]
        self.assertTrue(unconfirmed)

    def test_pressure_language_is_rejected(self) -> None:
        draft = self._draft()
        broken = replace(draft, text=draft.text + "\nТолько сегодня!")

        report = validate_post_draft(
            broken,
            plan_row=self._row(),
            facts=self.facts,
            today=self.today,
            with_judge=False,
        )

        self.assertNotEqual(report.decision, "approve")
        self.assertTrue(
            any(issue.code == "pressure_language" for issue in report.issues)
        )

    def test_missing_safe_phrase_is_reported(self) -> None:
        draft = self._draft()
        broken = replace(
            draft,
            text=draft.text.replace(
                "Свободные окна уточняйте у администратора", "Ждём вас"
            ),
            cta="Записаться можно у администратора.",
        )

        report = validate_post_draft(
            broken,
            plan_row=self._row(),
            facts=self.facts,
            today=self.today,
            with_judge=False,
        )

        self.assertTrue(
            any(
                issue.code == "free_slots_safe_phrase_missing"
                for issue in report.issues
            )
        )


def _message(text: str) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "text": text,
        }
    }


def _callback(data: str) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


class _FakeWriter:
    def __init__(self) -> None:
        self.client = None

    def read_plans(self):
        return []

    def read_publications(self):
        return []

    def find_plan_row(self, *args, **kwargs):
        return None

    def update_plan_link(self, *args, **kwargs):
        return True


def _free_slots_env():
    stack = ExitStack()
    stack.enter_context(
        patch(
            "rag_assistant.bot.handlers.validate_post_draft",
            return_value=SimpleNamespace(decision="approve", score=95.0, issues=[]),
        )
    )
    stack.enter_context(
        patch(
            "rag_assistant.bot.handlers.save_validation_report",
            return_value="report.json",
        )
    )
    stack.enter_context(
        patch("rag_assistant.bot.handlers.save_post_draft", return_value=None)
    )
    return stack


class BotFreeSlotsTests(unittest.TestCase):
    def _bot(self, loader) -> TelegramBot:
        return TelegramBot(
            writer_factory=lambda: _FakeWriter(),
            facts_factory=lambda location_id, platform="Telegram": facts_tk(),
            schedule_loader_factory=loader,
            allowed_user_ids=(USER_ID,),
        )

    @staticmethod
    def _enter_post(bot: TelegramBot, location_id: str) -> None:
        bot.handle(_callback("mode:post"))
        bot.handle(_callback(f"loc:{location_id}"))

    def _today_reports(self):
        today = project_today()
        report = _report(
            today,
            masters=("Анна",),
            busy=(("Анна", time(9, 0), time(11, 0)),),
        )
        return today, (report, None)

    def test_action_rejected_for_other_locations(self) -> None:
        def loader(day):
            raise AssertionError("Расписание не должно читаться для ZH_L")

        bot = self._bot(loader)
        self._enter_post(bot, "ZH_L")

        messages = bot.handle(_message("свободные окна на сегодня"))

        self.assertIn("только для локации", messages[0].text)

    def test_action_builds_draft_and_offers_approval(self) -> None:
        today, reports = self._today_reports()
        bot = self._bot(lambda day: reports)
        self._enter_post(bot, "TK")

        with _free_slots_env():
            messages = bot.handle(_message("Свободные окна на сегодня"))

        self.assertIn("Черновик поста", messages[0].text)
        self.assertIn("весь день", messages[0].text)
        self.assertIn("post:approve", str(messages[0].reply_markup))
        session = bot._sessions.get(CHAT_ID)
        self.assertIsNotNone(session.pending_post)
        self.assertEqual(session.pending_post.format, "Свободные окошки")
        self.assertEqual(session.pending_post.date, today.isoformat())

    def test_date_is_parsed_from_phrase(self) -> None:
        today = project_today()
        asked: list = []

        def loader(day):
            asked.append(day)
            return None, None

        bot = self._bot(loader)
        self._enter_post(bot, "TK")

        bot.handle(_message("свободные окна на завтра"))

        self.assertEqual(asked, [today + timedelta(days=1)])

    def test_missing_schedule_file_reports_without_crash(self) -> None:
        def loader(day):
            raise FileNotFoundError("schedule.json")

        bot = self._bot(loader)
        self._enter_post(bot, "TK")

        messages = bot.handle(_message("свободные окна на сегодня"))

        self.assertIn("Нет отчёта по занятости", messages[0].text)

    def test_broken_schedule_reports_without_crash(self) -> None:
        def loader(day):
            raise OccupancyReportError("битый JSON")

        bot = self._bot(loader)
        self._enter_post(bot, "TK")

        messages = bot.handle(_message("свободные окна на сегодня"))

        self.assertIn("Не удалось прочитать отчёт по занятости", messages[0].text)

    def test_empty_windows_do_not_create_publication(self) -> None:
        today = project_today()
        full_day_busy = _report(
            today,
            masters=("Анна",),
            busy=(("Анна", time(12, 0), time(21, 0)),),
        )
        bot = self._bot(lambda day: (full_day_busy, None))
        self._enter_post(bot, "TK")

        messages = bot.handle(_message("свободные окна на сегодня"))

        self.assertIn("публикация не создаётся", messages[0].text)
        self.assertIsNone(bot._sessions.get(CHAT_ID).pending_post)


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from quality_fixtures import facts_tk, valid_post_tk

from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content.assistant import Reply
from rag_assistant.content.drafts import ContentPlanDraft
from rag_assistant.content.safety import Issue

CHAT_ID = 100
USER_ID = 1


def _message(text: str, user_id: int = USER_ID) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": user_id},
            "text": text,
        }
    }


def _callback(data: str, user_id: int = USER_ID) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": user_id},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _plan_row(date_value: str, *, topic: str = "Тема плана") -> dict[str, str]:
    return {
        "plan_id": f"plan-smoke-{date_value}",
        "location_id": "TK",
        "period_start": date_value,
        "period_end": date_value,
        "date": date_value,
        "day_of_week": "Понедельник",
        "format": "Пост",
        "topic": topic,
        "idea": "Идея",
        "free_slots": "",
        "status": "draft",
        "publication_id": "",
        "notes": "",
    }


def _plan_draft(row: dict[str, str]) -> ContentPlanDraft:
    return ContentPlanDraft(
        location_id=row["location_id"],
        period_start=row["period_start"],
        period_end=row["period_end"],
        date=row["date"],
        day_of_week=row["day_of_week"],
        format=row["format"],
        topic=row["topic"],
        idea=row["idea"],
        free_slots=row["free_slots"],
        notes="",
    )


class FakeAssistant:
    def __init__(self, row: dict[str, str], *, critical: bool = False) -> None:
        self.row = row
        self.critical = critical
        self.calls: list[tuple] = []

    def _plan_issues(self):
        if not self.critical:
            return ()
        return (
            Issue(
                code="pressure_language",
                severity="critical",
                message="Недопустимая формулировка давления",
            ),
        )

    def plan(
        self,
        location_id,
        start=None,
        days=7,
        *,
        previous_topics=(),
        regen_nonce=0,
        extra_instruction="",
    ):
        self.calls.append(("plan", location_id, days))
        return Reply(
            mode="plan",
            location_id=location_id,
            text="Контент-план",
            status="Требует правки" if self.critical else "Готов к проверке",
            issues=self._plan_issues(),
            plan_drafts=(_plan_draft(self.row),),
        )

    def ideas(self, location_id, source_plan=None, goal=None):
        self.calls.append(("ideas", location_id))
        return Reply(
            mode="ideas",
            location_id=location_id,
            text="Идеи по плану",
            status="Готов к проверке",
        )

    def quick(self, location_id, request):
        self.calls.append(("quick", location_id, request))
        return Reply(
            mode="quick",
            location_id=location_id,
            text="Быстрый ответ",
            status="Готов к проверке",
        )

    def post(self, location_id, text, visual_description=""):
        self.calls.append(("post", location_id))
        return Reply(
            mode="post",
            location_id=location_id,
            text="Готовый пост",
            status="Готов к проверке",
        )


class FakeWriter:
    def __init__(self, row: dict[str, str]) -> None:
        self.row = row
        self.appended_plans: list[tuple] = []
        self.publications: list[dict] = []

    def read_plans(self):
        return [self.row]

    def find_plan_row(self, plan_id, date="", topic=""):
        return self.row if plan_id == self.row["plan_id"] else None

    def read_publications(self):
        return []

    def append_plans(self, drafts):
        drafts = tuple(drafts)
        self.appended_plans.append(drafts)
        return SimpleNamespace(
            sheet="12_Контент-планы",
            created=tuple(draft.plan_id for draft in drafts),
            skipped=(),
            verified=True,
            rows_total=len(drafts),
        )

    def append_publication(self, record):
        self.publications.append(record)
        return SimpleNamespace(
            sheet="11_Реестр публикаций",
            created=(record["publication_id"],),
            skipped=(),
            verified=True,
            rows_total=1,
        )

    def update_plan_link(self, *args, **kwargs):
        return True

    def delete_plans(self, plan_ids):
        return len(plan_ids)


class BotSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.reports = Path(self._temporary.name)
        self.patch_handler_report = patch(
            "rag_assistant.bot.handlers.save_validation_report",
            return_value=self.reports / "preview.json",
        )
        self.patch_writer_report = patch(
            "rag_assistant.content.sheet_writer.save_validation_report",
            return_value=self.reports / "approve.json",
        )
        self.patch_handler_report.start()
        self.patch_writer_report.start()

    def tearDown(self) -> None:
        self.patch_handler_report.stop()
        self.patch_writer_report.stop()
        self._temporary.cleanup()

    def _generate(self, plan_row, **kwargs):
        return valid_post_tk(
            plan_id=plan_row["plan_id"],
            date=plan_row["date"],
            topic=plan_row["topic"],
            title=plan_row["topic"],
        )

    def _bot(self, row, *, critical=False):
        self.writer = FakeWriter(row)
        self.assistant = FakeAssistant(row, critical=critical)
        return TelegramBot(
            self.assistant,
            writer_factory=lambda: self.writer,
            post_generator_factory=lambda: self._generate,
            facts_factory=lambda location_id, platform="Telegram": facts_tk(),
            allowed_user_ids=(USER_ID,),
        )

    def _plan_preview(self, bot):
        bot.handle(_callback("mode:plan"))
        bot.handle(_callback("loc:TK"))
        return bot.handle(_callback("period:7"))

    def _post_preview(self, bot):
        bot.handle(_callback("mode:draft"))
        bot.handle(_callback("loc:TK"))
        return bot.handle(_callback(f"gp:{self.writer.row['plan_id']}"))

    def test_plan_preview_save_writes_and_resets(self) -> None:
        row = _plan_row("2026-12-08")
        bot = self._bot(row)

        preview = self._plan_preview(bot)
        self.assertTrue(preview)
        saved = bot.handle(_callback("plan:save"))

        self.assertTrue(self.writer.appended_plans)
        self.assertIn("План сохранён", saved[0].text)
        session = bot._sessions.get(CHAT_ID)
        self.assertIsNone(session.mode)
        self.assertIsNone(session.location_id)

    def test_plan_critical_shows_code_and_message(self) -> None:
        row = _plan_row("2026-12-08")
        bot = self._bot(row, critical=True)

        preview = self._plan_preview(bot)

        text = "\n".join(item.text for item in preview)
        self.assertIn("pressure_language", text)
        self.assertIn("Недопустимая формулировка давления", text)
        self.assertEqual(self.writer.appended_plans, [])

    def test_ideas_and_quick_modes(self) -> None:
        row = _plan_row("2026-12-08")
        bot = self._bot(row)

        bot.handle(_callback("mode:ideas"))
        bot.handle(_callback("loc:TK"))
        ideas = bot.handle(_message("План"))
        self.assertIn("Идеи по плану", ideas[0].text)

        bot.handle(_callback("mode:quick"))
        bot.handle(_callback("loc:TK"))
        quick = bot.handle(_message("Что предложить?"))
        self.assertIn("Быстрый ответ", quick[0].text)

    def test_cancel_plan_and_post(self) -> None:
        row = _plan_row("2026-12-08")
        bot = self._bot(row)
        self._plan_preview(bot)
        canceled = bot.handle(_callback("plan:cancel"))
        self.assertIn("отмен", canceled[0].text.lower())
        self.assertIsNone(bot._sessions.get(CHAT_ID).mode)

        self._post_preview(bot)
        canceled_post = bot.handle(_callback("post:cancel"))
        self.assertIn("отмен", canceled_post[0].text.lower())
        self.assertEqual(self.writer.publications, [])

    def test_post_generate_validate_approve_future(self) -> None:
        row = _plan_row((date.today() + timedelta(days=5)).isoformat())
        bot = self._bot(row)

        preview = self._post_preview(bot)
        self.assertIn("CQG: approve", preview[0].text)
        approved = bot.handle(_callback("post:approve"))

        self.assertTrue(self.writer.publications)
        self.assertIn("Пост утверждён", approved[0].text)
        self.assertIsNone(bot._sessions.get(CHAT_ID).mode)

    def test_post_past_date_is_not_approved(self) -> None:
        row = _plan_row((date.today() - timedelta(days=2)).isoformat())
        bot = self._bot(row)

        preview = self._post_preview(bot)
        self.assertIn("CQG: needs_revision", preview[0].text)
        result = bot.handle(_callback("post:approve"))

        self.assertEqual(self.writer.publications, [])
        self.assertIn("невозможно", result[0].text)


if __name__ == "__main__":
    unittest.main()

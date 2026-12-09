import unittest
from types import SimpleNamespace
from unittest.mock import patch

from quality_fixtures import PLAN_TK, facts_tk, plan_row, valid_post_tk

from rag_assistant.bot.handlers import ACCESS_DENIED_TEXT, TelegramBot

CHAT_ID = 100
USER_ID = 1
PLAN_ROW = {**plan_row(PLAN_TK), "status": "draft"}


def callback_update(data: str, user_id: int = USER_ID) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": user_id},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


class FakeWriter:
    def __init__(self, rows=None) -> None:
        self.rows = list(rows or [])
        self.publications = []

    def read_plans(self):
        return list(self.rows)

    def find_plan_row(self, plan_id, date="", topic=""):
        for row in self.rows:
            if row.get("plan_id") == plan_id:
                return row
        return None

    def append_publication(self, record):
        self.publications.append(record)
        return SimpleNamespace(created=(record["publication_id"],))

    def update_plan_link(self, *args, **kwargs):
        return True


def _report(decision: str = "approve"):
    return SimpleNamespace(
        decision=decision,
        score=95.0,
        issues=[],
        errors=lambda: [],
        warnings=lambda: [],
    )


class BotGeneratePostTests(unittest.TestCase):
    def setUp(self) -> None:
        self.writer = FakeWriter([PLAN_ROW])
        self.calls: list = []
        self.report = _report()
        self.approved: list = []

    def _generate(self, plan_row_value, **kwargs):
        self.calls.append((plan_row_value, kwargs))
        return valid_post_tk(
            plan_id=PLAN_ROW["plan_id"],
            date=PLAN_ROW["date"],
            topic=PLAN_ROW["topic"],
        )

    def _bot(self, writer=None, allowed=(USER_ID,)):
        return TelegramBot(
            writer_factory=lambda: writer or self.writer,
            post_generator_factory=lambda: self._generate,
            facts_factory=lambda location_id, platform="Telegram": facts_tk(),
            allowed_user_ids=allowed,
        )

    def _open_preview(self, bot):
        bot.handle(callback_update("mode:draft"))
        bot.handle(callback_update("loc:TK"))
        return bot.handle(callback_update(f"gp:{PLAN_ROW['plan_id']}"))

    def test_preview_and_approve(self) -> None:
        bot = self._bot()
        with patch(
            "rag_assistant.bot.handlers.validate_post_draft",
            return_value=self.report,
        ), patch(
            "rag_assistant.bot.handlers.save_validation_report",
            return_value="report.json",
        ), patch(
            "rag_assistant.bot.handlers.approve_post",
            side_effect=lambda draft, writer, **kwargs: (
                self.approved.append((draft, writer)) or {"publication_id": "pub-1"}
            ),
        ):
            preview = self._open_preview(bot)
            result = bot.handle(callback_update("post:approve"))

        self.assertTrue(preview)
        self.assertIn("Черновик поста", preview[0].text)
        self.assertTrue(self.approved)
        self.assertIn("Пост утверждён", result[0].text)

    def test_preview_has_no_approve_for_rejected(self) -> None:
        self.report = _report("rejected")
        bot = self._bot()
        with patch(
            "rag_assistant.bot.handlers.validate_post_draft",
            return_value=self.report,
        ), patch(
            "rag_assistant.bot.handlers.save_validation_report",
            return_value="report.json",
        ):
            preview = self._open_preview(bot)
            result = bot.handle(callback_update("post:approve"))

        self.assertNotIn("post:approve", str(preview[-1].reply_markup))
        self.assertIn("невозможно", result[0].text)
        self.assertEqual(self.approved, [])

    def test_regen_creates_new_draft_call(self) -> None:
        bot = self._bot()
        with patch(
            "rag_assistant.bot.handlers.validate_post_draft",
            return_value=self.report,
        ), patch(
            "rag_assistant.bot.handlers.save_validation_report",
            return_value="report.json",
        ):
            self._open_preview(bot)
            result = bot.handle(callback_update("post:regen"))

        self.assertEqual(len(self.calls), 2)
        self.assertIn("CQG: approve", result[0].text)

    def test_disallowed_user_cannot_approve(self) -> None:
        bot = self._bot(allowed=(USER_ID,))
        with patch(
            "rag_assistant.bot.handlers.validate_post_draft",
            return_value=self.report,
        ), patch(
            "rag_assistant.bot.handlers.save_validation_report",
            return_value="report.json",
        ):
            self._open_preview(bot)
            result = bot.handle(callback_update("post:approve", user_id=2))

        self.assertEqual(result[0].text, ACCESS_DENIED_TEXT)
        self.assertEqual(self.approved, [])

    def test_no_draft_plans_falls_back_to_text_mode(self) -> None:
        writer = FakeWriter([])
        bot = self._bot(writer=writer)
        bot.handle(callback_update("mode:draft"))

        result = bot.handle(callback_update("loc:TK"))

        self.assertIn("Нет draft-планов", result[0].text)


if __name__ == "__main__":
    unittest.main()

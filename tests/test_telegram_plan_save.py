import unittest

from rag_assistant.bot.handlers import ACCESS_DENIED_TEXT, TelegramBot
from rag_assistant.content.drafts import ContentPlanDraft
from rag_assistant.content.safety import Issue
from rag_assistant.sheets.errors import PlanDateConflict, PlanDateConflictError
from rag_assistant.sheets.writer import WriteOutcome

CHAT_ID = 100
USER_ID = 1


def message_update(text: str, user_id: int = USER_ID) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": user_id},
            "text": text,
        }
    }


def callback_update(data: str, user_id: int = USER_ID) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": user_id},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _drafts() -> tuple[ContentPlanDraft, ...]:
    return tuple(
        ContentPlanDraft(
            location_id="TK",
            period_start="2026-12-04",
            period_end="2026-12-10",
            date=f"2026-12-{4 + index:02d}",
            day_of_week="Пятница",
            format="Пост" if index % 2 == 0 else "Сторис-серия",
            topic=f"Тема {index}",
            idea="Идея",
            free_slots="Свободные окна уточняйте у администратора",
        )
        for index in range(7)
    )


class FakeAssistant:
    def __init__(
        self,
        *,
        blocked: bool = False,
        issue_code: str | None = None,
        warning: bool = False,
    ) -> None:
        self.blocked = blocked
        self.issue_code = issue_code or ("no_facts" if blocked else None)
        self.warning = warning
        self.calls = []

    def plan(self, location_id, start=None, days=7):
        from rag_assistant.content.assistant import Reply

        self.calls.append((location_id, start, days))
        issues = []
        if self.issue_code:
            issues.append(
                Issue(
                    code=self.issue_code,
                    severity="critical",
                    message="Критическое замечание плана",
                )
            )
        if self.warning:
            issues.append(
                Issue(
                    code="plan_warning",
                    severity="warning",
                    message="Предупреждение плана",
                )
            )
        return Reply(
            mode="plan",
            location_id=location_id,
            text="Контент-план",
            status="Готов к проверке",
            issues=tuple(issues),
            plan_drafts=_drafts(),
        )


class FakeWriter:
    def __init__(self, *, conflict: bool = False) -> None:
        self.conflict = conflict
        self.appended: list[tuple] = []
        self.deleted: list[str] = []

    def append_plans(self, drafts):
        if self.conflict:
            self.conflict = False
            raise PlanDateConflictError(
                [
                    PlanDateConflict(
                        location_id="TK",
                        date="2026-12-04",
                        existing_plan_id="old-plan",
                        new_plan_id=drafts[0].plan_id,
                    )
                ]
            )
        drafts = tuple(drafts)
        self.appended.append(drafts)
        return WriteOutcome(
            sheet="12_Контент-планы",
            created=tuple(draft.plan_id for draft in drafts),
            verified=True,
            rows_total=len(drafts),
        )

    def delete_plans(self, plan_ids):
        self.deleted.extend(plan_ids)
        return len(plan_ids)


class PlanSaveFlowTests(unittest.TestCase):
    def _bot(self, writer=None, *, allowed=(USER_ID,), blocked=False, issue_code=None, warning=False):
        self.assistant = FakeAssistant(
            blocked=blocked, issue_code=issue_code, warning=warning
        )
        self.writer = writer or FakeWriter()
        return TelegramBot(
            self.assistant,
            writer_factory=lambda: self.writer,
            allowed_user_ids=allowed,
        )

    def test_plan_preview_then_callback_save(self) -> None:
        bot = self._bot()
        bot.handle(callback_update("mode:plan"))
        bot.handle(callback_update("loc:TK"))
        preview = bot.handle(callback_update("period:7"))

        self.assertTrue(
            any("Сохранить план" in str(item.reply_markup) for item in preview)
        )
        saved = bot.handle(callback_update("plan:save"))

        self.assertTrue(self.writer.appended)
        self.assertEqual(len(self.writer.appended[0]), 7)
        self.assertIn("План сохранён", saved[0].text)

    def test_save_plan_command_works(self) -> None:
        bot = self._bot()
        bot.handle(callback_update("mode:plan"))
        bot.handle(callback_update("loc:TK"))
        bot.handle(callback_update("period:7"))

        saved = bot.handle(message_update("сохрани план"))

        self.assertTrue(self.writer.appended)
        self.assertIn("План сохранён", saved[0].text)

    def test_cancel_does_not_write(self) -> None:
        bot = self._bot()
        bot.handle(callback_update("mode:plan"))
        bot.handle(callback_update("loc:TK"))
        bot.handle(callback_update("period:7"))

        result = bot.handle(callback_update("plan:cancel"))

        self.assertEqual(self.writer.appended, [])
        self.assertIn("отменено", result[0].text.lower())

    def test_critical_plan_blocks_save(self) -> None:
        bot = self._bot(blocked=True)
        bot.handle(callback_update("mode:plan"))
        bot.handle(callback_update("loc:TK"))
        preview = bot.handle(callback_update("period:7"))

        saved = bot.handle(callback_update("plan:save"))

        self.assertTrue(
            any("Сохранение недоступно" in item.text for item in preview)
        )
        self.assertEqual(self.writer.appended, [])
        self.assertIn("Нет плана", saved[0].text)

    def test_other_critical_does_not_claim_missing_facts(self) -> None:
        bot = self._bot(issue_code="pressure_language")
        bot.handle(callback_update("mode:plan"))
        bot.handle(callback_update("loc:TK"))
        preview = bot.handle(callback_update("period:7"))

        preview_text = "\n".join(item.text for item in preview)
        self.assertNotIn("нет профиля локации", preview_text)
        self.assertIn("План не записан", preview_text)
        self.assertIn("pressure_language", preview_text)
        self.assertIn("Критическое замечание плана", preview_text)
        self.assertIn("Перегенерировать план", str(preview[-1].reply_markup))
        self.assertEqual(self.writer.appended, [])

        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.mode, "plan")
        self.assertEqual(session.location_id, "TK")
        self.assertFalse(session.awaiting_plan_confirmation)

        regenerated = bot.handle(callback_update("plan:regen"))
        self.assertEqual(len(self.assistant.calls), 2)
        self.assertIn("План не записан", regenerated[0].text)

    def test_preview_separates_critical_and_warnings(self) -> None:
        bot = self._bot(issue_code="pressure_language", warning=True)
        bot.handle(callback_update("mode:plan"))
        bot.handle(callback_update("loc:TK"))
        preview = bot.handle(callback_update("period:7"))

        text = "\n".join(item.text for item in preview)
        self.assertIn("Критические замечания:", text)
        self.assertIn("pressure_language", text)
        self.assertIn("Предупреждения:", text)
        self.assertIn("plan_warning", text)
        self.assertIn("Критическое замечание плана", text)
        self.assertIn("Предупреждение плана", text)

    def test_location_facts_missing_blocks_save(self) -> None:
        bot = self._bot(issue_code="location_facts_missing")
        bot.handle(callback_update("mode:plan"))
        bot.handle(callback_update("loc:TK"))
        preview = bot.handle(callback_update("period:7"))

        self.assertTrue(
            any("нет профиля локации" in item.text for item in preview)
        )
        self.assertEqual(self.writer.appended, [])
        self.assertIn("Перегенерировать план", str(preview[-1].reply_markup))

    def test_disallowed_user_cannot_save(self) -> None:
        bot = self._bot(allowed=(USER_ID,))
        bot.handle(callback_update("mode:plan", user_id=2))
        bot.handle(callback_update("loc:TK", user_id=2))

        denied = bot.handle(callback_update("plan:save", user_id=2))

        self.assertEqual(denied[0].text, ACCESS_DENIED_TEXT)
        self.assertEqual(self.writer.appended, [])

    def test_conflict_can_replace(self) -> None:
        writer = FakeWriter(conflict=True)
        bot = self._bot(writer=writer)
        bot.handle(callback_update("mode:plan"))
        bot.handle(callback_update("loc:TK"))
        bot.handle(callback_update("period:7"))

        conflict = bot.handle(callback_update("plan:save"))
        self.assertIn("уже есть план", conflict[0].text)
        replaced = bot.handle(callback_update("plan:conflict_replace"))

        self.assertEqual(writer.deleted, ["old-plan"])
        self.assertTrue(writer.appended)
        self.assertIn("План сохранён", replaced[0].text)


if __name__ == "__main__":
    unittest.main()

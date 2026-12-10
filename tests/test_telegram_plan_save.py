import unittest
from datetime import date, timedelta
from unittest.mock import patch

from rag_assistant.bot.handlers import ACCESS_DENIED_TEXT, TelegramBot
from rag_assistant.content.drafts import ContentPlanDraft
from rag_assistant.content.plan_editor import PlanEditError, apply_plan_edit
from rag_assistant.content.safety import Issue
from rag_assistant.content.validators import WEEKDAY_NAMES, build_schedule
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


def _drafts(start: date | None = None, days: int = 7) -> tuple[ContentPlanDraft, ...]:
    start = start or date(2026, 12, 4)
    schedule = {slot.date: slot.formation for slot in build_schedule("TK", start, days)}
    drafts = []
    for offset in range(days):
        current = start + timedelta(days=offset)
        drafts.append(
            ContentPlanDraft(
                location_id="TK",
                period_start=start.isoformat(),
                period_end=(start + timedelta(days=days - 1)).isoformat(),
                date=current.isoformat(),
                day_of_week=WEEKDAY_NAMES[current.weekday()],
                format=schedule[current],
                topic=f"Тема {offset}",
                idea="Идея",
                free_slots="Свободные окна уточняйте у администратора",
            )
        )
    return tuple(drafts)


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
        from rag_assistant.content.assistant import Reply

        self.calls.append((location_id, start, days))
        issues = []
        if self.issue_code:
            issues.append(
                Issue(
                    code=self.issue_code,
                    severity="critical",
                    message="Критическое замечание плана",
                    fragment="Скидка 20% на всё",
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
            plan_drafts=_drafts(start, days),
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


class FakeFacts:
    """Минимальный объект фактов для повторной валидации плана."""

    has_no_promotions = False

    def promotion_names(self) -> list[str]:
        return ["Акция на уход за волосами"]


class PlanSessionAndEditTests(unittest.TestCase):
    def _bot(self, writer=None, *, allowed=(USER_ID,), issue_code=None, warning=False, llm=None):
        self.assistant = FakeAssistant(issue_code=issue_code, warning=warning)
        self.writer = writer or FakeWriter()
        factory = (lambda: llm) if llm is not None else None
        return TelegramBot(
            self.assistant,
            writer_factory=lambda: self.writer,
            facts_factory=lambda location_id, platform="Telegram": FakeFacts(),
            plan_edit_llm_factory=factory,
            allowed_user_ids=allowed,
        )

    def _preview(self, bot):
        bot.handle(callback_update("mode:plan"))
        bot.handle(callback_update("loc:TK"))
        return bot.handle(callback_update("period:7"))

    def test_blocked_plan_keeps_session_and_drafts(self) -> None:
        bot = self._bot(issue_code="pressure_language")
        self._preview(bot)

        session = bot._sessions.get(CHAT_ID)

        self.assertEqual(session.mode, "plan")
        self.assertEqual(session.location_id, "TK")
        self.assertTrue(session.pending_plans)
        self.assertEqual(len(session.pending_plans), 7)
        self.assertIsNotNone(session.pending_period_start)
        self.assertIsNotNone(session.pending_period_end)
        self.assertFalse(session.awaiting_plan_confirmation)
        self.assertTrue(session.pending_plan_issues)

    def test_blocked_plan_has_edit_regenerate_cancel(self) -> None:
        bot = self._bot(issue_code="pressure_language")
        preview = self._preview(bot)

        markup = str(preview[-1].reply_markup)
        self.assertIn("plan:edit", markup)
        self.assertIn("plan:regen", markup)
        self.assertIn("plan:cancel", markup)
        self.assertIn("Исправить", markup)

    def test_plan_edit_swaps_rows(self) -> None:
        bot = self._bot(issue_code="pressure_language")
        self._preview(bot)
        before = bot._sessions.get(CHAT_ID).pending_plans

        result = bot.handle(message_update("Поменяй местами 3 и 4"))
        after = bot._sessions.get(CHAT_ID).pending_plans

        self.assertEqual(after[2].topic, before[3].topic)
        self.assertEqual(after[3].topic, before[2].topic)
        self.assertEqual(after[2].date, before[2].date)
        self.assertIn("Правка применена", result[0].text)

    def test_plan_edit_removes_promotion_in_row(self) -> None:
        bot = self._bot(issue_code="pressure_language")
        self._preview(bot)
        session = bot._sessions.get(CHAT_ID)
        drafts = list(session.pending_plans)
        drafts[4] = ContentPlanDraft.from_dict(
            {**drafts[4].to_dict(), "idea": "Акция -20% на уход. Мастер подберёт."}
        )
        session.pending_plans = tuple(drafts)

        bot.handle(message_update("Убери акцию в пункте 5"))
        updated = bot._sessions.get(CHAT_ID).pending_plans

        self.assertNotIn("акция", updated[4].idea.lower())
        self.assertTrue(self.writer.appended == [])

    def test_plan_edit_revalidates_promotion(self) -> None:
        bot = self._bot()
        self._preview(bot)
        session = bot._sessions.get(CHAT_ID)
        self.assertTrue(session.awaiting_plan_confirmation)

        session.pending_plans = tuple(
            ContentPlanDraft.from_dict(
                {
                    **draft.to_dict(),
                    "idea": "Скидка на уход 30%" if index == 0 else draft.idea,
                }
            )
            for index, draft in enumerate(session.pending_plans)
        )
        result = bot.handle(message_update("Поменяй местами 1 и 2"))
        session = bot._sessions.get(CHAT_ID)
        text = "\n".join(item.text for item in result)

        self.assertIn("unconfirmed_promotion", text)
        self.assertFalse(session.awaiting_plan_confirmation)
        self.assertTrue(session.pending_plans)
        self.assertEqual(self.writer.appended, [])

    def test_plan_edit_llm_cannot_bypass_promotion_check(self) -> None:
        def llm(system: str, user: str, temperature: float) -> str:
            return '{"rows": [{"index": 1, "idea": "Скидка на уход 50%"}]}'

        bot = self._bot(llm=llm)
        self._preview(bot)

        result = bot.handle(message_update("Перепиши первый пункт"))
        text = "\n".join(item.text for item in result)
        session = bot._sessions.get(CHAT_ID)

        self.assertIn("unconfirmed_promotion", text)
        self.assertFalse(session.awaiting_plan_confirmation)
        self.assertTrue(session.pending_plans)
        self.assertEqual(self.writer.appended, [])

    def test_plan_cancel_resets_session(self) -> None:
        bot = self._bot(issue_code="pressure_language")
        self._preview(bot)

        bot.handle(callback_update("plan:cancel"))
        session = bot._sessions.get(CHAT_ID)

        self.assertIsNone(session.mode)
        self.assertEqual(session.pending_plans, ())
        self.assertFalse(session.awaiting_plan_edit)

    def test_successful_save_resets_session(self) -> None:
        bot = self._bot()
        self._preview(bot)

        saved = bot.handle(callback_update("plan:save"))
        session = bot._sessions.get(CHAT_ID)

        self.assertIn("План сохранён", saved[0].text)
        self.assertIsNone(session.mode)
        self.assertEqual(session.pending_plans, ())

    def test_plan_edit_valid_returns_save_button(self) -> None:
        bot = self._bot()
        self._preview(bot)
        self.assertTrue(bot._sessions.get(CHAT_ID).awaiting_plan_confirmation)

        result = bot.handle(message_update("Поменяй местами 1 и 2"))
        session = bot._sessions.get(CHAT_ID)
        markup = str(result[-1].reply_markup)

        self.assertIn("plan:save", markup)
        self.assertIn("Сохранить план", markup)
        self.assertTrue(session.awaiting_plan_confirmation)
        self.assertEqual(session.pending_plans[0].topic, "Тема 1")
        self.assertEqual(session.pending_plans[1].topic, "Тема 0")

    def test_plan_edit_with_promo_blocks_save_with_fragment(self) -> None:
        def llm(system: str, user: str, temperature: float) -> str:
            return '{"rows": [{"index": 1, "idea": "Скидка на уход 50%"}]}'

        bot = self._bot(llm=llm)
        self._preview(bot)

        result = bot.handle(message_update("Добавь акцию в первый пункт"))
        session = bot._sessions.get(CHAT_ID)
        text = "\n".join(item.text for item in result)
        markup = str(result[-1].reply_markup)

        self.assertIn("unconfirmed_promotion", text)
        self.assertIn("фраза:", text)
        self.assertIn("Скидка на уход 50%", text)
        self.assertFalse(session.awaiting_plan_confirmation)
        self.assertNotIn("plan:save", markup)
        self.assertEqual(self.writer.appended, [])

    def test_plan_edit_promo_in_topic_clears_issue(self) -> None:
        bot = self._bot()
        self._preview(bot)
        session = bot._sessions.get(CHAT_ID)
        drafts = list(session.pending_plans)
        drafts[4] = ContentPlanDraft.from_dict(
            {
                **drafts[4].to_dict(),
                "topic": "Специальные предложения на снеки",
                "idea": "Расскажите о снеках к напитку",
            }
        )
        session.pending_plans = tuple(drafts)

        result = bot.handle(message_update("Убери акцию в пункте 5"))
        session = bot._sessions.get(CHAT_ID)
        text = "\n".join(item.text for item in result)

        self.assertNotIn("unconfirmed_promotion", text)
        self.assertIn("Правка применена", text)
        self.assertEqual(session.pending_plans[4].topic.lower(), "снеки")
        self.assertTrue(session.awaiting_plan_confirmation)
        self.assertIn("plan:save", str(result[-1].reply_markup))

    def test_plan_edit_no_promo_reports_no_change(self) -> None:
        bot = self._bot()
        self._preview(bot)
        before = bot._sessions.get(CHAT_ID).pending_plans

        result = bot.handle(message_update("Убери акцию в пункте 5"))
        session = bot._sessions.get(CHAT_ID)
        text = "\n".join(item.text for item in result)

        self.assertIn("пункте 5 не найдена. Нужна замена пункта", text)
        self.assertNotIn("Правка применена", text)
        self.assertEqual(session.pending_plans, before)
        self.assertEqual(self.writer.appended, [])

    def test_plan_edit_llm_error_keeps_session(self) -> None:
        def llm(system: str, user: str, temperature: float) -> str:
            raise RuntimeError("no network")

        bot = self._bot(llm=llm)
        self._preview(bot)
        before = bot._sessions.get(CHAT_ID).pending_plans

        result = bot.handle(message_update("Замени пункт 3"))
        session = bot._sessions.get(CHAT_ID)
        text = "\n".join(item.text for item in result)

        self.assertIn("Правка не применена", text)
        self.assertIn("LLM", text)
        self.assertEqual(session.pending_plans, before)
        self.assertEqual(session.mode, "plan")
        self.assertEqual(self.writer.appended, [])

    def test_regenerate_slot_via_bot(self) -> None:
        def llm(system: str, user: str, temperature: float) -> str:
            return '{"topic": "Снеки к напитку", "idea": "Подборка снеков"}'

        bot = self._bot(llm=llm)
        self._preview(bot)
        before = bot._sessions.get(CHAT_ID).pending_plans

        result = bot.handle(message_update("Замени пункт 3"))
        session = bot._sessions.get(CHAT_ID)
        text = "\n".join(item.text for item in result)

        self.assertIn("Правка применена", text)
        self.assertEqual(session.pending_plans[2].topic, "Снеки к напитку")
        self.assertEqual(session.pending_plans[2].date, before[2].date)
        self.assertEqual(session.pending_plans[2].format, before[2].format)
        self.assertTrue(session.awaiting_plan_confirmation)

    def test_preview_shows_promotion_fragment(self) -> None:
        bot = self._bot(issue_code="unconfirmed_promotion")
        preview = self._preview(bot)
        text = "\n".join(item.text for item in preview)

        self.assertIn("unconfirmed_promotion", text)
        self.assertIn("фраза: «Скидка 20% на всё»", text)


if __name__ == "__main__":
    unittest.main()

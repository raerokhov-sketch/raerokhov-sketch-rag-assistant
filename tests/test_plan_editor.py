import unittest
from datetime import date, timedelta

from rag_assistant.content.drafts import ContentPlanDraft
from rag_assistant.content.plan_editor import (
    PlanEditError,
    apply_plan_edit,
    has_meaningful_text,
    validate_plan_drafts,
)
from rag_assistant.content.validators import (
    WEEKDAY_NAMES,
    build_schedule,
    validate_confirmed_promotions,
)

START = date(2026, 12, 4)


def _drafts(days: int = 7) -> list[ContentPlanDraft]:
    schedule = {slot.date: slot.formation for slot in build_schedule("TK", START, days)}
    drafts = []
    for offset in range(days):
        current = START + timedelta(days=offset)
        drafts.append(
            ContentPlanDraft(
                location_id="TK",
                period_start=START.isoformat(),
                period_end=(START + timedelta(days=days - 1)).isoformat(),
                date=current.isoformat(),
                day_of_week=WEEKDAY_NAMES[current.weekday()],
                format=schedule[current],
                topic=f"Тема {offset}",
                idea=f"Идея {offset}",
                free_slots="Свободные окна уточняйте у администратора",
            )
        )
    return drafts


class _FactsStub:
    """Факты без подтверждённых акций."""

    has_no_promotions = False

    def promotion_names(self) -> list[str]:
        return ["Акция на уход за волосами"]


class PlanEditorTests(unittest.TestCase):
    def test_swap_keeps_dates_and_plan_ids(self) -> None:
        drafts = _drafts()
        before = [(draft.date, draft.plan_id, draft.topic) for draft in drafts]

        edited = apply_plan_edit(drafts, "Поменяй местами 3 и 4")

        self.assertEqual(edited[0].date, before[0][0])
        self.assertEqual(edited[2].date, before[2][0])
        self.assertEqual(edited[2].topic, before[3][2])
        self.assertEqual(edited[3].topic, before[2][2])
        self.assertEqual(edited[2].plan_id, before[2][1])
        self.assertEqual(edited[3].plan_id, before[3][1])

    def test_remove_item(self) -> None:
        edited = apply_plan_edit(_drafts(), "Убери пункт 2")

        self.assertEqual(len(edited), 6)
        self.assertNotIn("Тема 1", [draft.topic for draft in edited])

    def test_remove_promotion_keeps_other_text(self) -> None:
        drafts = _drafts()
        drafts[4] = ContentPlanDraft.from_dict(
            {
                **drafts[4].to_dict(),
                "idea": "Акция -20% на уход. Мастер подберёт средство.",
            }
        )

        edited = apply_plan_edit(drafts, "Убери акцию в пункте 5")

        self.assertNotIn("акция", edited[4].idea.lower())
        self.assertIn("мастер подберёт средство", edited[4].idea.lower())

    def test_remove_promotion_marks_empty_idea(self) -> None:
        drafts = _drafts()
        drafts[4] = ContentPlanDraft.from_dict(
            {**drafts[4].to_dict(), "idea": "Акция -20% на уход."}
        )

        edited = apply_plan_edit(drafts, "Убери акцию в пункте 5")

        self.assertFalse(has_meaningful_text(edited[4].idea))
        self.assertIn("перегенерации", edited[4].notes)

    def test_unknown_instruction_raises(self) -> None:
        with self.assertRaises(PlanEditError):
            apply_plan_edit(_drafts(), "Сделай красиво")

    def test_out_of_range_raises(self) -> None:
        with self.assertRaises(PlanEditError):
            apply_plan_edit(_drafts(), "Убери пункт 99")

    def test_llm_edit_is_applied(self) -> None:
        def llm(system: str, user: str, temperature: float) -> str:
            return '{"rows": [{"index": 1, "topic": "Новая тема"}]}'

        edited = apply_plan_edit(_drafts(), "Перепиши первый пункт", llm=llm)

        self.assertEqual(edited[0].topic, "Новая тема")

    def test_llm_edit_cannot_bypass_promotion_check(self) -> None:
        def llm(system: str, user: str, temperature: float) -> str:
            return '{"rows": [{"index": 1, "idea": "Скидка на уход 50%"}]}'

        edited = apply_plan_edit(_drafts(), "Добавь акцию", llm=llm)
        issues = validate_plan_drafts(
            edited, location_id="TK", start=START, days=7, facts=_FactsStub()
        )

        self.assertIn("unconfirmed_promotion", [issue.code for issue in issues])
        self.assertTrue(any(issue.critical for issue in issues))

    def test_empty_emoji_idea_is_rejected(self) -> None:
        drafts = _drafts()
        drafts[1] = ContentPlanDraft.from_dict(
            {**drafts[1].to_dict(), "idea": "🙂🙂"}
        )

        issues = validate_plan_drafts(
            drafts, location_id="TK", start=START, days=7
        )

        self.assertIn("empty_plan_idea", [issue.code for issue in issues])

    def test_unconfirmed_promotion_has_fragment(self) -> None:
        issues = validate_confirmed_promotions(
            "Акция на уход за волосами до конца недели. Запишитесь.",
            ["Подарок к стрижке"],
        )

        self.assertEqual(len(issues), 1)
        self.assertIn("акция на", issues[0].fragment.lower())


if __name__ == "__main__":
    unittest.main()

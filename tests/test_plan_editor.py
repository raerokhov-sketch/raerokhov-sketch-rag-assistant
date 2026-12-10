import unittest
from datetime import date, timedelta

from rag_assistant.content.drafts import ContentPlanDraft
from rag_assistant.content.facts import Facts
from rag_assistant.content.modes import plan_request
from rag_assistant.content.plan_editor import (
    PlanEditError,
    PlanNoChangeError,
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
ZH_START = date(2026, 12, 10)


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


def _zh_drafts(days: int = 7, tag: str = "Тема") -> list[ContentPlanDraft]:
    drafts: list[ContentPlanDraft] = []
    for index, slot in enumerate(build_schedule("ZH_L", ZH_START, days)):
        drafts.append(
            ContentPlanDraft(
                location_id="ZH_L",
                period_start=ZH_START.isoformat(),
                period_end=(ZH_START + timedelta(days=days - 1)).isoformat(),
                date=slot.date.isoformat(),
                day_of_week=WEEKDAY_NAMES[slot.date.weekday()],
                format=slot.formation,
                topic=f"{tag} {index}",
                idea=f"Идея {index}",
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

    def test_remove_promotion_neutralizes_topic(self) -> None:
        drafts = _drafts()
        drafts[4] = ContentPlanDraft.from_dict(
            {
                **drafts[4].to_dict(),
                "topic": "Специальные предложения на снеки",
                "idea": "Расскажите о снеках к напитку",
            }
        )
        before = validate_plan_drafts(
            drafts, location_id="TK", start=START, days=7, facts=_FactsStub()
        )
        self.assertIn("unconfirmed_promotion", [issue.code for issue in before])

        edited = apply_plan_edit(drafts, "Убери акцию в пункте 5")

        self.assertEqual(edited[4].topic.lower(), "снеки")
        after = validate_plan_drafts(
            edited, location_id="TK", start=START, days=7, facts=_FactsStub()
        )
        self.assertNotIn("unconfirmed_promotion", [issue.code for issue in after])

    def test_remove_promotion_without_promo_raises_no_change(self) -> None:
        drafts = _drafts()
        drafts[4] = ContentPlanDraft.from_dict(
            {**drafts[4].to_dict(), "topic": "Снеки", "idea": "Снеки к напитку"}
        )

        with self.assertRaises(PlanNoChangeError) as ctx:
            apply_plan_edit(drafts, "Убери акцию в пункте 5")

        self.assertIn("пункте 5 не найдена. Нужна замена пункта", str(ctx.exception))

    def test_regenerate_slot_keeps_date_and_format(self) -> None:
        def llm(system: str, user: str, temperature: float) -> str:
            return '{"topic": "Снеки к напитку", "idea": "Подборка снеков"}'

        drafts = _drafts()
        edited = apply_plan_edit(
            drafts,
            "Замени пункт 3",
            llm=llm,
            facts=_FactsStub(),
            location_id="TK",
        )

        self.assertEqual(edited[2].topic, "Снеки к напитку")
        self.assertEqual(edited[2].date, drafts[2].date)
        self.assertEqual(edited[2].format, drafts[2].format)
        self.assertIn("перегенерирован", edited[2].notes)

    def test_regenerate_slot_alternative_phrasing(self) -> None:
        def llm(system: str, user: str, temperature: float) -> str:
            return '{"topic": "Напитки для вечера", "idea": "Идея вечера"}'

        edited = apply_plan_edit(
            _drafts(),
            "Придумай другую тему для пункта 2",
            llm=llm,
            facts=_FactsStub(),
            location_id="TK",
        )

        self.assertEqual(edited[1].topic, "Напитки для вечера")

    def test_regenerate_slot_without_llm_raises(self) -> None:
        with self.assertRaises(PlanEditError):
            apply_plan_edit(_drafts(), "Замени пункт 3")

    def test_regenerate_slot_llm_error_raises(self) -> None:
        def llm(system: str, user: str, temperature: float) -> str:
            raise RuntimeError("no network")

        with self.assertRaises(PlanEditError) as ctx:
            apply_plan_edit(_drafts(), "Замени пункт 3", llm=llm)

        self.assertIn("LLM", str(ctx.exception))

    def test_weekday_instruction_targets_matching_date(self) -> None:
        drafts = _zh_drafts()
        prompts: list[str] = []

        def llm(system: str, user: str, temperature: float) -> str:
            prompts.append(user)
            return (
                '{"rows": [{"index": 5, "topic": "Раки к пиву"}, '
                '{"index": 2, "topic": "Пост про раков"}]}'
            )

        edited = apply_plan_edit(drafts, "в пятницу пост про раков", llm=llm)

        self.assertEqual(edited[1].date, "2026-12-11")
        self.assertEqual(edited[1].day_of_week, "Пятница")
        self.assertEqual(edited[1].topic, "Пост про раков")
        self.assertEqual(edited[4].topic, "Тема 4")
        self.assertIn("index=2", prompts[0])

    def test_weekday_with_multiple_rows_requires_number(self) -> None:
        def llm(system: str, user: str, temperature: float) -> str:
            return '{"rows": [{"index": 1, "topic": "Тема"}]}'

        with self.assertRaises(PlanEditError) as ctx:
            apply_plan_edit(_zh_drafts(days=14), "в пятницу пост", llm=llm)

        self.assertIn("несколько строк", str(ctx.exception))

    def test_weekday_edit_without_llm_raises(self) -> None:
        with self.assertRaises(PlanEditError) as ctx:
            apply_plan_edit(_zh_drafts(), "в пятницу пост про раков")

        self.assertIn("LLM", str(ctx.exception))

    def test_plan_drafts_flag_policy_stock_claim(self) -> None:
        drafts = _zh_drafts()
        drafts[0] = ContentPlanDraft.from_dict(
            {**drafts[0].to_dict(), "topic": "Раки уже в продаже"}
        )

        issues = validate_plan_drafts(
            drafts,
            location_id="ZH_L",
            start=ZH_START,
            days=7,
            stock_markers=("уже в продаже",),
        )

        self.assertIn("unverified_availability", [issue.code for issue in issues])
        self.assertTrue(any(issue.critical for issue in issues))

    def test_plan_prompt_includes_topic_notes_verbatim(self) -> None:
        note = (
            "Что подготовить или проверить: "
            "Публиковать только после подтверждения поставки"
        )
        facts = Facts(
            location_id="ZH_L",
            topics=(
                {
                    "entity_id": "X-1",
                    "entity_name": "Тема поступления",
                    "category": "Рубрика",
                    "notes": (note,),
                },
            ),
        )

        request = plan_request(
            facts, build_schedule("ZH_L", ZH_START, 7), ZH_START, 7
        )

        self.assertIn(note, request)

    def test_plan_prompt_includes_extra_instruction(self) -> None:
        request = plan_request(
            Facts(location_id="ZH_L"),
            build_schedule("ZH_L", ZH_START, 7),
            ZH_START,
            7,
            extra_instruction="в пятницу пост про раков",
        )

        self.assertIn("Пожелание владельца", request)
        self.assertIn("в пятницу пост про раков", request)

    def test_unconfirmed_promotion_has_fragment(self) -> None:
        issues = validate_confirmed_promotions(
            "Акция на уход за волосами до конца недели. Запишитесь.",
            ["Подарок к стрижке"],
        )

        self.assertEqual(len(issues), 1)
        self.assertIn("акция на", issues[0].fragment.lower())


if __name__ == "__main__":
    unittest.main()

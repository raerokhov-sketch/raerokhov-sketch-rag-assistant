import unittest
from datetime import date

from rag_assistant.content.facts import Facts
from rag_assistant.content.post_prompt import (
    CATALOG_MISS_RULE,
    PUBLICATION_TIME_RULE,
    SUPPLY_CONFIRMATION_RULE,
    TEMPLATES_WARNING,
    build_post_prompt,
    collect_prompt_facts,
    parse_valid_until,
    supply_note_required,
)

POST_DATE = date(2026, 12, 8)
PLAN = {
    "plan_id": "plan-TK-2026-12-08-test",
    "location_id": "TK",
    "date": "2026-12-08",
    "format": "Пост",
    "topic": "Уход за волосами",
    "idea": "Пилинг",
    "status": "draft",
}


def _facts(**overrides) -> Facts:
    values = {
        "location_id": "TK",
        "profile": {
            "address": "Москва, ул. Менжинского, 27",
            "hours": "10:00–22:00",
            "phone": "+7(985) 333-08-69",
            "booking_url": "https://n1411846.yclients.ru",
        },
        "services": (
            {"entity_name": "Женская стрижка", "price_value": 950, "is_active": True},
            {"entity_name": "Пилинг для лица", "price_value": 3200, "is_active": False, "service_status": "Скоро"},
        ),
        "products": (),
        "promotions": (
            {"entity_name": "Первый визит", "promo_available": True, "valid_until": "31.12.2027"},
            {"entity_name": "Осенняя акция", "promo_available": True, "valid_until": "07.12.2026"},
            {"entity_name": "Без даты", "promo_available": True, "valid_until": "не указано"},
        ),
        "cta": ("Запишитесь через онлайн-запись.",),
        "hashtags": (("#БьютиМенжинского", "TK"), ("#Крафт", "")),
        "season_note": "Дата: 08.12.2026, сезон: зима.",
    }
    values.update(overrides)
    return Facts(**values)


class PostPromptTests(unittest.TestCase):
    def test_parse_valid_until_supports_year_and_short_format(self) -> None:
        self.assertEqual(
            parse_valid_until("31.12.2027", post_date=POST_DATE),
            date(2027, 12, 31),
        )
        self.assertEqual(
            parse_valid_until("31.12", post_date=POST_DATE),
            date(2026, 12, 31),
        )
        self.assertIsNone(parse_valid_until("не указано", post_date=POST_DATE))

    def test_promotions_filtered_by_post_date_and_warnings(self) -> None:
        prepared = collect_prompt_facts(
            PLAN, _facts(), platform="Telegram", today=POST_DATE
        )

        names = [row["entity_name"] for row in prepared.promotions]
        self.assertIn("Первый визит", names)
        self.assertNotIn("Осенняя акция", names)
        self.assertNotIn("Без даты", names)
        self.assertTrue(any("не удалось разобрать" in item for item in prepared.warnings))

    def test_short_valid_until_format_is_included(self) -> None:
        facts = _facts(
            promotions=(
                {
                    "entity_name": "Короткая акция",
                    "promo_available": True,
                    "valid_until": "31.12",
                },
            )
        )
        prepared = collect_prompt_facts(
            PLAN, facts, platform="Telegram", today=POST_DATE
        )

        self.assertEqual(
            [row["entity_name"] for row in prepared.promotions],
            ["Короткая акция"],
        )

    def test_promotion_filter_uses_post_date_not_today(self) -> None:
        facts = _facts(
            promotions=(
                {
                    "entity_name": "Акция до 07.12",
                    "promo_available": True,
                    "valid_until": "07.12.2026",
                },
                {
                    "entity_name": "Акция до 09.12",
                    "promo_available": True,
                    "valid_until": "09.12.2026",
                },
            )
        )
        prepared = collect_prompt_facts(
            PLAN,
            facts,
            platform="Telegram",
            today=date(2026, 12, 1),
        )

        names = [row["entity_name"] for row in prepared.promotions]
        self.assertNotIn("Акция до 07.12", names)
        self.assertIn("Акция до 09.12", names)

    def test_inactive_service_not_in_prompt(self) -> None:
        system, user = build_post_prompt(
            PLAN, _facts(), platform="Telegram", today=POST_DATE
        )

        self.assertIn("Женская стрижка", user)
        self.assertNotIn("Пилинг для лица", user)
        self.assertIn("не генерируй изображение", system)

    def test_other_location_facts_not_in_prompt(self) -> None:
        facts = _facts(
            products=({"entity_name": "IPA Starovar", "price_value": 350},),
        )
        _system, user = build_post_prompt(
            PLAN, facts, platform="Telegram", today=POST_DATE
        )

        self.assertNotIn("IPA Starovar", user)

    def test_phone_and_site_constraints_in_prompt(self) -> None:
        system, user = build_post_prompt(
            PLAN, _facts(), platform="Telegram", today=POST_DATE
        )

        self.assertIn("+7(985) 333-08-69", user)
        self.assertIn("онлайн-запись", user)
        self.assertIn("не упоминать «сайт»", system)
        self.assertIn("visual_description", system)
        self.assertIn("не генерируй изображение", user)
        self.assertIn("один конкретный кадр", system)

    def test_prompt_forbids_invented_publication_datetime(self) -> None:
        system, _user = build_post_prompt(
            PLAN, _facts(), platform="Telegram", today=POST_DATE
        )

        self.assertIn(PUBLICATION_TIME_RULE, system)

    def test_catalog_miss_rule_and_warning(self) -> None:
        system, _user = build_post_prompt(
            PLAN,
            _facts(),
            platform="Telegram",
            today=POST_DATE,
            catalog_miss=True,
        )
        prepared = collect_prompt_facts(
            PLAN,
            _facts(),
            platform="Telegram",
            today=POST_DATE,
            catalog_miss=True,
        )

        self.assertIn(CATALOG_MISS_RULE, system)
        self.assertTrue(
            any("В каталоге не найдено" in item for item in prepared.warnings)
        )

    def test_supply_rule_and_markers_in_prompt(self) -> None:
        system, user = build_post_prompt(
            PLAN,
            _facts(),
            platform="Telegram",
            today=POST_DATE,
            require_supply_note=True,
            supply_markers=("в наличии", "свежие"),
        )

        self.assertIn(SUPPLY_CONFIRMATION_RULE, system)
        self.assertIn("свежие", system)
        self.assertIn(SUPPLY_CONFIRMATION_RULE, user)

    def test_topics_from_knowledge_base_in_prompt(self) -> None:
        facts = _facts(
            topics=(
                {
                    "entity_name": "Зимний уход",
                    "notes": ("Подготовить поставку",),
                },
            )
        )
        _system, user = build_post_prompt(
            PLAN, facts, platform="Telegram", today=POST_DATE
        )

        self.assertIn("Темы и подсказки из базы знаний:", user)
        self.assertIn("Зимний уход", user)
        self.assertIn("Подготовить поставку", user)

    def test_supply_note_required_by_plan_note_or_topic_notes(self) -> None:
        facts = _facts(
            topics=(
                {
                    "entity_name": "Уход за волосами",
                    "notes": ("подтверждение поставки",),
                },
            )
        )

        self.assertTrue(
            supply_note_required(
                {**PLAN, "notes": "подтвердить поставку"}, facts, ("поставк",)
            )
        )
        self.assertTrue(supply_note_required(PLAN, facts, ("поставк",)))
        self.assertFalse(
            supply_note_required({**PLAN, "notes": ""}, _facts(), ("поставк",))
        )

    def test_empty_templates_adds_warning(self) -> None:
        prepared = collect_prompt_facts(
            PLAN, _facts(), platform="Telegram", today=POST_DATE
        )

        self.assertIn(TEMPLATES_WARNING, prepared.warnings)


if __name__ == "__main__":
    unittest.main()

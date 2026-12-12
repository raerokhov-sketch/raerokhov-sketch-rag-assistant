import unittest
from datetime import date
from unittest.mock import patch

from rag_assistant.content.facts import Facts, assess_request_coverage
from rag_assistant.knowledge.search import KnowledgeHit
from rag_assistant.content.post_prompt import (
    CATALOG_MISS_RULE,
    DISCLAIMER_LAYOUT_RULE,
    PROMO_NO_PRODUCTS_RULE,
    PROMO_VERBATIM_RULE,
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


class ProductsSelectionTests(unittest.TestCase):
    PLAN_ZH = {
        "plan_id": "plan-ZH-2026-12-08-test",
        "location_id": "ZH_L",
        "date": "2026-12-08",
        "format": "Пост",
        "topic": "Креветки к пиву",
        "idea": "Креветки",
        "status": "draft",
    }
    PRODUCTS = (
        {"entity_name": "Сидр тестовый", "price_value": 200, "unit": "л."},
        {
            "entity_name": "Креветки сушёные тестовые",
            "price_value": 145,
            "unit": "кг.",
            "category": "Закуска",
        },
        {
            "entity_name": "Креветка Северная тестовая",
            "price_value": 2500,
            "unit": "кг.",
            "category": "Закуска",
        },
        {"entity_name": "Веник тестовый", "price_value": 700, "unit": "шт."},
    )

    def _facts(self) -> Facts:
        return _facts(location_id="ZH_L", products=self.PRODUCTS, promotions=())

    def test_topic_products_come_first_and_forms_are_matched(self) -> None:
        prepared = collect_prompt_facts(
            self.PLAN_ZH, self._facts(), platform="Telegram", today=POST_DATE
        )

        names = [row["entity_name"] for row in prepared.products]
        self.assertEqual(
            sorted(names[:2]),
            sorted(
                ["Креветка Северная тестовая", "Креветки сушёные тестовые"]
            ),
        )

    def test_selection_is_deterministic_and_limited(self) -> None:
        from rag_assistant.content.post_prompt import select_products

        first = select_products(self.PLAN_ZH, self._facts().products, limit=2)
        second = select_products(self.PLAN_ZH, self._facts().products, limit=2)

        self.assertEqual(
            [row["entity_name"] for row in first],
            [row["entity_name"] for row in second],
        )
        self.assertEqual(len(first), 2)

    def test_unit_with_trailing_dot_is_rendered_without_dot(self) -> None:
        system, user = build_post_prompt(
            self.PLAN_ZH, self._facts(), platform="Telegram", today=POST_DATE
        )

        self.assertIn("145 ₽/кг", user)
        self.assertNotIn("145 ₽/кг.", user)

    def test_iso_valid_until_is_supported(self) -> None:
        self.assertEqual(
            parse_valid_until("2027-03-31", post_date=POST_DATE), date(2027, 3, 31)
        )
        self.assertEqual(
            parse_valid_until("2027-03-31T00:00:00", post_date=POST_DATE),
            date(2027, 3, 31),
        )

    def test_other_date_formats_are_supported(self) -> None:
        self.assertEqual(
            parse_valid_until("31/12/2027", post_date=POST_DATE), date(2027, 12, 31)
        )
        self.assertEqual(
            parse_valid_until("31-12-2027", post_date=POST_DATE), date(2027, 12, 31)
        )
        self.assertEqual(
            parse_valid_until("31.12.27", post_date=POST_DATE), date(2027, 12, 31)
        )
        self.assertEqual(
            parse_valid_until("31 декабря 2027", post_date=POST_DATE),
            date(2027, 12, 31),
        )
        self.assertEqual(
            parse_valid_until("31 декабря", post_date=POST_DATE), date(2026, 12, 31)
        )

    def test_promotion_with_iso_date_is_included(self) -> None:
        facts = _facts(
            location_id="ZH_L",
            promotions=(
                {
                    "entity_name": "Акция с ISO",
                    "promo_available": True,
                    "valid_until": "2027-03-31",
                },
            ),
        )

        prepared = collect_prompt_facts(
            self.PLAN_ZH, facts, platform="Telegram", today=POST_DATE
        )

        self.assertEqual(
            [row["entity_name"] for row in prepared.promotions], ["Акция с ISO"]
        )
        self.assertFalse(
            any("не удалось разобрать" in item for item in prepared.warnings)
        )

    def test_expired_iso_promotion_is_excluded(self) -> None:
        facts = _facts(
            location_id="ZH_L",
            promotions=(
                {
                    "entity_name": "Истёкшая акция",
                    "promo_available": True,
                    "valid_until": "2026-11-30",
                },
            ),
        )

        prepared = collect_prompt_facts(
            self.PLAN_ZH, facts, platform="Telegram", today=POST_DATE
        )

        self.assertEqual(prepared.promotions, ())
        self.assertTrue(
            any("истекла" in item for item in prepared.warnings)
        )

    def test_unparsable_date_warning_lists_formats(self) -> None:
        facts = _facts(
            location_id="ZH_L",
            promotions=(
                {
                    "entity_name": "Без даты",
                    "promo_available": True,
                    "valid_until": "по договорённости",
                },
            ),
        )

        prepared = collect_prompt_facts(
            self.PLAN_ZH, facts, platform="Telegram", today=POST_DATE
        )

        self.assertTrue(
            any("поддержаны форматы" in item for item in prepared.warnings)
        )

    def test_promotion_block_shows_human_date(self) -> None:
        facts = _facts(
            location_id="ZH_L",
            promotions=(
                {
                    "entity_name": "Акция с ISO",
                    "promo_available": True,
                    "valid_until": "2027-03-31",
                },
            ),
        )

        _system, user = build_post_prompt(
            self.PLAN_ZH, facts, platform="Telegram", today=POST_DATE
        )

        self.assertIn("Действует до: 31.03.2027", user)
        self.assertNotIn("2027-03-31", user)

    def test_facts_context_shows_human_valid_until(self) -> None:
        facts = _facts(
            promotions=(
                {
                    "entity_name": "Акция с ISO",
                    "promo_available": True,
                    "valid_until": "2027-12-31",
                },
                {
                    "entity_name": "Акция с датой-ячейкой",
                    "promo_available": True,
                    "valid_until": "2027-12-31 00:00:00",
                },
            ),
        )

        context = facts.context()

        self.assertIn("Акция с ISO (до 31.12.2027)", context)
        self.assertIn("Акция с датой-ячейкой (до 31.12.2027)", context)
        self.assertNotIn("2027-12-31", context)
        self.assertNotIn("00:00:00", context)


class PromotionIdeaTests(unittest.TestCase):
    """Акционная идея: полный блок акций, без каталога товаров."""

    PLAN = {
        "plan_id": "plan-ZH-2026-12-08-promo",
        "location_id": "ZH_L",
        "date": "2026-12-08",
        "format": "Пост",
        "topic": "Пост про акции",
        "idea": "Акции и скидки для гостей",
        "status": "draft",
    }
    PROMOTIONS = (
        {
            "entity_name": "От 3 литров пенного дешевле",
            "promo_available": True,
            "valid_until": "2027-12-31",
            "conditions": "Скидка 10%",
            "restrictions": "При одновременной покупке 3 литров разливного пива",
        },
        {
            "entity_name": "Экономия при предзаказе",
            "promo_available": True,
            "valid_until": "2027-12-31",
            "conditions": "Скидка 10%",
            "restrictions": "При заказе ящика пива за 7 дней",
        },
    )
    PRODUCTS = ({"entity_name": "IPA Starovar", "price_value": 350, "unit": "л."},)

    def _facts(self) -> Facts:
        return _facts(
            location_id="ZH_L",
            products=self.PRODUCTS,
            promotions=self.PROMOTIONS,
        )

    def test_prompt_has_full_promotions_without_catalog(self) -> None:
        system, user = build_post_prompt(
            self.PLAN, self._facts(), platform="Telegram", today=POST_DATE
        )

        self.assertIn("От 3 литров пенного дешевле", user)
        self.assertIn("Экономия при предзаказе", user)
        self.assertEqual(user.count("Условия: Скидка 10%"), 2)
        self.assertEqual(user.count("Действует до: 31.12.2027"), 2)
        self.assertIn("При одновременной покупке 3 литров разливного пива", user)
        self.assertNotIn("В каталоге не найдено", user)
        self.assertNotIn("IPA Starovar", user)
        self.assertNotIn("350 ₽", user)
        self.assertIn(PROMO_VERBATIM_RULE, system)
        self.assertIn(PROMO_NO_PRODUCTS_RULE, system)
        self.assertIn(DISCLAIMER_LAYOUT_RULE, system)
        self.assertNotIn(CATALOG_MISS_RULE, system)

    def test_promo_idea_ignores_catalog_miss_flag(self) -> None:
        prepared = collect_prompt_facts(
            self.PLAN,
            self._facts(),
            platform="Telegram",
            today=POST_DATE,
            catalog_miss=True,
        )

        self.assertTrue(prepared.promo_intent)
        self.assertEqual(len(prepared.promotions), 2)
        self.assertEqual(prepared.products, ())
        self.assertFalse(
            any("В каталоге не найдено" in warning for warning in prepared.warnings)
        )
        self.assertFalse(
            any("Нет активных услуг/товаров" in warning for warning in prepared.warnings)
        )

    def test_coverage_for_promo_idea_checks_promotions_sheet(self) -> None:
        hits = [
            KnowledgeHit(
                text="",
                distance=0.0,
                metadata={
                    "promo_available": True,
                    "valid_until": "2027-12-31",
                    "entity_name": "Экономия при предзаказе",
                },
            )
        ]
        with (
            patch(
                "rag_assistant.content.facts.find_by_metadata", return_value=hits
            ) as find,
            patch("rag_assistant.content.facts.search_knowledge") as search,
        ):
            coverage = assess_request_coverage(
                "пост про акции", "ZH_L", collection=object()
            )

        self.assertTrue(coverage.covered)
        self.assertEqual(coverage.best_entity, "Экономия при предзаказе")
        self.assertEqual(find.call_args.kwargs["sheet_key"], "promotions")
        search.assert_not_called()

    def test_coverage_without_promotions_is_not_covered(self) -> None:
        with patch("rag_assistant.content.facts.find_by_metadata", return_value=[]):
            coverage = assess_request_coverage(
                "акции и скидки", "ZH_L", collection=object()
            )

        self.assertFalse(coverage.covered)


class SupplyNoteTests(unittest.TestCase):
    PLAN = {
        "plan_id": "plan-TK-2026-12-08-test",
        "location_id": "TK",
        "date": "2026-12-08",
        "format": "Пост",
        "topic": "Ассортимент к выходным",
        "idea": "Ассортимент",
        "status": "draft",
    }

    def _facts(self, notes: str) -> Facts:
        return _facts(
            topics=(
                {
                    "entity_name": "Чего не хватает в ассортименте",
                    "notes": (notes,),
                },
            )
        )

    def test_negated_note_does_not_require_confirmation(self) -> None:
        facts = self._facts("Не обещать поставку по итогам опроса")

        self.assertFalse(supply_note_required(self.PLAN, facts, ("поставк",)))

    def test_positive_note_still_requires_confirmation(self) -> None:
        facts = self._facts("Публиковать после подтверждения поставки")

        self.assertTrue(supply_note_required(self.PLAN, facts, ("поставк",)))

    def test_generic_word_does_not_link_topic(self) -> None:
        facts = _facts(
            location_id="ZH_L",
            topics=(
                {
                    "entity_name": "Магазин у дома",
                    "notes": ("Подтвердить поставку",),
                },
            ),
        )
        plan = {
            "plan_id": "",
            "location_id": "ZH_L",
            "date": "2026-12-08",
            "format": "Пост",
            "topic": "Магазин к выходным",
            "idea": "Магазин",
            "status": "draft",
        }

        self.assertFalse(supply_note_required(plan, facts, ("поставк",)))


if __name__ == "__main__":
    unittest.main()

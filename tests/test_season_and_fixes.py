import unittest
from datetime import date

from rag_assistant.content.calendar import (
    check_season,
    sanitize_season,
    season_context,
    season_of,
)
from rag_assistant.content.entities import (
    find_unknown_products,
    replace_unknown_entities,
    sanitize_unknown_products,
)
from rag_assistant.content.facts import Facts
from rag_assistant.content.safety import check_text, sanitize_text
from rag_assistant.content.validators import validate_cta, validate_entities
from rag_assistant.knowledge.locations import LOCATION_TK, LOCATION_ZH_L

WINTER_DAY = date(2026, 12, 1)
SUMMER_DAY = date(2026, 7, 1)
NAMES = [
    "Женская стрижка (длина до 25 см)",
    "Веник для бани дубовый",
    "Пиво «Старовар Безалкогольное 0%»",
]
CATEGORIES = ["Стрижки и укладки", "закуска", "баня", "Булылки/банки", "розлив"]


class SeasonTests(unittest.TestCase):
    def test_december_is_winter(self) -> None:
        self.assertEqual(season_of(WINTER_DAY), "зима")
        self.assertEqual(season_of(SUMMER_DAY), "лето")

    def test_season_context_contains_date_and_season(self) -> None:
        note = season_context(WINTER_DAY)

        self.assertIn("01.12.2026", note)
        self.assertIn("зима", note)

    def test_summer_words_in_winter_are_reported(self) -> None:
        issues = check_season("Летний уход за волосами и жара", WINTER_DAY)

        self.assertTrue(issues)
        self.assertEqual(issues[0].code, "season_mismatch")

    def test_winter_words_in_summer_are_reported(self) -> None:
        issues = check_season("Зимний уход и мороз", SUMMER_DAY)

        self.assertTrue(issues)

    def test_season_sanitize_removes_foreign_sentence(self) -> None:
        result = sanitize_season(
            "Летний уход за волосами. Стрижка 950 ₽.", WINTER_DAY
        )

        self.assertNotIn("Летний", result.text)
        self.assertIn("Стрижка 950 ₽", result.text)
        self.assertTrue(result.fixes)
        self.assertTrue(result.changed)

    def test_new_year_context_allowed_in_december(self) -> None:
        self.assertEqual(
            check_season("Новогодний уход за волосами", WINTER_DAY), []
        )


class CtaTests(unittest.TestCase):
    def test_cta_is_not_replaced_by_category(self) -> None:
        result = replace_unknown_entities(
            "CTA: «Заезжайте по пути на дачу»",
            NAMES,
            CATEGORIES,
            ["Заезжайте по пути на дачу"],
        )

        self.assertIn("Заезжайте по пути на дачу", result.text)
        self.assertNotIn("раздел", result.text)
        self.assertEqual(result.fixes, ())

    def test_neutral_cta_for_shop(self) -> None:
        facts = Facts(location_id=LOCATION_ZH_L)

        self.assertIn("Наличие уточняйте перед поездкой", facts.neutral_cta)
        self.assertIn(facts.neutral_cta, facts.all_cta())

    def test_neutral_cta_for_salon(self) -> None:
        facts = Facts(location_id=LOCATION_TK)

        self.assertIn("Свободные окна уточняйте у администратора", facts.neutral_cta)


class CategoryTests(unittest.TestCase):
    def test_confirmed_categories_do_not_warn(self) -> None:
        issues = validate_entities(
            "«закуска» и «Булылки/банки»", NAMES, CATEGORIES
        )

        self.assertEqual(issues, [])

    def test_unknown_quoted_name_warns(self) -> None:
        issues = validate_entities("«Космический уход»", NAMES, CATEGORIES)

        self.assertEqual([issue.code for issue in issues], ["unknown_entity"])


class StopWordTests(unittest.TestCase):
    def test_extended_shop_stop_words(self) -> None:
        text = "Идеальный вечер, новинки, вечеринка и отдых с пивом"
        codes = {
            issue.code for issue in check_text(text, location_id=LOCATION_ZH_L)
        }

        self.assertIn("stop_word", codes)

    def test_sanitize_removes_extended_stop_words(self) -> None:
        result = sanitize_text(
            "В магазине доступны новинки. Заходите.", location_id=LOCATION_ZH_L
        )

        self.assertNotIn("новинки", result.text.lower())
        self.assertTrue(result.fixes)


class AvailabilityTests(unittest.TestCase):
    def test_claim_is_rewritten_instead_of_mid_sentence(self) -> None:
        result = sanitize_text(
            "У нас есть в наличии: веник дубовый. Приходите за вениками.",
            location_id=LOCATION_ZH_L,
        )

        self.assertNotIn("У нас Наличие", result.text)
        self.assertIn("Веник дубовый", result.text)
        self.assertIn("Наличие уточняйте перед поездкой", result.text)
        self.assertEqual(
            result.text.count("Наличие уточняйте перед поездкой"), 1
        )
        self.assertTrue(
            any(
                "формулировка о наличии заменена" in fix
                for fix in result.fixes
            )
        )

    def test_existing_neutral_phrase_is_not_duplicated(self) -> None:
        result = sanitize_text(
            "Веник дубовый есть в наличии. "
            "Наличие уточняйте перед поездкой.",
            location_id=LOCATION_ZH_L,
        )

        self.assertNotIn("есть в наличии", result.text)
        self.assertEqual(
            result.text.count("Наличие уточняйте перед поездкой"), 1
        )


    def test_availability_rewrite_keeps_list_lines(self) -> None:
        result = sanitize_text(
            "1. Веник дубовый есть в наличии.\n2. Бокал есть в наличии.",
            location_id=LOCATION_ZH_L,
        )

        lines = [line for line in result.text.splitlines() if line.strip()]
        self.assertGreaterEqual(len(lines), 2)
        self.assertTrue(any("Веник" in line for line in lines))
        self.assertTrue(any("Бокал" in line for line in lines))
        self.assertNotIn("есть в наличии", result.text)



class ProductTests(unittest.TestCase):
    def test_unknown_products_are_detected(self) -> None:
        unknown = find_unknown_products(
            "Попробуйте сельдь по-датски и арахис в глазури", NAMES, CATEGORIES
        )

        self.assertIn("сельдь", unknown)
        self.assertIn("арахис", unknown)

    def test_confirmed_products_are_kept(self) -> None:
        unknown = find_unknown_products(
            "Веники из дуба и берёзы, пиво «Старовар Безалкогольное 0%»",
            NAMES,
            CATEGORIES,
        )

        self.assertEqual(unknown, [])

    def test_sanitize_removes_unknown_product_sentence(self) -> None:
        result = sanitize_unknown_products(
            "Попробуйте сельдь по-датски. Заходите за снеками.", NAMES, CATEGORIES
        )

        self.assertNotIn("сельд", result.text.lower())
        self.assertIn("Заходите за снеками", result.text)
        self.assertTrue(result.fixes)
        self.assertEqual(result.issues[0].code, "unknown_product")


    def test_unknown_product_removal_keeps_list_lines(self) -> None:
        result = sanitize_unknown_products(
            "1. Попробуйте сельдь по-датски.\n2. Заходите за снеками.",
            NAMES,
            CATEGORIES,
        )

        lines = [line for line in result.text.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertIn("Заходите за снеками", lines[0])



class CtaValidationTests(unittest.TestCase):
    ALLOWED = ["Запишитесь в Telegram", "Наличие уточняйте перед поездкой"]

    def test_allowed_cta_passes(self) -> None:
        self.assertEqual(
            validate_cta("**CTA:** Запишитесь в Telegram", self.ALLOWED), []
        )

    def test_foreign_cta_is_blocked(self) -> None:
        issues = validate_cta("**CTA:** Успейте купить со скидкой", self.ALLOWED)

        self.assertEqual([issue.code for issue in issues], ["cta_not_allowed"])
        self.assertTrue(issues[0].critical)

    def test_neutral_cta_is_allowed(self) -> None:
        text = "CTA: Наличие уточняйте у администратора перед поездкой"

        self.assertEqual(validate_cta(text, ["Запишитесь в Telegram"]), [])

    def test_text_without_cta_passes(self) -> None:
        self.assertEqual(validate_cta("Просто текст поста.", self.ALLOWED), [])

    def test_cta_stops_before_next_section(self) -> None:
        text = (
            "**Текст:** Стрижка 950 ₽. **CTA:** Запишитесь в Telegram "
            "**Хештеги:** #БьютиМенжинского"
        )

        self.assertEqual(validate_cta(text, self.ALLOWED), [])

    def test_foreign_cta_fragment_has_no_hashtags_label(self) -> None:
        text = "**CTA:** Успейте купить со скидкой **Хештеги:** #БьютиМенжинского"

        issues = validate_cta(text, self.ALLOWED)

        self.assertEqual([issue.code for issue in issues], ["cta_not_allowed"])
        self.assertNotIn("Хештеги", issues[0].fragment)
        self.assertEqual(issues[0].fragment, "Успейте купить со скидкой")


class PromptTests(unittest.TestCase):
    def test_prompt_contains_season_and_cta(self) -> None:
        from rag_assistant.content.modes import quick_request

        facts = Facts(
            location_id=LOCATION_TK,
            season_note="Дата: 01.12.2026, сезон: зима.",
            cta=("Запишитесь в Telegram",),
        )

        request = quick_request(facts, "идеи про уход")

        self.assertIn("сезон: зима", request)
        self.assertIn("Разрешённые CTA", request)
        self.assertIn("Запишитесь в Telegram", request)

    def test_prompt_contains_neutral_cta_when_list_is_empty(self) -> None:
        from rag_assistant.content.modes import quick_request

        facts = Facts(location_id=LOCATION_ZH_L)

        request = quick_request(facts, "идеи про снеки")

        self.assertIn("Наличие уточняйте перед поездкой", request)


if __name__ == "__main__":
    unittest.main()

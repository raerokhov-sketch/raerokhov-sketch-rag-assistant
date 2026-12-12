import unittest

from rag_assistant.content.entities import (
    ENTITY_LINE_MARKER,
    extract_declared_entities,
    find_canonical,
    normalize_name,
    replace_unknown_entities,
)
from rag_assistant.content.validators import validate_prices_for_entities

KNOWN = [
    "Женская стрижка (длина до 25 см)",
    "Пилинг для лица",
    "IPA Starovar",
    "Опарыш белый",
]
CATEGORIES = ["Стрижки и укладки", "Уходы для лица", "розлив", "рыбалка"]


class NormalizationTests(unittest.TestCase):
    def test_normalizes_case_quotes_and_spaces(self) -> None:
        self.assertEqual(
            normalize_name('  Пиво  "ИПА Старовар"  '), "пиво ипа старовар"
        )

    def test_finds_canonical_name_by_fuzzy_match(self) -> None:
        name, ratio = find_canonical("женская стрижка до 25 см", KNOWN)

        self.assertEqual(name, "Женская стрижка (длина до 25 см)")
        self.assertGreaterEqual(ratio, 0.9)

    def test_extracts_declared_entities_and_strips_line(self) -> None:
        declared, cleaned = extract_declared_entities(
            "Текст поста\nИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ: Опарыш белый|IPA Starovar"
        )

        self.assertEqual(declared, ["Опарыш белый", "IPA Starovar"])
        self.assertEqual(cleaned, "Текст поста")


class ReplacementTests(unittest.TestCase):
    def test_unknown_declared_entity_is_not_replaced(self) -> None:
        result = replace_unknown_entities(
            "Попробуйте свежие креветки\n"
            f"{ENTITY_LINE_MARKER} Свежие креветки",
            KNOWN,
            CATEGORIES,
        )

        self.assertIn("креветк", result.text.lower())
        self.assertNotIn("раздел", result.text)
        self.assertTrue(
            any("оставлено без изменений" in fix for fix in result.fixes)
        )
        self.assertEqual(
            [issue.code for issue in result.issues], ["unknown_entity"]
        )

    def test_brand_case_forms_are_protected(self) -> None:
        protected = ["Жидкий хлеб — Лукьяново", "Жидкий хлеб"]
        for phrase in ("Жидким хлебом", "Жидком хлебе", "Жидкого хлеба"):
            with self.subTest(phrase=phrase):
                result = replace_unknown_entities(
                    f"Зимний уют с {phrase}\n{ENTITY_LINE_MARKER} {phrase}",
                    ["IPA Starovar"],
                    ["розлив"],
                    protected,
                )

                self.assertIn(phrase, result.text)
                self.assertEqual(result.fixes, ())
                self.assertEqual(result.issues, ())

    def test_bread_sticks_are_not_brand(self) -> None:
        result = replace_unknown_entities(
            f"Палочки\n{ENTITY_LINE_MARKER} хлебные палочки",
            ["IPA Starovar"],
            ["розлив"],
            ["Жидкий хлеб — Лукьяново", "Жидкий хлеб"],
        )

        self.assertNotIn("раздел", result.text)
        self.assertEqual(
            [issue.code for issue in result.issues], ["unknown_entity"]
        )

    def test_known_product_is_kept_and_normalized(self) -> None:
        result = replace_unknown_entities(
            "Опарыш белый по 45 ₽", KNOWN, CATEGORIES
        )

        self.assertIn("Опарыш белый", result.text)
        self.assertEqual(result.fixes, ())

    def test_unknown_entity_without_vocabulary_is_critical(self) -> None:
        result = replace_unknown_entities(
            f"Свежие креветки\n{ENTITY_LINE_MARKER} Свежие креветки",
            [],
            [],
        )

        self.assertTrue(any(issue.critical for issue in result.issues))

    def test_cta_phrase_is_not_an_entity(self) -> None:
        result = replace_unknown_entities(
            f"Ждём вас каждый день!\n{ENTITY_LINE_MARKER} Приходите к нам!",
            KNOWN,
            CATEGORIES,
        )

        self.assertEqual(result.issues, ())
        self.assertEqual(result.fixes, ())

    def test_price_is_checked_against_specific_entity(self) -> None:
        price_map = {
            "Женская стрижка (длина до 25 см)": {"950", "1050"},
            "Пилинг для лица": {"3200"},
        }

        ok = validate_prices_for_entities(
            "Женская стрижка (длина до 25 см) — 950 ₽", price_map, KNOWN
        )
        wrong = validate_prices_for_entities(
            "Пилинг для лица — 950 ₽", price_map, KNOWN
        )

        self.assertEqual(ok, [])
        self.assertEqual([issue.code for issue in wrong], ["price_mismatch"])


if __name__ == "__main__":
    unittest.main()

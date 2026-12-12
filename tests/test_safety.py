import unittest

from rag_assistant.content.safety import (
    ALCOHOL_MARKER,
    DISCLAIMER,
    check_text,
    extract_prices,
    mentions_alcohol,
    needs_disclaimer,
    sanitize_text,
)
from rag_assistant.knowledge.locations import LOCATION_TK, LOCATION_ZH_L


class StopWordTests(unittest.TestCase):
    def test_salon_stop_words_are_reported(self) -> None:
        issues = check_text(
            "Гарантируем результат и омоложение без риска.",
            location_id=LOCATION_TK,
        )

        codes = {issue.code for issue in issues}
        self.assertIn("stop_word", codes)
        self.assertTrue(any(issue.critical for issue in issues))

    def test_shop_stop_words_are_reported(self) -> None:
        issues = check_text(
            "Идеальный вечер гарантирован, выпейте с друзьями.",
            location_id=LOCATION_ZH_L,
        )

        messages = " ".join(issue.message for issue in issues)
        self.assertIn("идеальный вечер", messages)
        self.assertIn("выпейте", messages)

    def test_neutral_text_has_no_critical_issues(self) -> None:
        issues = check_text(
            "Запишитесь в Telegram, подберём удобное время.",
            location_id=LOCATION_TK,
        )

        self.assertFalse(any(issue.critical for issue in issues))


class DisclaimerTests(unittest.TestCase):
    def test_piling_requires_disclaimer(self) -> None:
        self.assertTrue(needs_disclaimer("Делаем пилинг для лица"))
        issues = check_text("Пилинг для лица — мягкое очищение.", location_id=LOCATION_TK)

        self.assertIn("missing_disclaimer", {issue.code for issue in issues})

    def test_body_massage_requires_disclaimer(self) -> None:
        self.assertTrue(needs_disclaimer("Массаж тела в салоне"))
        result = sanitize_text("Массаж тела в салоне.", location_id=LOCATION_TK)

        self.assertIn(DISCLAIMER, result.text)

    def test_plain_depilation_has_no_disclaimer(self) -> None:
        text = "Депиляция воском: гладкая кожа без раздражения."

        self.assertFalse(needs_disclaimer(text))
        result = sanitize_text(text, location_id=LOCATION_TK)
        self.assertNotIn(DISCLAIMER, result.text)

    def test_depilation_with_medical_claim_gets_disclaimer(self) -> None:
        text = "Депиляция лечит раздражение кожи."

        self.assertTrue(needs_disclaimer(text))
        result = sanitize_text(text, location_id=LOCATION_TK)
        self.assertIn(DISCLAIMER, result.text)
        self.assertTrue(any("дисклеймер" in fix for fix in result.fixes))

    def test_haircut_does_not_require_disclaimer(self) -> None:
        self.assertFalse(needs_disclaimer("Женская стрижка и укладка"))
        issues = check_text("Женская стрижка и укладка.", location_id=LOCATION_TK)

        self.assertNotIn("missing_disclaimer", {issue.code for issue in issues})

    def test_sanitize_adds_disclaimer_and_explains(self) -> None:
        result = sanitize_text("Делаем пилинг для лица.", location_id=LOCATION_TK)

        self.assertIn(DISCLAIMER, result.text)
        self.assertTrue(any("дисклеймер" in fix for fix in result.fixes))
        self.assertFalse(result.blocked)


class AlcoholAndLocationTests(unittest.TestCase):
    def test_alcohol_is_detected(self) -> None:
        self.assertTrue(mentions_alcohol("Крафтовое пиво в розлив"))
        self.assertFalse(mentions_alcohol("Лимонады и снеки"))

    def test_sanitize_adds_18_plus_for_alcohol(self) -> None:
        result = sanitize_text(
            "Крафтовое пиво в розлив, заходите.",
            location_id=LOCATION_ZH_L,
        )

        self.assertIn(ALCOHOL_MARKER, result.text)
        self.assertTrue(any("18+" in fix for fix in result.fixes))

    def test_serpukhov_as_location_is_blocked(self) -> None:
        result = sanitize_text(
            "Магазин в Серпухове, улица Лесная.",
            location_id=LOCATION_ZH_L,
        )

        self.assertTrue(result.blocked)
        self.assertIn("forbidden_location", {issue.code for issue in result.issues})

    def test_allowed_serpukhov_phrase_passes(self) -> None:
        result = sanitize_text(
            "Мы рядом с Серпуховом, за рекой.",
            location_id=LOCATION_ZH_L,
        )

        self.assertFalse(result.blocked)

    def test_pairing_field_leak_is_removed(self) -> None:
        result = sanitize_text(
            "Пиво отлично подходит. Когда и с чем лучше употреблять — с мясом.",
            location_id=LOCATION_ZH_L,
        )

        self.assertNotIn("Лучше употреблять", result.text)
        self.assertTrue(any("удалено предложение" in fix for fix in result.fixes))

    def test_availability_is_softened(self) -> None:
        result = sanitize_text(
            "Пиво есть в наличии каждый день.",
            location_id=LOCATION_ZH_L,
        )

        self.assertFalse(result.blocked)
        self.assertIn("уточняйте", result.text.lower())


class ListLayoutTests(unittest.TestCase):
    def test_forbidden_sentence_removal_keeps_list_lines(self) -> None:
        result = sanitize_text(
            "1. Веник дубовый — 700 ₽.\n"
            "2. Пиво подходит. Когда и с чем лучше употреблять — с мясом.\n"
            "3. Бокал — 300 ₽.",
            location_id=LOCATION_ZH_L,
        )

        lines = [line for line in result.text.splitlines() if line.strip()]
        self.assertTrue(any("Веник дубовый" in line for line in lines))
        self.assertTrue(any("Бокал" in line for line in lines))
        self.assertFalse(any("употреблять" in line.lower() for line in lines))
        self.assertGreaterEqual(len(lines), 2)



class PriceExtractionTests(unittest.TestCase):
    def test_extracts_prices_with_currency(self) -> None:
        prices = extract_prices("Стрижка 950 ₽, окрашивание 3 900 руб.")

        self.assertEqual(prices, {"950", "3900"})


if __name__ == "__main__":
    unittest.main()

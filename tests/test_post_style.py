import unittest

from fake_sheets import FakeSheetsClient

from rag_assistant.content.post_style import load_post_style

SHEET_06 = "06_Шаблоны постов"
SHEET_08 = "08_Примеры постов"
HEADERS = ["ID", "Статус", "location_id", "Структура", "Пример"]


def _client(rows_06=None, rows_08=None) -> FakeSheetsClient:
    return FakeSheetsClient(
        {
            SHEET_06: [list(HEADERS), *(rows_06 or [])],
            SHEET_08: [list(HEADERS), *(rows_08 or [])],
        }
    )


class PostStyleTests(unittest.TestCase):
    def test_filters_active_location_and_limits_examples(self) -> None:
        rows = [
            ["1", "активен", "TK", "Структура", "ПРАЗДНИК УХОД"],
            ["2", "активен", "TK", "Структура", "Второй пример"],
            ["3", "активен", "TK", "Структура", "Третий пример"],
            ["4", "активен", "TK", "Структура", "Четвёртый пример"],
            ["5", "архив", "TK", "Структура", "Неактивный"],
            ["6", "активен", "ZH_L", "Структура", "Чужая локация"],
        ]
        result = load_post_style(
            _client(rows),
            location_id="TK",
            allowed_cta=("ПРАЗДНИК",),
        )

        self.assertEqual(result.text.count("\n---\n"), 2)
        self.assertIn("ПРАЗДНИК", result.text)
        self.assertNotIn("УХОД", result.text)
        self.assertNotIn("Четвёртый пример", result.text)
        self.assertNotIn("Неактивный", result.text)
        self.assertNotIn("Чужая локация", result.text)

    def test_empty_or_missing_sheets_give_warning(self) -> None:
        result = load_post_style(
            FakeSheetsClient({}),
            location_id="TK",
        )

        self.assertEqual(result.text, "")
        self.assertTrue(result.warnings)

    def test_limit_is_three_across_both_sheets(self) -> None:
        rows_06 = [["1", "активен", "", "A", "Первый"]]
        rows_08 = [
            ["2", "активен", "", "B", "Второй"],
            ["3", "активен", "", "C", "Третий"],
            ["4", "активен", "", "D", "Четвёртый"],
        ]
        result = load_post_style(
            _client(rows_06, rows_08),
            location_id="TK",
            max_examples=3,
        )

        self.assertEqual(result.text.count("\n---\n"), 2)
        self.assertIn("Первый", result.text)
        self.assertNotIn("Четвёртый", result.text)


if __name__ == "__main__":
    unittest.main()

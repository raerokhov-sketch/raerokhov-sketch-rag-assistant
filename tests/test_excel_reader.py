import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from rag_assistant.knowledge.excel_reader import (
    clean_text,
    detect_header_row,
    inspect_workbook,
    read_sheet_rows,
    trim_empty_rows,
)

PRICE_SHEET = "09_Прайс Точки красоты"
EMPTY_SHEET = "06_Шаблоны постов"
HIDDEN_SHEET = "03_Скрытый лист"


def _build_workbook(path: Path) -> None:
    workbook = Workbook()
    price = workbook.active
    price.title = PRICE_SHEET
    price.append(
        [
            "Статус",
            "Зал",
            "Группа услуг",
            "Название группы/услуги",
            "Мастер",
            "Старший мастер",
        ]
    )
    price.cell(row=1, column=8, value="Комментарий")
    price.append(
        [
            "Активна",
            "Парикмахерский",
            "Стрижки и укладки",
            "Женская стрижка (длина до 25 см)",
            950,
            1050,
        ]
    )
    price.append(
        ["  Активна  ", "Косметология'", "Уходы для лица", "Пилинг для лица", 3200, None]
    )
    price.append(
        ["Активна", "Косметология", "Уходы для лица", "Чистка спины ", 3700, None]
    )

    empty = workbook.create_sheet(EMPTY_SHEET)
    empty.append(["ID", "Ниша", "Формат", "Структура", "Ограничения", "Статус"])

    hidden = workbook.create_sheet(HIDDEN_SHEET)
    hidden.append(["Ключ", "Значение"])
    hidden.append(["Правило", "Не использовать медицинские обещания"])
    hidden.sheet_state = "hidden"

    workbook.save(path)


class CleanTextTests(unittest.TestCase):
    def test_normalizes_numbers_and_spaces(self) -> None:
        self.assertEqual(clean_text(950.0), "950")
        self.assertEqual(clean_text("  Женская\u00a0стрижка  "), "Женская стрижка")
        self.assertEqual(clean_text(None), "")
        self.assertEqual(clean_text(True), "да")

    def test_detects_header_row_by_expected_titles(self) -> None:
        rows = [["Прайс салона"], ["Статус", "Мастер", "Старший мастер"]]

        index = detect_header_row(rows, expected_titles=("Статус", "Мастер"))

        self.assertEqual(index, 1)

    def test_trim_empty_rows_drops_trailing_blank_rows(self) -> None:
        rows = [["Активна"], [None], [""]]

        self.assertEqual(trim_empty_rows(rows), [["Активна"]])


class InspectWorkbookTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.path = Path(self._temporary.name) / "knowledge.xlsx"
        _build_workbook(self.path)
        self.inspection = inspect_workbook(self.path)
        self.price = self.inspection.sheets[0]
        self.empty = self.inspection.sheets[1]
        self.hidden = self.inspection.sheets[2]

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_returns_all_sheets_including_hidden(self) -> None:
        titles = [sheet.title for sheet in self.inspection.sheets]

        self.assertEqual(titles, [PRICE_SHEET, EMPTY_SHEET, HIDDEN_SHEET])
        self.assertTrue(self.hidden.hidden)
        self.assertFalse(self.price.hidden)

    def test_reports_row_and_column_counts(self) -> None:
        self.assertEqual(self.price.header_row, 1)
        self.assertEqual(self.price.data_rows, 3)
        self.assertEqual(self.price.total_rows, 4)
        self.assertEqual(self.price.non_empty_rows, 4)
        self.assertEqual(self.price.columns[4].title, "Мастер")

    def test_reports_empty_columns(self) -> None:
        self.assertIn("H «Комментарий»", self.price.empty_columns)

    def test_detects_data_artifacts(self) -> None:
        artifacts = " / ".join(self.price.artifacts)

        self.assertIn("лишней кавычкой", artifacts)
        self.assertIn("лишними пробелами", artifacts)

    def test_marks_empty_sheet(self) -> None:
        self.assertTrue(self.empty.is_empty)
        self.assertEqual(self.empty.data_rows, 0)
        self.assertIn("Лист пустой", " ".join(self.empty.warnings))
        self.assertEqual(
            [sheet.title for sheet in self.inspection.empty_sheets], [EMPTY_SHEET]
        )

    def test_reads_sheet_rows_value_types(self) -> None:
        from openpyxl import load_workbook

        workbook = load_workbook(self.path, read_only=True, data_only=True)
        try:
            rows = read_sheet_rows(workbook[PRICE_SHEET])
        finally:
            workbook.close()

        self.assertEqual(rows[1][4], 950)
        self.assertEqual(clean_text(rows[1][4]), "950")

    def test_rejects_missing_file(self) -> None:
        with self.assertRaises(FileNotFoundError):
            inspect_workbook(Path(self._temporary.name) / "missing.xlsx")


if __name__ == "__main__":
    unittest.main()

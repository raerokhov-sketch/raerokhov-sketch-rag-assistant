import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from rag_assistant.knowledge.indexer import collect_builds

SOURCE = "03_База_знаний.xlsx"
TEMPLATE_HEADERS = ("ID", "Ниша", "Формат", "Структура", "Ограничения", "Статус")
EXAMPLE_HEADERS = (
    "ID",
    "Ниша",
    "location_id",
    "Текст",
    "Источник",
    "Тип: реальный или учебный",
    "Подтверждена эффективность",
    "Статус",
)
PUBLICATION_HEADERS = (
    "publication_id",
    "date",
    "location_id",
    "platform",
    "format",
    "topic",
    "title",
    "text",
    "hashtags",
    "cta",
    "visual_description",
    "status",
    "source_mode",
    "created_at",
    "published_at",
    "content_hash",
    "notes",
)
PLAN_HEADERS = (
    "plan_id",
    "location_id",
    "period_start",
    "period_end",
    "date",
    "day_of_week",
    "format",
    "topic",
    "idea",
    "free_slots",
    "status",
    "publication_id",
    "notes",
)


def _build_workbook(path: Path, *, style_rows: bool = True) -> None:
    workbook = Workbook()
    templates = workbook.active
    templates.title = "06_Шаблоны постов"
    templates.append(list(TEMPLATE_HEADERS))
    if style_rows:
        templates.append(
            ["T-01", "Жидкий хлеб (дача)", "TG-пост", "Структура 1", "18+", "активно"]
        )
        templates.append(
            ["T-02", "Жидкий хлеб (дача)", "TG-пост", "Архив", "", "архив"]
        )
    examples = workbook.create_sheet("08_Примеры постов")
    examples.append(list(EXAMPLE_HEADERS))
    if style_rows:
        examples.append(
            ["EX-01", "Жидкий хлеб (дача)", "ZH_L", "Пример 1", "вручную", "учебный", "нет", "активен"]
        )
        examples.append(
            ["EX-02", "Жидкий хлеб (дача)", "ZH_S", "Пример 2", "вручную", "учебный", "нет", "активен"]
        )
        examples.append(
            ["EX-03", "Жидкий хлеб (дача)", "ZH_L", "Архив", "вручную", "учебный", "нет", "архив"]
        )
    publications = workbook.create_sheet("11_Реестр публикаций")
    publications.append(list(PUBLICATION_HEADERS))
    publications.append(
        ["pub-1", "2026-12-01", "TK", "Telegram", "Пост", "Тема", "Заголовок", "Текст"]
        + [""] * 9
    )
    plans = workbook.create_sheet("12_Контент-планы")
    plans.append(list(PLAN_HEADERS))
    plans.append(
        [
            "plan-1", "TK", "2026-12-01", "2026-12-07", "2026-12-01",
            "Вторник", "Пост", "Тема", "Идея", "", "draft", "", "",
        ]
    )
    workbook.save(path)


class StyleSheetsIndexingTests(unittest.TestCase):
    def test_templates_and_examples_are_indexed_and_publications_are_not(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "knowledge.xlsx"
            _build_workbook(path)

            builds, warnings, skipped, _pending = collect_builds(path, SOURCE)

        keys = {build.sheet_key for build in builds}
        self.assertEqual(keys, {"templates", "examples", "plans"})
        self.assertIn("11_Реестр публикаций", skipped)
        self.assertTrue(any("не индексируется" in warning for warning in warnings))
        templates = next(build for build in builds if build.sheet_key == "templates")
        examples = next(build for build in builds if build.sheet_key == "examples")
        self.assertEqual(templates.row_count, 2)
        self.assertEqual(examples.row_count, 3)
        self.assertTrue(any("архив" in warning for warning in templates.warnings))
        self.assertTrue(any("архив" in warning for warning in examples.warnings))
        self.assertTrue(
            all(
                chunk.metadata.get("location_id") in {"ZH_L", "ZH_S"}
                for chunk in examples.chunks
            )
        )

    def test_empty_style_sheets_warn_no_data_not_pending(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "knowledge.xlsx"
            _build_workbook(path, style_rows=False)

            builds, warnings, skipped, pending = collect_builds(path, SOURCE)

        self.assertEqual({build.sheet_key for build in builds}, {"plans"})
        self.assertIn("06_Шаблоны постов", skipped)
        self.assertIn("08_Примеры постов", skipped)
        self.assertEqual(pending, [])
        self.assertTrue(any("нет строк данных" in warning for warning in warnings))
        self.assertFalse(any("зарезервирован" in warning for warning in warnings))


if __name__ == "__main__":
    unittest.main()

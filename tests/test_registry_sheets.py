import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from rag_assistant.knowledge.chunk_builder import SheetTable, build_sheet_chunks
from rag_assistant.knowledge.indexer import collect_builds
from rag_assistant.knowledge.sheet_specs import find_spec

SOURCE = "03_База_знаний.xlsx"
REVISION = "rev-1"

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


def _build(table: SheetTable, title: str):
    spec = find_spec(title)
    assert spec is not None
    return build_sheet_chunks(table, spec, SOURCE, REVISION)


class PublicationsChunksTests(unittest.TestCase):
    def setUp(self) -> None:
        table = SheetTable(
            title="11_Реестр публикаций",
            headers=PUBLICATION_HEADERS,
            rows=(
                {
                    "publication_id": "pub-1",
                    "date": "2026-12-01",
                    "location_id": "TK",
                    "platform": "Telegram",
                    "format": "Пост",
                    "topic": "Зимний уход за волосами",
                    "title": "Зимний уход",
                    "text": "Текст публикации про уход.",
                    "hashtags": "#БьютиМенжинского",
                    "cta": "Запишитесь в Telegram",
                    "visual_description": "Нейтральный фон",
                    "status": "Опубликован",
                    "source_mode": "post",
                    "created_at": "2026-11-30",
                    "published_at": "2026-12-01",
                    "content_hash": "abc",
                    "notes": "",
                    "__row__": "2",
                },
                {
                    "publication_id": "pub-2",
                    "date": "2026-12-02",
                    "location_id": "ZH_L;ZH_S",
                    "platform": "Telegram",
                    "format": "Сторис-серия",
                    "topic": "Снеки к выходным",
                    "title": "",
                    "text": "",
                    "hashtags": "",
                    "cta": "Напишите в Telegram",
                    "visual_description": "",
                    "status": "Опубликован",
                    "source_mode": "quick",
                    "created_at": "",
                    "published_at": "",
                    "content_hash": "",
                    "notes": "",
                    "__row__": "3",
                },
            ),
            first_data_row=2,
        )
        self.build = _build(table, "11_Реестр публикаций")
        self.rows = {
            chunk.metadata["publication_id"]: chunk for chunk in self.build.chunks
        }

    def test_publication_chunk_keeps_metadata(self) -> None:
        chunk = self.rows["pub-1"]

        self.assertEqual(chunk.metadata["location_id"], "TK")
        self.assertEqual(chunk.metadata["platform"], "Telegram")
        self.assertEqual(chunk.metadata["format"], "Пост")
        self.assertEqual(chunk.metadata["status"], "Опубликован")
        self.assertEqual(chunk.metadata["publication_date"], "2026-12-01")
        self.assertEqual(chunk.metadata["entity_name"], "Зимний уход")
        self.assertIn("Зимний уход", chunk.text)
        self.assertIn("Хештеги: #БьютиМенжинского", chunk.text)

    def test_multi_location_publication_is_split(self) -> None:
        locations = sorted(
            chunk.metadata["location_id"]
            for chunk in self.build.chunks
            if chunk.metadata["publication_id"] == "pub-2"
        )

        self.assertEqual(locations, ["ZH_L", "ZH_S"])
class PlansChunksTests(unittest.TestCase):
    def setUp(self) -> None:
        table = SheetTable(
            title="12_Контент-планы",
            headers=PLAN_HEADERS,
            rows=(
                {
                    "plan_id": "plan-1",
                    "location_id": "TK",
                    "period_start": "2026-12-01",
                    "period_end": "2026-12-07",
                    "date": "2026-12-01",
                    "day_of_week": "Вторник",
                    "format": "Пост",
                    "topic": "Уход за волосами зимой",
                    "idea": "Советы мастера",
                    "free_slots": "",
                    "status": "Готов к проверке",
                    "publication_id": "",
                    "notes": "",
                    "__row__": "2",
                },
                {
                    "plan_id": "plan-1",
                    "location_id": "TK",
                    "period_start": "2026-12-01",
                    "period_end": "2026-12-07",
                    "date": "2026-12-02",
                    "day_of_week": "Среда",
                    "format": "Свободные окошки",
                    "topic": "Свободные окна уточняйте у администратора",
                    "idea": "",
                    "free_slots": "да",
                    "status": "Готов к проверке",
                    "publication_id": "",
                    "notes": "",
                    "__row__": "3",
                },
            ),
            first_data_row=2,
        )
        self.build = _build(table, "12_Контент-планы")

    def test_plan_rows_and_metadata(self) -> None:
        rows = [
            chunk
            for chunk in self.build.chunks
            if chunk.metadata["chunk_kind"] == "row"
        ]

        self.assertEqual(len(rows), 2)
        free_slot_row = next(
            chunk for chunk in rows if chunk.metadata["free_slots"] is True
        )
        self.assertEqual(free_slot_row.metadata["entity_id"], "plan-1")
        self.assertIn("Свободные окна", free_slot_row.text)

    def test_plan_aggregate_is_created(self) -> None:
        aggregates = [
            chunk
            for chunk in self.build.chunks
            if chunk.metadata["chunk_kind"] == "aggregate"
        ]

        self.assertEqual(len(aggregates), 1)
        self.assertIn("plan-1", aggregates[0].text)


class IndexedRegistrySheetsTests(unittest.TestCase):
    def test_publication_registry_is_not_indexed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "knowledge.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "11_Реестр публикаций"
            sheet.append(list(PUBLICATION_HEADERS))
            sheet.append(
                ["pub-1", "2026-12-01", "TK"]
                + [""] * (len(PUBLICATION_HEADERS) - 3)
            )
            plans = workbook.create_sheet("12_Контент-планы")
            plans.append(list(PLAN_HEADERS))
            plans.append(
                [
                    "plan-1",
                    "TK",
                    "2026-12-01",
                    "2026-12-07",
                    "2026-12-01",
                    "Вторник",
                    "Пост",
                    "Уход за волосами зимой",
                    "Советы мастера",
                    "",
                    "Готов к проверке",
                    "",
                    "",
                ]
            )
            workbook.save(path)

            builds, warnings, skipped, _pending = collect_builds(path, SOURCE)

        self.assertEqual([build.sheet_key for build in builds], ["plans"])
        self.assertIn("11_Реестр публикаций", skipped)
        self.assertNotIn("12_Контент-планы", skipped)
        self.assertTrue(
            any("не индексируется" in warning for warning in warnings)
        )


class EmptyRegistrySheetsTests(unittest.TestCase):
    def test_header_only_sheets_are_skipped_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "knowledge.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "11_Реестр публикаций"
            sheet.append(list(PUBLICATION_HEADERS))
            plans = workbook.create_sheet("12_Контент-планы")
            plans.append(list(PLAN_HEADERS))
            workbook.save(path)

            builds, warnings, skipped, _pending = collect_builds(path, SOURCE)

        self.assertEqual(builds, [])
        self.assertIn("11_Реестр публикаций", skipped)
        self.assertIn("12_Контент-планы", skipped)
        self.assertTrue(any("нет строк данных" in warning for warning in warnings))


if __name__ == "__main__":
    unittest.main()
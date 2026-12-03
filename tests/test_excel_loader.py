import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from rag_assistant.chunking import SUPPORTED_SUFFIXES, chunks_for_file
from rag_assistant.excel_loader import excel_to_chunks
from rag_assistant.ingestion import ingest_documents


def _build_workbook(path: Path) -> None:
    workbook = Workbook()
    price = workbook.active
    price.title = "Прайс"
    price.append(["Категория", "Услуга", "Длина", "Цена"])
    price.append(["Салон красоты", "Женская стрижка", "до 25 см", "1500 руб."])
    price.append([None, None, None, None])
    price.append(["Салон красоты", "Маникюр", "", "1900"])

    products = workbook.create_sheet("Товары")
    products.append(["Наименование", "Цена"])
    products.append(["Пиво", 228])
    workbook.save(path)


class ExcelToChunksTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.path = Path(self._temporary.name) / "knowledge.xlsx"
        _build_workbook(self.path)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_one_chunk_per_non_empty_row(self) -> None:
        chunks = excel_to_chunks(self.path)

        self.assertEqual(len(chunks), 3)

    def test_adds_sheet_title_and_column_names(self) -> None:
        chunks = excel_to_chunks(self.path)

        self.assertTrue(chunks[0].startswith("Лист: Прайс"))
        self.assertIn("Услуга: Женская стрижка", chunks[0])
        self.assertIn("Цена: 1500 руб.", chunks[0])
        self.assertTrue(any(chunk.startswith("Лист: Товары") for chunk in chunks))

    def test_empty_rows_are_skipped(self) -> None:
        chunks = excel_to_chunks(self.path)
        price_chunks = [
            chunk for chunk in chunks if chunk.startswith("Лист: Прайс")
        ]

        self.assertEqual(len(price_chunks), 2)
        self.assertEqual(
            len([chunk for chunk in chunks if "Маникюр" in chunk]), 1
        )

    def test_numbers_are_converted_to_strings(self) -> None:
        chunks = excel_to_chunks(self.path)
        product_chunk = next(chunk for chunk in chunks if "Пиво" in chunk)

        self.assertIn("Цена: 228", product_chunk)

    def test_missing_file_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            excel_to_chunks(Path(self._temporary.name) / "missing.xlsx")


class ChunkingIntegrationTests(unittest.TestCase):
    def test_xlsx_is_supported(self) -> None:
        self.assertIn(".xlsx", SUPPORTED_SUFFIXES)

    def test_chunks_for_file_uses_excel_loader(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "knowledge.xlsx"
            _build_workbook(path)

            chunks = chunks_for_file(path)

        self.assertTrue(chunks[0].startswith("Лист: Прайс"))


class _FakeCollection:
    def __init__(self) -> None:
        self.ids: list[str] = []
        self.metadatas: list[dict] = []
        self.documents: list[str] = []
        self.upserted: dict = {}

    def get(self, include=None) -> dict:
        return {"ids": list(self.ids), "metadatas": [dict(m) for m in self.metadatas]}

    def upsert(self, **kwargs) -> None:
        self.upserted = kwargs
        self.ids.extend(kwargs["ids"])
        self.metadatas.extend(kwargs["metadatas"])
        self.documents.extend(kwargs["documents"])

    def delete(self, ids) -> None:
        return None

    def count(self) -> int:
        return len(self.ids)


class IngestExcelTests(unittest.TestCase):
    def test_ingest_indexes_excel_rows(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_dir = root / "raw"
            source_dir.mkdir()
            _build_workbook(source_dir / "knowledge.xlsx")
            collection = _FakeCollection()

            with (
                patch(
                    "rag_assistant.ingestion._recreate_collection",
                    return_value=collection,
                ),
                patch(
                    "rag_assistant.ingestion.embed_texts",
                    side_effect=lambda texts: [[0.1, 0.2] for _ in texts],
                ),
            ):
                indexed = ingest_documents(source_dir)

        self.assertEqual(indexed, 3)
        self.assertEqual(collection.count(), 3)
        self.assertTrue(
            any(
                metadata["source"] == "knowledge.xlsx"
                for metadata in collection.metadatas
            )
        )


if __name__ == "__main__":
    unittest.main()

import hashlib
import io
import tempfile
import unittest
from pathlib import Path

from rag_assistant.drive.models import DownloadedFile
from rag_assistant.drive.public_provider import DriveAccessDenied, DriveError, DriveUnavailable
from rag_assistant.drive.sync import (
    STATUS_CACHED,
    STATUS_DOWNLOADED,
    STATUS_TXT_FALLBACK,
    STATUS_UNCHANGED,
    DriveSync,
)


def _docx_bytes(paragraph: str) -> bytes:
    from docx import Document

    document = Document()
    document.add_paragraph(paragraph)
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Локация"
    table.cell(0, 1).text = "Точка Красоты"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _downloaded(content: bytes) -> DownloadedFile:
    return DownloadedFile(
        content=content,
        sha256=hashlib.sha256(content).hexdigest(),
        content_type="application/octet-stream",
    )


class _FakeProvider:
    def __init__(self, xlsx: bytes | None = None, docx: bytes | None = None) -> None:
        self.xlsx = xlsx
        self.docx = docx
        self.txt = ""
        self.spreadsheet_error: Exception | None = None
        self.docx_error: Exception | None = None
        self.txt_error: Exception | None = None
        self.spreadsheet_calls = 0
        self.document_calls = 0

    def export_spreadsheet_xlsx(self, file_id: str) -> DownloadedFile:
        self.spreadsheet_calls += 1
        if self.spreadsheet_error is not None:
            raise self.spreadsheet_error
        return _downloaded(self.xlsx or b"")

    def export_document_docx(self, file_id: str) -> DownloadedFile:
        self.document_calls += 1
        if self.docx_error is not None:
            raise self.docx_error
        return _downloaded(self.docx or b"")

    def export_document_txt(self, file_id: str) -> str:
        if self.txt_error is not None:
            raise self.txt_error
        return self.txt


class SpreadsheetSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_downloads_new_file(self) -> None:
        provider = _FakeProvider(xlsx=b"PK\x03\x04v1")
        sync = DriveSync(provider, self.cache_dir)

        result = sync.sync_spreadsheet("sheet-id", "knowledge.xlsx")

        self.assertEqual(result.status, STATUS_DOWNLOADED)
        self.assertTrue(result.changed)
        self.assertEqual(result.path.read_bytes(), b"PK\x03\x04v1")
        self.assertEqual(result.sha256, hashlib.sha256(b"PK\x03\x04v1").hexdigest())

    def test_skips_unchanged_file(self) -> None:
        provider = _FakeProvider(xlsx=b"PK\x03\x04v1")
        sync = DriveSync(provider, self.cache_dir)
        sync.sync_spreadsheet("sheet-id", "knowledge.xlsx")

        result = sync.sync_spreadsheet("sheet-id", "knowledge.xlsx")

        self.assertEqual(result.status, STATUS_UNCHANGED)
        self.assertFalse(result.changed)
        self.assertIn("изменений нет", result.message)

    def test_rewrites_changed_file(self) -> None:
        provider = _FakeProvider(xlsx=b"PK\x03\x04v1")
        sync = DriveSync(provider, self.cache_dir)
        sync.sync_spreadsheet("sheet-id", "knowledge.xlsx")

        provider.xlsx = b"PK\x03\x04v2"
        result = sync.sync_spreadsheet("sheet-id", "knowledge.xlsx")

        self.assertEqual(result.status, STATUS_DOWNLOADED)
        self.assertEqual(result.path.read_bytes(), b"PK\x03\x04v2")

    def test_uses_cached_copy_when_drive_unavailable(self) -> None:
        provider = _FakeProvider(xlsx=b"PK\x03\x04v1")
        sync = DriveSync(provider, self.cache_dir)
        sync.sync_spreadsheet("sheet-id", "knowledge.xlsx")

        provider.spreadsheet_error = DriveUnavailable("нет сети")
        result = sync.sync_spreadsheet("sheet-id", "knowledge.xlsx")

        self.assertEqual(result.status, STATUS_CACHED)
        self.assertTrue(result.path.exists())
        self.assertIn("локальная копия", result.message)

    def test_raises_when_no_cache_and_drive_fails(self) -> None:
        provider = _FakeProvider()
        provider.spreadsheet_error = DriveAccessDenied("доступ закрыт")
        sync = DriveSync(provider, self.cache_dir)

        with self.assertRaises(DriveError):
            sync.sync_spreadsheet("sheet-id", "knowledge.xlsx")


class DocumentSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_saves_docx_and_text_with_tables(self) -> None:
        provider = _FakeProvider(docx=_docx_bytes("Системный промпт"))
        sync = DriveSync(provider, self.cache_dir)

        result = sync.sync_document("doc-id", "system_prompt")

        self.assertEqual(result.status, STATUS_DOWNLOADED)
        self.assertTrue((self.cache_dir / "system_prompt.docx").exists())
        text = (self.cache_dir / "system_prompt.md").read_text(encoding="utf-8")
        self.assertIn("Системный промпт", text)
        self.assertIn("Локация | Точка Красоты", text)
        self.assertEqual(result.path, self.cache_dir / "system_prompt.md")

    def test_falls_back_to_txt_when_docx_is_broken(self) -> None:
        provider = _FakeProvider(docx=b"not-a-docx")
        provider.txt = "Текст брифа из экспорта txt"
        sync = DriveSync(provider, self.cache_dir)

        result = sync.sync_document("doc-id", "brief")

        self.assertEqual(result.status, STATUS_TXT_FALLBACK)
        self.assertIn("текстовый экспорт", result.message)
        text = (self.cache_dir / "brief.md").read_text(encoding="utf-8")
        self.assertEqual(text, "Текст брифа из экспорта txt")

    def test_falls_back_to_txt_when_docx_export_denied(self) -> None:
        provider = _FakeProvider()
        provider.txt = "Текст брифа"
        provider.docx_error = DriveAccessDenied("docx недоступен")
        sync = DriveSync(provider, self.cache_dir)

        result = sync.sync_document("doc-id", "brief")

        self.assertEqual(result.status, STATUS_TXT_FALLBACK)
        self.assertTrue((self.cache_dir / "brief.md").exists())


if __name__ == "__main__":
    unittest.main()


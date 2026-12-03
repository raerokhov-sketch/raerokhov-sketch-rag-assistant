import hashlib
import unittest
from pathlib import Path
from unittest.mock import Mock

import requests

from rag_assistant.drive.public_provider import (
    DOCS_EXPORT_URL,
    SHEETS_EXPORT_URL,
    DriveAccessDenied,
    DriveError,
    DriveNotFound,
    DriveUnavailable,
    PublicDriveProvider,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"
XLSX_BYTES = b"PK\x03\x04fake-xlsx-content"
DOCX_BYTES = b"PK\x03\x04fake-docx-content"


def _response(
    status: int = 200,
    content: bytes = b"",
    content_type: str = "application/octet-stream",
    text: str | None = None,
) -> Mock:
    response = Mock()
    response.status_code = status
    response.content = content
    response.headers = {"content-type": content_type}
    response.text = text if text is not None else content.decode("utf-8", "replace")
    return response


def _provider(session: Mock, retries: int = 3) -> PublicDriveProvider:
    return PublicDriveProvider(session=session, retries=retries, sleep=lambda _: None)


class ExportSpreadsheetTests(unittest.TestCase):
    def test_exports_xlsx_and_returns_hash(self) -> None:
        session = Mock()
        session.get.return_value = _response(content=XLSX_BYTES)

        downloaded = _provider(session).export_spreadsheet_xlsx("sheet-id")

        self.assertEqual(downloaded.content, XLSX_BYTES)
        self.assertEqual(downloaded.sha256, hashlib.sha256(XLSX_BYTES).hexdigest())
        request = session.get.call_args
        self.assertEqual(request.args[0], SHEETS_EXPORT_URL.format(file_id="sheet-id"))
        self.assertEqual(request.kwargs["params"], {"format": "xlsx"})

    def test_exports_document_docx(self) -> None:
        session = Mock()
        session.get.return_value = _response(content=DOCX_BYTES)

        downloaded = _provider(session).export_document_docx("doc-id")

        self.assertEqual(downloaded.content, DOCX_BYTES)
        self.assertEqual(
            session.get.call_args.args[0], DOCS_EXPORT_URL.format(file_id="doc-id")
        )

    def test_exports_document_txt_as_text(self) -> None:
        session = Mock()
        session.get.return_value = _response(
            content="Бриф проекта".encode("utf-8"),
            content_type="text/plain; charset=utf-8",
        )

        text = _provider(session).export_document_txt("doc-id")

        self.assertEqual(text, "Бриф проекта")
        self.assertEqual(session.get.call_args.kwargs["params"], {"format": "txt"})

    def test_raises_access_denied_for_403(self) -> None:
        session = Mock()
        session.get.return_value = _response(status=403)

        with self.assertRaises(DriveAccessDenied):
            _provider(session).export_spreadsheet_xlsx("sheet-id")

    def test_raises_not_found_for_404(self) -> None:
        session = Mock()
        session.get.return_value = _response(status=404)

        with self.assertRaises(DriveNotFound):
            _provider(session).export_spreadsheet_xlsx("sheet-id")

    def test_detects_login_page_instead_of_file(self) -> None:
        session = Mock()
        session.get.return_value = _response(
            content=b"<html><body>",
            content_type="text/html; charset=utf-8",
            text="<html><body>Войдите в аккаунт Google</body></html>",
        )

        with self.assertRaises(DriveAccessDenied):
            _provider(session).export_spreadsheet_xlsx("sheet-id")

    def test_rejects_html_that_is_not_a_login_page(self) -> None:
        session = Mock()
        session.get.return_value = _response(
            content=b"<html><body>",
            content_type="text/html; charset=utf-8",
            text="<html><body>Что-то пошло не так</body></html>",
        )

        with self.assertRaises(DriveError):
            _provider(session).export_spreadsheet_xlsx("sheet-id")

    def test_rejects_broken_xlsx_payload(self) -> None:
        session = Mock()
        session.get.return_value = _response(content=b"not-a-zip")

        with self.assertRaises(DriveError):
            _provider(session).export_spreadsheet_xlsx("sheet-id")


class RetryTests(unittest.TestCase):
    def test_retries_rate_limit_and_returns_file(self) -> None:
        session = Mock()
        session.get.side_effect = [
            _response(status=429),
            _response(status=503),
            _response(content=XLSX_BYTES),
        ]

        downloaded = _provider(session).export_spreadsheet_xlsx("sheet-id")

        self.assertEqual(downloaded.content, XLSX_BYTES)
        self.assertEqual(session.get.call_count, 3)

    def test_raises_after_connection_errors(self) -> None:
        session = Mock()
        session.get.side_effect = requests.ConnectionError("dns failed")

        with self.assertRaises(DriveUnavailable):
            _provider(session, retries=2).export_spreadsheet_xlsx("sheet-id")
        self.assertEqual(session.get.call_count, 3)


class FolderListingTests(unittest.TestCase):
    def test_parses_public_folder_view(self) -> None:
        session = Mock()
        session.get.return_value = _response(
            content=(FIXTURES_DIR / "folder_view.html").read_bytes(),
            content_type="text/html; charset=utf-8",
        )

        items = _provider(session).list_children("media-folder-id")

        self.assertEqual(len(items), 3)
        self.assertEqual(items[0].name, "01_Точка_Красоты")
        self.assertEqual(items[0].file_id, "1AaBbCcDdEeFfGg")
        self.assertTrue(items[0].is_folder)
        self.assertEqual(items[1].name, "02_Жидкий_хлеб_Лукьяново")
        self.assertFalse(items[2].is_folder)
        self.assertEqual(
            items[2].web_view_link,
            "https://drive.google.com/file/d/3MmNnBbVvCcXxZz/view",
        )

    def test_rejects_empty_folder_id(self) -> None:
        with self.assertRaises(ValueError):
            _provider(Mock()).list_children("  ")


if __name__ == "__main__":
    unittest.main()

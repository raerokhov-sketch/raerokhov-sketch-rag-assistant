import unittest
from pathlib import Path
from unittest.mock import Mock

from rag_assistant.sheets.client import GoogleSheetsClient
from rag_assistant.sheets.errors import (
    SheetsConfigError,
    SheetsNotFoundError,
    SheetsPermissionError,
    SheetsUnavailableError,
)


class _HttpError(Exception):
    def __init__(self, status: int) -> None:
        self.resp = type("Resp", (), {"status": status})()
        super().__init__(f"HTTP {status}")


def _client(service, *, retries: int = 0) -> GoogleSheetsClient:
    return GoogleSheetsClient(
        service_account_json=Path("unused.json"),
        spreadsheet_id="spreadsheet-id",
        service=service,
        retries=retries,
        sleep=lambda _delay: None,
    )


class GoogleSheetsClientTests(unittest.TestCase):
    def test_read_values_uses_quoted_a1_and_formatted_value(self) -> None:
        service = Mock()
        values = service.spreadsheets.return_value.values.return_value
        values.get.return_value.execute.return_value = {
            "values": [["plan_id", "date"]]
        }
        client = _client(service)

        rows = client.read_values("O'Brien", "A1:B1")

        self.assertEqual(rows, [["plan_id", "date"]])
        kwargs = values.get.call_args.kwargs
        self.assertEqual(kwargs["range"], "'O''Brien'!A1:B1")
        self.assertEqual(kwargs["valueRenderOption"], "FORMATTED_VALUE")

    def test_append_uses_raw_values(self) -> None:
        service = Mock()
        values = service.spreadsheets.return_value.values.return_value
        values.append.return_value.execute.return_value = {
            "updates": {"updatedRange": "'12_Контент-планы'!A2:M2"}
        }
        client = _client(service)

        updated = client.append_rows("12_Контент-планы", [["p1", "d1"]])

        self.assertIn("A2:M2", updated)
        kwargs = values.append.call_args.kwargs
        self.assertEqual(kwargs["range"], "'12_Контент-планы'!A1")
        self.assertEqual(kwargs["valueInputOption"], "RAW")
        self.assertEqual(kwargs["insertDataOption"], "INSERT_ROWS")

    def test_update_values_uses_quoted_a1(self) -> None:
        service = Mock()
        values = service.spreadsheets.return_value.values.return_value
        client = _client(service)

        client.update_values("Мой лист", "K2:L2", [["approved", "pub-1"]])

        kwargs = values.update.call_args.kwargs
        self.assertEqual(kwargs["range"], "'Мой лист'!K2:L2")
        self.assertEqual(kwargs["valueInputOption"], "RAW")

    def test_permission_error_is_mapped(self) -> None:
        service = Mock()
        values = service.spreadsheets.return_value.values.return_value
        values.get.return_value.execute.side_effect = _HttpError(403)

        with self.assertRaises(SheetsPermissionError):
            _client(service).read_values("Лист", "A1")

    def test_not_found_error_is_mapped(self) -> None:
        service = Mock()
        values = service.spreadsheets.return_value.values.return_value
        values.get.return_value.execute.side_effect = _HttpError(404)

        with self.assertRaises(SheetsNotFoundError):
            _client(service).read_values("Лист", "A1")

    def test_retryable_error_is_retried(self) -> None:
        service = Mock()
        values = service.spreadsheets.return_value.values.return_value
        values.get.return_value.execute.side_effect = [
            _HttpError(503),
            {"values": [["ok"]]},
        ]
        client = _client(service, retries=1)

        rows = client.read_values("Лист", "A1")

        self.assertEqual(rows, [["ok"]])
        self.assertEqual(values.get.return_value.execute.call_count, 2)

    def test_retryable_error_after_retries_is_unavailable(self) -> None:
        service = Mock()
        values = service.spreadsheets.return_value.values.return_value
        values.get.return_value.execute.side_effect = _HttpError(503)

        with self.assertRaises(SheetsUnavailableError):
            _client(service, retries=1).read_values("Лист", "A1")

    def test_empty_spreadsheet_id_raises_config_error(self) -> None:
        with self.assertRaises(SheetsConfigError):
            GoogleSheetsClient(
                service_account_json=Path("unused.json"),
                spreadsheet_id="  ",
                service=Mock(),
            )


if __name__ == "__main__":
    unittest.main()

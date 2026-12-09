import importlib.util
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from fake_sheets import FakeSheetsClient

from rag_assistant.sheets.schema import PLAN_COLUMNS, PUBLICATION_COLUMNS
from rag_assistant.sheets.writer import SheetsWriter

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sheets_smoke_test.py"
_SPEC = importlib.util.spec_from_file_location("sheets_smoke_test", SCRIPT)
smoke = importlib.util.module_from_spec(_SPEC)
assert _SPEC and _SPEC.loader
_SPEC.loader.exec_module(smoke)

PLANS = "12_Контент-планы"
PUBLICATIONS = "11_Реестр публикаций"


def _client() -> FakeSheetsClient:
    return FakeSheetsClient(
        {
            PLANS: [list(PLAN_COLUMNS)],
            PUBLICATIONS: [list(PUBLICATION_COLUMNS)],
        }
    )


class SmokeScriptTests(unittest.TestCase):
    def test_guard_blocks_same_id_as_knowledge(self) -> None:
        with patch.object(smoke, "GOOGLE_SPREADSHEET_ID", "same"), patch.object(
            smoke, "KNOWLEDGE_SHEET_ID", "same"
        ):
            with self.assertRaises(SystemExit):
                smoke.assert_safe_target(write=True, cleanup=False)

    def test_guard_allows_copy_id(self) -> None:
        with patch.object(smoke, "GOOGLE_SPREADSHEET_ID", "copy"), patch.object(
            smoke, "KNOWLEDGE_SHEET_ID", "production"
        ):
            smoke.assert_safe_target(write=True, cleanup=True)

    def test_read_only_checks_both_headers(self) -> None:
        client = _client()
        writer = SheetsWriter(
            client, plans_sheet=PLANS, publications_sheet=PUBLICATIONS
        )

        smoke._print_read_only(client, writer)

        self.assertEqual(client.append_calls, [])
        self.assertEqual(client.update_calls, [])
        self.assertEqual(client.delete_calls, [])

    def test_write_and_cleanup_selftest_rows(self) -> None:
        client = _client()
        writer = SheetsWriter(
            client, plans_sheet=PLANS, publications_sheet=PUBLICATIONS
        )
        args = Namespace(
            date="2026-12-04",
            location="TK",
            topic="selftest",
            format="Пост",
        )
        draft = smoke._make_selftest_draft(args)

        with patch.object(smoke, "GOOGLE_SHEET_PLANS", PLANS):
            smoke._write_selftest(writer, draft)
            self.assertEqual(len(client.sheets[PLANS]), 2)
            removed = smoke._cleanup_selftest(client, writer)

        self.assertEqual(removed, 1)
        self.assertEqual(len(client.sheets[PLANS]), 1)


if __name__ == "__main__":
    unittest.main()

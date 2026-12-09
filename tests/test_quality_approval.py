import tempfile
import unittest
from datetime import date
from pathlib import Path

from openpyxl import Workbook, load_workbook
from quality_fixtures import (
    PLAN_TK,
    TODAY,
    TK_TEXT,
    facts_tk,
    good_judge,
    strict_judge,
    valid_post_tk,
)
from workbook_sheets_client import writer_for_workbook

from rag_assistant.content.quality_models import QualityGateError
from rag_assistant.content.sheet_writer import approve_plan, approve_post
from rag_assistant.sheets.schema import PLAN_COLUMNS, PUBLICATION_COLUMNS

PUBLICATION_SHEET = "11_Реестр публикаций"
PLAN_SHEET = "12_Контент-планы"


def _write_workbook(path: Path) -> None:
    workbook = Workbook()
    publications = workbook.active
    publications.title = PUBLICATION_SHEET
    publications.append(list(PUBLICATION_COLUMNS))
    plans = workbook.create_sheet(PLAN_SHEET)
    plans.append(list(PLAN_COLUMNS))
    workbook.save(path)


def _headers(path: Path, title: str) -> list[str]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = next(item for item in workbook.worksheets if item.title == title)
        row = next(sheet.iter_rows(values_only=True))
    finally:
        workbook.close()
    return [str(value or "") for value in row]


def _records(path: Path, title: str) -> list[dict[str, object]]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = next(item for item in workbook.worksheets if item.title == title)
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()
    headers = [str(value or "") for value in rows[0]]
    return [
        dict(zip(headers, row))
        for row in rows[1:]
        if any(value not in (None, "") for value in row)
    ]


class ApprovalGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.root = Path(self._temporary.name)
        self.path = self.root / "knowledge.xlsx"
        self.reports = self.root / "reports"
        _write_workbook(self.path)
        self.writer = writer_for_workbook(self.path)
        approve_plan(PLAN_TK, self.writer)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _approve(self, draft, **kwargs):
        kwargs.setdefault("today", TODAY)
        return approve_post(
            draft,
            self.writer,
            facts=facts_tk(),
            reports_dir=self.reports,
            **kwargs,
        )

    def test_rejected_post_is_not_written_to_excel(self) -> None:
        draft = valid_post_tk(text=TK_TEXT + " Женская стрижка стоит 999 ₽.")

        with self.assertRaises(QualityGateError) as context:
            self._approve(draft, judge=good_judge)

        self.assertEqual(context.exception.report.decision, "rejected")
        self.assertTrue(context.exception.report_path.exists())
        self.assertEqual(_records(self.path, PUBLICATION_SHEET), [])
        self.assertEqual(_records(self.path, PLAN_SHEET)[0]["status"], "draft")

    def test_needs_revision_post_is_not_written_to_excel(self) -> None:
        with self.assertRaises(QualityGateError) as context:
            self._approve(valid_post_tk(), judge=strict_judge)

        self.assertEqual(context.exception.report.decision, "needs_revision")
        self.assertEqual(_records(self.path, PUBLICATION_SHEET), [])
        self.assertEqual(_records(self.path, PLAN_SHEET)[0]["status"], "draft")

    def test_approved_post_writes_and_notes_contain_report(self) -> None:
        record = self._approve(
            valid_post_tk(),
            judge=good_judge,
            created_at="2026-12-03T10:05:00+00:00",
        )

        publications = _records(self.path, PUBLICATION_SHEET)
        plans = _records(self.path, PLAN_SHEET)
        self.assertEqual(len(publications), 1)
        published = publications[0]
        self.assertEqual(published["status"], "approved")
        self.assertIn(published["published_at"], (None, ""))
        self.assertIn("CQG: approve", str(published["notes"]))
        self.assertIn(
            Path(record["validation_report_path"]).name,
            str(published["notes"]),
        )
        self.assertEqual(plans[0]["publication_id"], record["publication_id"])
        self.assertEqual(plans[0]["status"], "approved")
        self.assertTrue(Path(record["validation_report_path"]).is_file())

    def test_record_contains_extra_keys_but_not_written_to_excel(self) -> None:
        record = self._approve(valid_post_tk(), judge=good_judge)

        self.assertIn("validation_report_path", record)
        headers = _headers(self.path, PUBLICATION_SHEET)
        self.assertEqual(headers, list(PUBLICATION_COLUMNS))
        self.assertNotIn("validation_report_path", headers)

    def test_today_and_created_at_are_independent(self) -> None:
        self._approve(
            valid_post_tk(date="2026-12-08"),
            judge=good_judge,
            today=date(2026, 11, 1),
            created_at="2026-12-03T10:05:00+00:00",
        )

        published = _records(self.path, PUBLICATION_SHEET)[0]
        self.assertEqual(published["date"], "2026-12-08")
        self.assertEqual(published["created_at"], "2026-12-03T10:05:00+00:00")


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook
from quality_fixtures import (
    PLAN_TK,
    TODAY,
    TK_TEXT,
    facts_tk,
    good_judge,
    valid_post_tk,
)
from workbook_sheets_client import writer_for_workbook

from rag_assistant.content.drafts import save_post_draft
from rag_assistant.content.quality_migration import migrate_post_drafts
from rag_assistant.sheets.schema import PLAN_COLUMNS, PUBLICATION_COLUMNS


def _write_workbook(path: Path) -> None:
    workbook = Workbook()
    publications = workbook.active
    publications.title = "11_Реестр публикаций"
    publications.append(list(PUBLICATION_COLUMNS))
    plans = workbook.create_sheet("12_Контент-планы")
    plans.append(list(PLAN_COLUMNS))
    workbook.save(path)


class MigrationDryRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.root = Path(self._temporary.name)
        self.drafts = self.root / "post_drafts"
        self.drafts.mkdir()
        self.path = self.root / "knowledge.xlsx"
        _write_workbook(self.path)
        writer_for_workbook(self.path).append_plans([PLAN_TK])
        self.output = self.root / "migration_report.json"
        self.reports = self.root / "reports"

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _run(self):
        return migrate_post_drafts(
            drafts_dir=self.drafts,
            output_path=self.output,
            workbook_path=self.path,
            facts_provider=lambda draft: facts_tk(),
            judge=good_judge,
            today=TODAY,
            report_dir=self.reports,
        )

    def test_migration_dry_run_writes_report_without_excel_changes(self) -> None:
        save_post_draft(valid_post_tk(), self.drafts)
        save_post_draft(
            valid_post_tk(
                plan_id=PLAN_TK.plan_id,
                text=TK_TEXT + " Женская стрижка стоит 999 ₽.",
            ),
            self.drafts,
        )
        before = self.path.read_bytes()

        payload = self._run()

        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(payload["drafts_total"], 2)
        self.assertEqual(payload["summary"]["approve"], 1)
        self.assertEqual(payload["summary"]["rejected"], 1)
        self.assertTrue(self.output.is_file())
        saved = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(saved["schema_version"], 1)
        self.assertTrue(
            any(
                result["legacy_skip"] is False
                and result["decision"] == "approve"
                and result["score"] is not None
                for result in saved["results"]
            )
        )

    def test_migration_marks_legacy_skip_for_missing_plan_row(self) -> None:
        save_post_draft(valid_post_tk(plan_id="plan-unknown"), self.drafts)

        payload = self._run()

        self.assertEqual(payload["summary"]["skipped"], 1)
        result = payload["results"][0]
        self.assertTrue(result["legacy_skip"])
        self.assertEqual(result["skip_reason"], "plan_row_missing")
        self.assertIsNone(result["score"])
        self.assertIsNone(result["decision"])


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from quality_fixtures import PLAN_TK, facts_tk, plan_row, valid_post_tk

from rag_assistant.cli import run_approve_post, run_generate_post, run_validate_post
from rag_assistant.content.quality_models import QualityGateError

PLAN_ROW = {**plan_row(PLAN_TK), "status": "draft"}


class _Writer:
    def find_plan_row(self, plan_id, date="", topic=""):
        return PLAN_ROW

    def read_plans(self):
        return [PLAN_ROW]


class CliGeneratePostTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.path = Path(self._temporary.name) / "pub.json"
        self.path.write_text("{}", encoding="utf-8")
        self.draft = valid_post_tk()
        self.report = SimpleNamespace(
            decision="approve",
            score=95.0,
            issues=[],
            errors=lambda: [],
            warnings=lambda: [],
        )

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_generate_post_returns_draft(self) -> None:
        with patch(
            "rag_assistant.cli.build_sheets_writer", return_value=_Writer()
        ), patch(
            "rag_assistant.content.post_generator.generate_post",
            return_value=self.draft,
        ):
            result = run_generate_post(PLAN_ROW["plan_id"])

        self.assertEqual(result, self.draft)

    def test_validate_post_saves_report(self) -> None:
        with patch(
            "rag_assistant.cli.build_sheets_writer", return_value=_Writer()
        ), patch(
            "rag_assistant.cli._draft_path", return_value=self.path
        ), patch(
            "rag_assistant.content.drafts.load_post_draft", return_value=self.draft
        ), patch(
            "rag_assistant.content.facts.collect_facts", return_value=facts_tk()
        ), patch(
            "rag_assistant.content.quality_gate.validate_post_draft",
            return_value=self.report,
        ), patch(
            "rag_assistant.content.quality_reports.save_validation_report",
            return_value="report.json",
        ):
            report = run_validate_post("pub-1")

        self.assertEqual(report.decision, "approve")

    def test_approve_post_writes_only_on_approve(self) -> None:
        record = {"publication_id": "pub-1"}
        with patch(
            "rag_assistant.cli.build_sheets_writer", return_value=_Writer()
        ), patch(
            "rag_assistant.cli._draft_path", return_value=self.path
        ), patch(
            "rag_assistant.content.drafts.load_post_draft", return_value=self.draft
        ), patch(
            "rag_assistant.content.facts.collect_facts", return_value=facts_tk()
        ), patch(
            "rag_assistant.content.sheet_writer.approve_post",
            return_value=record,
        ) as approve:
            result = run_approve_post("pub-1")

        self.assertEqual(result, record)
        approve.assert_called_once()

    def test_approve_post_rejected_does_not_write(self) -> None:
        failing = QualityGateError(
            SimpleNamespace(decision="rejected", score=20.0, issues=[]),
            Path("report.json"),
        )
        with patch(
            "rag_assistant.cli.build_sheets_writer", return_value=_Writer()
        ), patch(
            "rag_assistant.cli._draft_path", return_value=self.path
        ), patch(
            "rag_assistant.content.drafts.load_post_draft", return_value=self.draft
        ), patch(
            "rag_assistant.content.facts.collect_facts", return_value=facts_tk()
        ), patch(
            "rag_assistant.content.sheet_writer.approve_post",
            side_effect=failing,
        ) as approve:
            result = run_approve_post("pub-1")

        self.assertIsNone(result)
        approve.assert_called_once()


if __name__ == "__main__":
    unittest.main()

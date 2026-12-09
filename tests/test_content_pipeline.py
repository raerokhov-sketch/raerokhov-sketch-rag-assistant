import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook
from quality_fixtures import TODAY, facts_tk, good_judge
from workbook_sheets_client import writer_for_workbook

from rag_assistant.content.drafts import (
    PLAN_STATUS_APPROVED,
    PLAN_STATUS_DRAFT,
    POST_STATUS_APPROVED,
    ContentPlanDraft,
    PostDraft,
    content_hash_for,
    load_plan_drafts,
    load_post_draft,
    save_plan_drafts,
    save_post_draft,
)
from rag_assistant.content.quality_models import QualityGateError
from rag_assistant.content.post_pipeline import build_post_draft
from rag_assistant.content.sheet_writer import approve_plan, approve_post
from rag_assistant.sheets.errors import SheetHeaderError
from rag_assistant.sheets.schema import PLAN_COLUMNS, PUBLICATION_COLUMNS

PUBLICATION_SHEET = "11_Реестр публикаций"
PLAN_SHEET = "12_Контент-планы"


def _plan(**overrides: str) -> ContentPlanDraft:
    values = {
        "location_id": "TK",
        "period_start": "2026-12-07",
        "period_end": "2026-12-13",
        "date": "2026-12-08",
        "day_of_week": "Вторник",
        "format": "Пост",
        "topic": "Зимний уход за волосами",
        "idea": "Советы мастера и запись",
    }
    values.update(overrides)
    return ContentPlanDraft(**values)


def _post(**overrides: str) -> PostDraft:
    values = {
        "plan_id": _plan().plan_id,
        "date": "2026-12-08",
        "location_id": "TK",
        "platform": "Telegram",
        "format": "Пост",
        "topic": "Зимний уход за волосами",
        "title": "Зимний уход за волосами",
        "text": (
            "Зимой волосы требуют бережного внимания. Мастер подберёт "
            "подходящий вариант и ответит на вопросы. В салоне помогут "
            "выбрать формат визита и подскажут, что подготовить заранее. "
            "Запишитесь через онлайн-запись салона."
        ),
        "hashtags": "#БьютиМенжинского #УходЗаВолосами #Москва",
        "cta": "Запишитесь через онлайн-запись салона.",
        "visual_description": "Нейтральный фон, мастер за работой.",
    }
    values.update(overrides)
    return PostDraft(**values)


def _write_workbook(path: Path) -> None:
    workbook = Workbook()
    publications = workbook.active
    publications.title = PUBLICATION_SHEET
    publications.append(list(PUBLICATION_COLUMNS))
    plans = workbook.create_sheet(PLAN_SHEET)
    plans.append(list(PLAN_COLUMNS))
    workbook.save(path)


def _records(path: Path, title: str) -> list[dict[str, object]]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = next(
            candidate for candidate in workbook.worksheets if candidate.title == title
        )
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()
    headers = [str(value or "") for value in rows[0]]
    return [
        dict(zip(headers, row))
        for row in rows[1:]
        if any(value not in (None, "") for value in row)
    ]


class PlanDraftTests(unittest.TestCase):
    def test_plan_id_is_derived_from_period_date_topic_and_idea(self) -> None:
        draft = _plan()

        self.assertTrue(draft.plan_id.startswith("plan-TK-2026-12-08-"))
        self.assertEqual(len(draft.plan_id.rsplit("-", 1)[1]), 8)
        self.assertEqual(draft.plan_id, _plan().plan_id)

    def test_same_period_with_different_topics_gets_different_ids(self) -> None:
        first = _plan()
        second = _plan(topic="Стрижка перед праздниками", idea="Другой угол")

        self.assertEqual(first.period_start, second.period_start)
        self.assertEqual(first.period_end, second.period_end)
        self.assertNotEqual(first.plan_id, second.plan_id)

    def test_same_topic_with_different_idea_gets_different_ids(self) -> None:
        first = _plan(idea="Советы мастера")
        second = _plan(idea="Разбор ошибок ухода")

        self.assertNotEqual(first.plan_id, second.plan_id)

    def test_validation_rejects_blank_topic(self) -> None:
        with self.assertRaises(ValueError):
            _plan(topic=" ").validate()

    def test_draft_roundtrip_keeps_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "content_plan_draft.json"
            draft = _plan()

            save_plan_drafts([draft], path)
            payload = json.loads(path.read_text(encoding="utf-8"))
            loaded = load_plan_drafts(path)

        self.assertEqual(payload["drafts"][0]["plan_id"], draft.plan_id)
        self.assertEqual(loaded, [draft])


class PostDraftTests(unittest.TestCase):
    def test_post_draft_is_saved_outside_excel(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory) / "post_drafts"
            draft = _post()

            path = save_post_draft(draft, directory)
            payload = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(path.name, f"{draft.publication_id}.json")
        self.assertEqual(payload["status"], "draft")
        self.assertEqual(payload["source_mode"], "plan")
        self.assertEqual(payload["content_hash"], content_hash_for(draft.text))
        self.assertTrue(draft.publication_id.startswith("pub-"))

    def test_post_draft_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = save_post_draft(_post(), Path(temporary_directory))
            loaded = load_post_draft(path)

        self.assertEqual(loaded, _post())

    def test_post_is_built_from_plan_row(self) -> None:
        row = _plan().to_sheet_row()
        draft = build_post_draft(
            row,
            platform="Telegram",
            title="Зимний уход",
            text="Текст поста.",
        )

        self.assertEqual(draft.plan_id, _plan().plan_id)
        self.assertEqual(draft.topic, row["topic"])
        self.assertEqual(draft.format, row["format"])
        self.assertEqual(draft.status, "draft")


class SheetWriterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.path = Path(self._temporary.name) / "knowledge.xlsx"
        self.reports = Path(self._temporary.name) / "reports"
        _write_workbook(self.path)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_approved_plan_is_written_with_draft_status(self) -> None:
        writer = writer_for_workbook(self.path)
        outcome = approve_plan(_plan(), writer)
        records = _records(self.path, PLAN_SHEET)

        self.assertEqual(len(outcome.created), 1)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["plan_id"], _plan().plan_id)
        self.assertEqual(records[0]["status"], PLAN_STATUS_DRAFT)
        self.assertIn(records[0]["publication_id"], (None, ""))

    def test_duplicate_plan_is_skipped(self) -> None:
        writer = writer_for_workbook(self.path)
        approve_plan(_plan(), writer)

        outcome = approve_plan(_plan(), writer)

        self.assertEqual(outcome.created, ())
        self.assertEqual(outcome.skipped, (_plan().plan_id,))
        self.assertEqual(len(_records(self.path, PLAN_SHEET)), 1)

    def test_approved_post_is_written_and_plan_is_linked(self) -> None:
        writer = writer_for_workbook(self.path)
        approve_plan(_plan(), writer)
        draft = _post()

        record = approve_post(
            draft,
            writer,
            created_at="2026-12-03T10:05:00+00:00",
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
            reports_dir=self.reports,
        )
        publications = _records(self.path, PUBLICATION_SHEET)
        plans = _records(self.path, PLAN_SHEET)

        self.assertEqual(len(publications), 1)
        published = publications[0]
        self.assertEqual(published["publication_id"], draft.publication_id)
        self.assertEqual(published["status"], POST_STATUS_APPROVED)
        self.assertIn(published["published_at"], (None, ""))
        self.assertEqual(published["created_at"], "2026-12-03T10:05:00+00:00")
        self.assertEqual(published["content_hash"], draft.content_hash)
        self.assertEqual(published["source_mode"], "plan")
        self.assertIn("CQG: approve", str(published["notes"]))
        self.assertIn(
            Path(record["validation_report_path"]).name,
            str(published["notes"]),
        )
        self.assertEqual(record["publication_id"], draft.publication_id)
        self.assertEqual(plans[0]["publication_id"], draft.publication_id)
        self.assertEqual(plans[0]["status"], PLAN_STATUS_APPROVED)

    def test_approve_post_requires_plan_row(self) -> None:
        writer = writer_for_workbook(self.path)
        with self.assertRaises(QualityGateError):
            approve_post(
                _post(),
                writer,
                facts=facts_tk(),
                judge=good_judge,
                today=TODAY,
                reports_dir=self.reports,
            )

        self.assertEqual(_records(self.path, PUBLICATION_SHEET), [])

    def test_writer_rejects_sheet_with_wrong_headers(self) -> None:
        path = Path(self._temporary.name) / "broken.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = PLAN_SHEET
        sheet.append(["plan_id", "date", "topic"])
        workbook.save(path)

        with self.assertRaises(SheetHeaderError):
            approve_plan(_plan(), writer_for_workbook(path))

    def test_written_plan_row_is_readable_by_writer(self) -> None:
        writer = writer_for_workbook(self.path)
        approve_plan(_plan(), writer)

        row = writer.find_plan_row(
            _plan().plan_id,
            "2026-12-08",
            "Зимний уход за волосами",
        )

        self.assertIsNotNone(row)
        self.assertEqual(row["plan_id"], _plan().plan_id)
        self.assertEqual(row["status"], PLAN_STATUS_DRAFT)


if __name__ == "__main__":
    unittest.main()

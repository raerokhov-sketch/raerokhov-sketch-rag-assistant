import unittest

from fake_sheets import FakeSheetsClient

from rag_assistant.content.drafts import ContentPlanDraft
from rag_assistant.sheets.errors import (
    PlanDateConflictError,
    SheetHeaderError,
    SheetNotFoundError,
    SheetsConflictError,
    SheetsPermissionError,
    SheetsVerificationError,
)
from rag_assistant.sheets.schema import PLAN_COLUMNS, PUBLICATION_COLUMNS
from rag_assistant.sheets.writer import SheetsWriter

PLANS_SHEET = "12_Контент-планы"
PUBLICATIONS_SHEET = "11_Реестр публикаций"


def _draft(index: int, **overrides: str) -> ContentPlanDraft:
    values = {
        "location_id": "TK",
        "period_start": "2026-12-04",
        "period_end": "2026-12-10",
        "date": f"2026-12-{4 + index:02d}",
        "day_of_week": "Пятница",
        "format": "Пост",
        "topic": f"Тема {index}",
        "idea": "Идея",
        "free_slots": "",
        "notes": "",
    }
    values.update(overrides)
    return ContentPlanDraft(**values)


def _drafts() -> list[ContentPlanDraft]:
    return [_draft(index) for index in range(7)]


def _client() -> FakeSheetsClient:
    return FakeSheetsClient(
        {
            PLANS_SHEET: [list(PLAN_COLUMNS)],
            PUBLICATIONS_SHEET: [list(PUBLICATION_COLUMNS)],
        }
    )


def _writer(client: FakeSheetsClient) -> SheetsWriter:
    return SheetsWriter(
        client,
        plans_sheet=PLANS_SHEET,
        publications_sheet=PUBLICATIONS_SHEET,
    )


class SheetsWriterTests(unittest.TestCase):
    def test_appends_seven_plan_rows_for_week(self) -> None:
        client = _client()
        outcome = _writer(client).append_plans(_drafts())

        self.assertTrue(outcome.verified)
        self.assertEqual(len(outcome.created), 7)
        self.assertEqual(outcome.skipped, ())
        self.assertEqual(len(client.sheets[PLANS_SHEET]), 8)
        first = client.sheets[PLANS_SHEET][1]
        last = client.sheets[PLANS_SHEET][7]
        self.assertEqual(first[PLAN_COLUMNS.index("date")], "2026-12-04")
        self.assertEqual(last[PLAN_COLUMNS.index("date")], "2026-12-10")

    def test_repeat_append_skips_existing_plan_ids(self) -> None:
        client = _client()
        writer = _writer(client)
        writer.append_plans(_drafts())
        calls_before = len(client.append_calls)

        outcome = writer.append_plans(_drafts())

        self.assertEqual(outcome.created, ())
        self.assertEqual(len(outcome.skipped), 7)
        self.assertEqual(len(client.append_calls), calls_before)
        self.assertEqual(len(client.sheets[PLANS_SHEET]), 8)

    def test_duplicate_location_date_with_other_plan_id_is_conflict(self) -> None:
        client = _client()
        writer = _writer(client)
        writer.append_plans([_draft(0)])
        different = _draft(0, topic="Другая тема", idea="Другая идея")

        with self.assertRaises(PlanDateConflictError) as context:
            writer.append_plans([different])

        self.assertEqual(len(context.exception.conflicts), 1)
        self.assertEqual(context.exception.conflicts[0].date, "2026-12-04")
        self.assertEqual(len(client.sheets[PLANS_SHEET]), 2)
        self.assertEqual(len(client.append_calls), 1)

    def test_changed_headers_abort_write(self) -> None:
        client = _client()
        client.sheets[PLANS_SHEET][0][0] = "id"
        client.sheets[PLANS_SHEET][0].pop()

        with self.assertRaises(SheetHeaderError) as context:
            _writer(client).append_plans(_drafts())

        self.assertIn("plan_id", context.exception.expected)
        self.assertEqual(client.append_calls, [])

    def test_missing_sheet_lists_available_titles(self) -> None:
        client = _client()
        del client.sheets[PLANS_SHEET]

        with self.assertRaises(SheetNotFoundError) as context:
            _writer(client).append_plans(_drafts())

        self.assertIn(PUBLICATIONS_SHEET, context.exception.available)
        self.assertEqual(client.append_calls, [])

    def test_permission_denied_is_reported(self) -> None:
        client = _client()
        client.permission_denied = True

        with self.assertRaises(SheetsPermissionError):
            _writer(client).append_plans(_drafts())

        self.assertEqual(client.append_calls, [])

    def test_plan_link_updates_publication_and_status(self) -> None:
        client = _client()
        writer = _writer(client)
        writer.append_plans([_draft(0)])
        draft = _draft(0)

        self.assertTrue(
            writer.update_plan_link(
                draft.plan_id, draft.date, draft.topic, "pub-1", "approved"
            )
        )
        row = client.sheets[PLANS_SHEET][1]
        self.assertEqual(row[PLAN_COLUMNS.index("publication_id")], "pub-1")
        self.assertEqual(row[PLAN_COLUMNS.index("status")], "approved")

        updates_before = len(client.update_calls)
        self.assertTrue(
            writer.update_plan_link(
                draft.plan_id, draft.date, draft.topic, "pub-1", "approved"
            )
        )
        self.assertEqual(len(client.update_calls), updates_before)

    def test_publication_append_is_idempotent(self) -> None:
        client = _client()
        writer = _writer(client)
        record = {
            "publication_id": "pub-1",
            "date": "2026-12-04",
            "location_id": "TK",
            "platform": "Telegram",
            "format": "Пост",
            "topic": "Тема",
            "title": "Заголовок",
            "text": "Текст",
            "hashtags": "#тег",
            "cta": "CTA",
            "visual_description": "",
            "status": "approved",
            "source_mode": "plan",
            "created_at": "2026-12-03T10:00:00+00:00",
            "published_at": "",
            "content_hash": "hash-1",
            "notes": "",
        }

        first = writer.append_publication(record)
        second = writer.append_publication(record)
        self.assertEqual(first.created, ("pub-1",))
        self.assertEqual(second.skipped, ("pub-1",))
        self.assertEqual(len(client.sheets[PUBLICATIONS_SHEET]), 2)

        with self.assertRaises(SheetsConflictError):
            writer.append_publication({**record, "content_hash": "hash-2"})

    def test_verification_failure_is_reported(self) -> None:
        client = _client()
        client.corrupt_after_append = True
        writer = _writer(client)

        with self.assertRaises(SheetsVerificationError):
            writer.append_plans(_drafts())


if __name__ == "__main__":
    unittest.main()

import unittest
from datetime import date
from pathlib import Path

from rag_assistant.content.plan_parser import (
    drafts_from_slots,
    parse_plan_reply,
)
from rag_assistant.content.validators import (
    KIND_FREE_SLOTS,
    PlanSlot,
    build_free_slots,
    build_schedule,
)

FIXTURE = Path(__file__).parent / "fixtures" / "tk_plan_2026-12-04.md"


class PlanParserTests(unittest.TestCase):
    def test_real_tk_plan_has_seven_rows_and_free_slots(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")

        drafts = parse_plan_reply(
            text,
            location_id="TK",
            start=date(2026, 12, 4),
            days=7,
        )

        self.assertEqual(len(drafts), 7)
        self.assertEqual(drafts[0].date, "2026-12-04")
        self.assertEqual(drafts[-1].date, "2026-12-10")
        self.assertEqual(drafts[0].period_start, "2026-12-04")
        self.assertEqual(drafts[0].period_end, "2026-12-10")
        self.assertEqual(
            sum(1 for draft in drafts if draft.format == "Сторис-серия"), 3
        )
        self.assertTrue(all("Свободные окна" in draft.free_slots for draft in drafts))
        self.assertTrue(all(draft.status == "draft" for draft in drafts))
        self.assertEqual(drafts[0].topic, "Зимний уход за волосами")

    def test_structured_slots_put_free_slots_into_same_day(self) -> None:
        start = date(2026, 12, 4)
        slots = build_schedule("TK", start, 7)
        free_slots = build_free_slots("TK", start, 7)
        filled = [
            PlanSlot(
                date=slot.date,
                weekday=slot.weekday,
                formation=slot.formation,
                kind=slot.kind,
                location_id=slot.location_id,
                topic="Тема · Идея",
            )
            for slot in slots
        ]

        drafts = drafts_from_slots("TK", start, 7, filled, free_slots)

        self.assertEqual(len(drafts), 7)
        free_by_date = {slot.date: slot.topic for slot in free_slots}
        for draft in drafts:
            self.assertEqual(draft.free_slots, free_by_date[date.fromisoformat(draft.date)])
        self.assertFalse(any(draft.format == KIND_FREE_SLOTS for draft in drafts))

    def test_empty_plan_raises_plan_parse_error(self) -> None:
        with self.assertRaises(Exception):
            parse_plan_reply(
                "Нет таблицы", location_id="TK", start=date(2026, 12, 4), days=7
            )


if __name__ == "__main__":
    unittest.main()

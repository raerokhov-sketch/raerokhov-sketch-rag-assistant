"""Ручной smoke-тест Google Sheets: чтение, запись и очистка selftest-строк.

Запускать только на копии таблицы. Скрипт не печатает путь и содержимое
JSON-ключа и отказывается писать, если GOOGLE_SPREADSHEET_ID совпадает
с KNOWLEDGE_SHEET_ID.
"""

import argparse
import sys
from datetime import date

from rag_assistant.config import (
    GOOGLE_SERVICE_ACCOUNT_JSON,
    GOOGLE_SHEET_PLANS,
    GOOGLE_SHEET_PUBLICATIONS,
    GOOGLE_SHEETS_RETRIES,
    GOOGLE_SHEETS_TIMEOUT,
    GOOGLE_SPREADSHEET_ID,
    KNOWLEDGE_SHEET_ID,
)
from rag_assistant.content.drafts import ContentPlanDraft
from rag_assistant.sheets.client import GoogleSheetsClient
from rag_assistant.sheets.errors import SheetsError
from rag_assistant.sheets.schema import PLAN_COLUMNS, PUBLICATION_COLUMNS
from rag_assistant.sheets.writer import SheetsWriter

SELFTEST_NOTE = "selftest"
WEEKDAYS_RU = (
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
    "Воскресенье",
)


def _build_client() -> GoogleSheetsClient:
    return GoogleSheetsClient(
        service_account_json=GOOGLE_SERVICE_ACCOUNT_JSON,
        spreadsheet_id=GOOGLE_SPREADSHEET_ID,
        retries=GOOGLE_SHEETS_RETRIES,
        timeout=GOOGLE_SHEETS_TIMEOUT,
    )


def assert_safe_target(*, write: bool, cleanup: bool) -> None:
    """Не позволяет изменять production-таблицу, совпадающую с кэшем знаний."""
    if not (write or cleanup):
        return
    if (
        GOOGLE_SPREADSHEET_ID
        and KNOWLEDGE_SHEET_ID
        and GOOGLE_SPREADSHEET_ID == KNOWLEDGE_SHEET_ID
    ):
        raise SystemExit(
            "Отказ: GOOGLE_SPREADSHEET_ID совпадает с KNOWLEDGE_SHEET_ID. "
            "Для записи укажите ID копии таблицы."
        )


def _make_selftest_draft(args) -> ContentPlanDraft:
    try:
        day = date.fromisoformat(args.date)
    except ValueError as exc:
        raise SystemExit(f"Некорректная дата --date: {args.date!r}") from exc
    return ContentPlanDraft(
        location_id=args.location,
        period_start=day.isoformat(),
        period_end=day.isoformat(),
        date=day.isoformat(),
        day_of_week=WEEKDAYS_RU[day.weekday()],
        format=args.format,
        topic=args.topic,
        idea=SELFTEST_NOTE,
        free_slots="",
        notes=SELFTEST_NOTE,
    )


def _print_read_only(client: GoogleSheetsClient, writer: SheetsWriter) -> None:
    titles = client.list_sheets()
    print("Листы: " + (", ".join(titles) if titles else "нет"))
    writer.ensure_headers(GOOGLE_SHEET_PLANS, PLAN_COLUMNS)
    writer.ensure_headers(GOOGLE_SHEET_PUBLICATIONS, PUBLICATION_COLUMNS)
    print(f"Заголовки «{GOOGLE_SHEET_PLANS}» и «{GOOGLE_SHEET_PUBLICATIONS}» в порядке.")


def _write_selftest(writer: SheetsWriter, draft: ContentPlanDraft) -> None:
    outcome = writer.append_plans([draft])
    print(
        f"Записано: {len(outcome.created)}, пропущено: {len(outcome.skipped)}, "
        f"проверено чтением: {'да' if outcome.verified else 'нет'}"
    )
    row = writer.find_plan_row(draft.plan_id, draft.date, draft.topic)
    if row is None:
        raise SheetsError("Строка selftest не найдена после контрольного чтения.")
    print("Строка плана: " + repr(row))


def _cleanup_selftest(client: GoogleSheetsClient, writer: SheetsWriter) -> int:
    rows = writer.read_plans()
    targets = [
        index + 2
        for index, row in enumerate(rows)
        if row.get("notes", "").strip() == SELFTEST_NOTE
    ]
    for row_number in sorted(targets, reverse=True):
        client.delete_rows(GOOGLE_SHEET_PLANS, row_number, row_number)
    remaining = [
        row
        for row in writer.read_plans()
        if row.get("notes", "").strip() == SELFTEST_NOTE
    ]
    print(f"Удалено selftest-строк: {len(targets)}, осталось: {len(remaining)}")
    return len(targets)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Проверка Google Sheets на копии таблицы: заголовки, запись "
            "selftest-плана, очистка. Ничего не печатает о JSON-ключе."
        )
    )
    parser.add_argument("--read-only", action="store_true", help="только чтение")
    parser.add_argument("--write", action="store_true", help="записать selftest-план")
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help="удалить строки плана с notes=selftest",
    )
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--location", default="TK")
    parser.add_argument("--topic", default="selftest")
    parser.add_argument("--format", default="Пост")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not any((args.read_only, args.write, args.cleanup)):
        parser.error("Укажите --read-only, --write и/или --cleanup.")
    if args.read_only and (args.write or args.cleanup):
        parser.error("--read-only нельзя совмещать с --write/--cleanup.")

    try:
        assert_safe_target(write=args.write, cleanup=args.cleanup)
        client = _build_client()
        writer = SheetsWriter(
            client,
            plans_sheet=GOOGLE_SHEET_PLANS,
            publications_sheet=GOOGLE_SHEET_PUBLICATIONS,
        )
        if args.read_only:
            _print_read_only(client, writer)
        if args.write:
            _write_selftest(writer, _make_selftest_draft(args))
        if args.cleanup:
            _cleanup_selftest(client, writer)
    except SheetsError as exc:
        print(f"Ошибка Google Sheets: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""openpyxl-адаптер SheetsClient только для тестов и локальных проверок."""

import re
from collections.abc import Sequence
from pathlib import Path

from openpyxl import load_workbook

from rag_assistant.sheets.errors import SheetNotFoundError
from rag_assistant.sheets.schema import (
    PLAN_SHEET_DEFAULT,
    PUBLICATION_SHEET_DEFAULT,
    column_index,
    column_letter,
)
from rag_assistant.sheets.writer import SheetsWriter

_RANGE = re.compile(r"^([A-Z]+)(\d+)?(?::([A-Z]+)(\d+)?)?$")


def _parse_range(range_a1: str) -> tuple[int, int, int, int | None]:
    match = _RANGE.match(range_a1.strip().upper())
    if match is None:
        raise ValueError(f"Некорректный A1-диапазон: {range_a1!r}")
    start_col = column_index(match.group(1))
    start_row = int(match.group(2) or 1)
    end_col = column_index(match.group(3)) if match.group(3) else start_col
    end_row = int(match.group(4)) if match.group(4) else None
    return start_col, start_row, end_col, end_row


class WorkbookSheetsClient:
    """Реализация SheetsClient поверх локального xlsx (только тесты)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.append_calls = 0
        self.update_calls = 0
        self.delete_calls: list[tuple[str, int, int]] = []

    def list_sheets(self) -> list[str]:
        workbook = load_workbook(self.path, read_only=True)
        try:
            return list(workbook.sheetnames)
        finally:
            workbook.close()

    def read_values(self, sheet: str, range_a1: str) -> list[list[str]]:
        workbook = load_workbook(self.path, read_only=True, data_only=True)
        try:
            if sheet not in workbook.sheetnames:
                raise SheetNotFoundError(sheet, list(workbook.sheetnames))
            worksheet = workbook[sheet]
            start_col, start_row, end_col, end_row = _parse_range(range_a1)
            last_row = end_row or worksheet.max_row
            result: list[list[str]] = []
            for row_number in range(start_row, last_row + 1):
                if row_number > worksheet.max_row:
                    break
                row = [
                    worksheet.cell(row=row_number, column=column).value
                    for column in range(start_col, end_col + 1)
                ]
                result.append(
                    ["" if value is None else str(value) for value in row]
                )
            return result
        finally:
            workbook.close()

    def append_rows(self, sheet: str, rows: Sequence[Sequence[str]]) -> str:
        workbook = load_workbook(self.path)
        try:
            if sheet not in workbook.sheetnames:
                raise SheetNotFoundError(sheet, list(workbook.sheetnames))
            worksheet = workbook[sheet]
            start_row = worksheet.max_row + 1
            for row in rows:
                worksheet.append(list(row))
            workbook.save(self.path)
            self.append_calls += 1
            end_row = start_row + len(rows) - 1
            last_col = column_letter(
                max((len(row) for row in rows), default=1)
            )
            return f"{sheet}!A{start_row}:{last_col}{end_row}"
        finally:
            workbook.close()

    def update_values(
        self, sheet: str, range_a1: str, values: Sequence[Sequence[str]]
    ) -> None:
        workbook = load_workbook(self.path)
        try:
            if sheet not in workbook.sheetnames:
                raise SheetNotFoundError(sheet, list(workbook.sheetnames))
            worksheet = workbook[sheet]
            start_col, start_row, _end_col, _end_row = _parse_range(range_a1)
            for row_offset, row_values in enumerate(values):
                for column_offset, value in enumerate(row_values):
                    worksheet.cell(
                        row=start_row + row_offset,
                        column=start_col + column_offset,
                        value=value,
                    )
            workbook.save(self.path)
            self.update_calls += 1
        finally:
            workbook.close()

    def delete_rows(self, sheet: str, start_row: int, end_row: int) -> None:
        if end_row < start_row:
            return
        workbook = load_workbook(self.path)
        try:
            if sheet not in workbook.sheetnames:
                raise SheetNotFoundError(sheet, list(workbook.sheetnames))
            workbook[sheet].delete_rows(start_row, end_row - start_row + 1)
            workbook.save(self.path)
            self.delete_calls.append((sheet, start_row, end_row))
        finally:
            workbook.close()


def writer_for_workbook(path: Path) -> SheetsWriter:
    return SheetsWriter(
        WorkbookSheetsClient(path),
        plans_sheet=PLAN_SHEET_DEFAULT,
        publications_sheet=PUBLICATION_SHEET_DEFAULT,
    )

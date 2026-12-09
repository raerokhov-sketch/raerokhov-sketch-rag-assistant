"""In-memory клиент Google Sheets для тестов без сети."""

import re
from collections.abc import Sequence

from rag_assistant.sheets.errors import (
    SheetNotFoundError,
    SheetsPermissionError,
    SheetsUnavailableError,
)
from rag_assistant.sheets.schema import column_index, column_letter

_RANGE = re.compile(r"^([A-Z]+)(\d+)?(?::([A-Z]+)(\d+)?)?$")


def _parse_range(range_a1: str) -> tuple[int, int, int, int | None]:
    match = _RANGE.match(range_a1.strip().upper())
    if match is None:
        raise ValueError(f"Некорректный A1-диапазон: {range_a1!r}")
    start_col = column_index(match.group(1))
    start_row = int(match.group(2) or 1)
    end_col = column_index(match.group(3)) if match.group(3) else start_col
    end_row = int(match.group(4)) if match.group(4) else None
    if end_col < start_col:
        raise ValueError(f"Некорректный диапазон: {range_a1!r}")
    return start_col, start_row, end_col, end_row


class FakeSheetsClient:
    """Хранит листы в памяти и имитирует ошибки Google API."""

    def __init__(self, sheets: dict[str, list[list[str]]] | None = None) -> None:
        self.sheets = {
            name: [list(row) for row in rows]
            for name, rows in (sheets or {}).items()
        }
        self.permission_denied = False
        self.network_error: Exception | None = None
        self.append_error: Exception | None = None
        self.update_error: Exception | None = None
        self.corrupt_after_append = False
        self.append_calls: list[tuple[str, list[list[str]]]] = []
        self.update_calls: list[tuple[str, str, list[list[str]]]] = []
        self.delete_calls: list[tuple[str, int, int]] = []
        self._corrupted = False

    def list_sheets(self) -> list[str]:
        if self.permission_denied:
            raise SheetsPermissionError("Нет прав на таблицу (fake).")
        if self.network_error is not None:
            raise self.network_error
        return list(self.sheets)

    def read_values(self, sheet: str, range_a1: str) -> list[list[str]]:
        if self.permission_denied:
            raise SheetsPermissionError("Нет прав на таблицу (fake).")
        if self.network_error is not None:
            raise self.network_error
        if sheet not in self.sheets:
            raise SheetNotFoundError(sheet, list(self.sheets))
        start_col, start_row, end_col, end_row = _parse_range(range_a1)
        rows = self.sheets[sheet]
        if self._corrupted and end_row is None and len(rows) > 1:
            rows = rows[:-1]
        last_row = len(rows) if end_row is None else end_row
        result: list[list[str]] = []
        for row_number in range(start_row, last_row + 1):
            if row_number - 1 >= len(rows):
                break
            row = rows[row_number - 1]
            result.append(
                [
                    row[index] if index < len(row) else ""
                    for index in range(start_col - 1, end_col)
                ]
            )
        return result

    def append_rows(self, sheet: str, rows: Sequence[Sequence[str]]) -> str:
        if self.permission_denied:
            raise SheetsPermissionError("Нет прав на таблицу (fake).")
        if self.network_error is not None:
            raise self.network_error
        if self.append_error is not None:
            raise self.append_error
        if sheet not in self.sheets:
            raise SheetNotFoundError(sheet, list(self.sheets))
        prepared = [list(row) for row in rows]
        self.append_calls.append((sheet, prepared))
        start_row = len(self.sheets[sheet]) + 1
        self.sheets[sheet].extend(prepared)
        end_row = start_row + len(prepared) - 1
        last_col = column_letter(
            max((len(row) for row in prepared), default=1)
        )
        if self.corrupt_after_append:
            self._corrupted = True
        return f"{sheet}!A{start_row}:{last_col}{end_row}"

    def update_values(
        self, sheet: str, range_a1: str, values: Sequence[Sequence[str]]
    ) -> None:
        if self.permission_denied:
            raise SheetsPermissionError("Нет прав на таблицу (fake).")
        if self.network_error is not None:
            raise self.network_error
        if self.update_error is not None:
            raise self.update_error
        if sheet not in self.sheets:
            raise SheetNotFoundError(sheet, list(self.sheets))
        prepared = [list(row) for row in values]
        self.update_calls.append((sheet, range_a1, prepared))
        start_col, start_row, _end_col, _end_row = _parse_range(range_a1)
        rows = self.sheets[sheet]
        for row_offset, row_values in enumerate(prepared):
            row_number = start_row + row_offset
            while len(rows) < row_number:
                rows.append([])
            target = rows[row_number - 1]
            for column_offset, value in enumerate(row_values):
                index = start_col - 1 + column_offset
                while len(target) <= index:
                    target.append("")
                target[index] = value

    @property
    def appended_rows(self) -> int:
        return sum(len(rows) for _sheet, rows in self.append_calls)

    def delete_rows(self, sheet: str, start_row: int, end_row: int) -> None:
        if self.permission_denied:
            raise SheetsPermissionError("Нет прав на таблицу (fake).")
        if self.network_error is not None:
            raise self.network_error
        if sheet not in self.sheets:
            raise SheetNotFoundError(sheet, list(self.sheets))
        self.delete_calls.append((sheet, start_row, end_row))
        rows = self.sheets[sheet]
        del rows[max(0, start_row - 1) : max(0, end_row)]

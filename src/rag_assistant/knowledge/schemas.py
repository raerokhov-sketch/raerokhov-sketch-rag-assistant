"""Модели данных базы знаний из Excel."""

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ColumnInfo:
    """Колонка листа и число заполненных под заголовком ячеек."""

    letter: str
    title: str
    filled: int


@dataclass(frozen=True)
class SheetInspection:
    """Результат проверки одного листа Excel."""

    index: int
    title: str
    hidden: bool
    header_row: int | None
    total_rows: int
    non_empty_rows: int
    data_rows: int
    columns: tuple[ColumnInfo, ...] = field(default_factory=tuple)
    empty_columns: tuple[str, ...] = field(default_factory=tuple)
    artifacts: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_empty(self) -> bool:
        """True, если на листе нет ни одной строки данных."""
        return self.data_rows == 0


@dataclass(frozen=True)
class WorkbookInspection:
    """Результат проверки книги Excel целиком."""

    path: Path
    sheets: tuple[SheetInspection, ...] = field(default_factory=tuple)

    @property
    def empty_sheets(self) -> tuple[SheetInspection, ...]:
        return tuple(sheet for sheet in self.sheets if sheet.is_empty)

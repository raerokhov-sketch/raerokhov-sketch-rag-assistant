"""Чтение Excel-файлов базы знаний и инспекция структуры."""

from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .schemas import ColumnInfo, SheetInspection, WorkbookInspection

ID_LIKE_TITLES = ("id", "код")
PRICE_LIKE_TITLES = ("цена", "стоимость", "прайс")
NAME_LIKE_TITLES = ("наименование", "название", "услуга", "товар")
MAX_ARTIFACTS = 15
TRAILING_QUOTES = ("'", '"', "«", "»")


def clean_text(value: object) -> str:
    """Приводит значение ячейки к строке без лишних пробелов."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value).replace("\u00a0", " ").split())


def is_filled(value: object) -> bool:
    """True, если в ячейке есть содержательное значение."""
    return bool(clean_text(value))


def read_sheet_rows(sheet) -> list[list[object]]:
    """Читает все строки листа, сохраняя пустые ячейки как ``None``."""
    return [list(row) for row in sheet.iter_rows(values_only=True)]


def trim_empty_rows(rows: Sequence[Sequence[object]]) -> list[list[object]]:
    """Убирает пустые строки в конце листа."""
    trimmed = [list(row) for row in rows]
    while trimmed and not any(is_filled(cell) for cell in trimmed[-1]):
        trimmed.pop()
    return trimmed


def detect_header_row(
    rows: Sequence[Sequence[object]],
    expected_titles: Sequence[str] = (),
    max_scan: int = 5,
) -> int | None:
    """Ищет строку заголовка по ожидаемым названиям или по числу непустых ячеек."""
    if not rows:
        return None
    expected = {title.strip().lower() for title in expected_titles if title.strip()}
    best_index: int | None = None
    best_score = 0
    for index, row in enumerate(rows[:max_scan]):
        values = [clean_text(cell).lower() for cell in row]
        score = (
            len(expected.intersection(values))
            if expected
            else len([value for value in values if value])
        )
        if score > best_score:
            best_index, best_score = index, score
    if best_index is None:
        return None
    minimum = 1 if expected else 2
    return best_index if best_score >= minimum else None


def header_titles(row: Sequence[object], last_column: int) -> list[str]:
    """Возвращает названия колонок строки заголовка."""
    return [
        clean_text(row[index]) if index < len(row) else ""
        for index in range(last_column)
    ]


def last_filled_column(rows: Sequence[Sequence[object]]) -> int:
    """Возвращает индекс последней колонки, где есть хотя бы одно значение."""
    last = 0
    for row in rows:
        for index, cell in enumerate(row):
            if is_filled(cell):
                last = max(last, index + 1)
    return last


def _last_filled_column(rows: Sequence[Sequence[object]]) -> int:
    """Устаревшее внутреннее имя, сохранено для совместимости."""
    return last_filled_column(rows)


def _indexes_by_keyword(headers: Sequence[str], keywords: Sequence[str]) -> list[int]:
    return [
        index
        for index, title in enumerate(headers)
        if any(keyword in title.lower() for keyword in keywords)
    ]


def _unique_indexes(headers: Sequence[str], keywords: Sequence[str]) -> list[int]:
    """Индексы колонок с ключевыми словами, кроме служебных (location_id и т.п.)."""
    return [
        index
        for index in _indexes_by_keyword(headers, keywords)
        if "location" not in headers[index].lower()
        and "статус" not in headers[index].lower()
    ]



def _has_location_column(headers: Sequence[str]) -> bool:
    """True, если на листе есть колонка привязки к локации."""
    return any("location" in title.lower() for title in headers)


def _collect_artifacts(
    headers: Sequence[str],
    data_rows: Sequence[Sequence[object]],
    first_data_row: int,
) -> tuple[str, ...]:
    """Ищет типовые проблемы данных: кавычки, пробелы, дубли, текстовые цены."""
    artifacts: list[str] = []

    named_headers = [title for title in headers if title]
    duplicates = [
        title for title, count in Counter(named_headers).items() if count > 1
    ]
    if duplicates:
        artifacts.append(
            "Дубли названий колонок: " + ", ".join(f"«{name}»" for name in duplicates)
        )

    for index, title in enumerate(headers):
        letter = get_column_letter(index + 1)
        if title and title != title.strip():
            artifacts.append(f"Колонка {letter}: лишние пробелы в названии")
        if title and title.endswith(TRAILING_QUOTES):
            artifacts.append(
                f"Колонка {letter}: лишняя кавычка в названии «{title}»"
            )

    spaced = 0
    spaced_sample = ""
    trailing = 0
    trailing_samples: list[str] = []
    text_prices: list[str] = []
    for offset, row in enumerate(data_rows):
        row_number = first_data_row + offset
        for index, cell in enumerate(row):
            if isinstance(cell, str):
                if cell != cell.strip() and cell.strip():
                    spaced += 1
                    spaced_sample = spaced_sample or cell
                if cell.strip().endswith(TRAILING_QUOTES):
                    trailing += 1
                    value = clean_text(cell)
                    if value not in trailing_samples and len(trailing_samples) < 3:
                        trailing_samples.append(value)
        for index in _indexes_by_keyword(headers, PRICE_LIKE_TITLES):
            if index >= len(row):
                continue
            value = row[index]
            if isinstance(value, str) and is_filled(value):
                try:
                    float(value.replace(" ", "").replace(",", "."))
                except ValueError:
                    text_prices.append(
                        f"строка {row_number}, {get_column_letter(index + 1)}: "
                        f"«{clean_text(value)}»"
                    )

    if spaced:
        artifacts.append(
            f"Ячеек с лишними пробелами по краям: {spaced} "
            f"(например, «{clean_text(spaced_sample)}»)"
        )
    if trailing:
        samples = ", ".join(f"«{value}»" for value in trailing_samples)
        artifacts.append(
            f"Значений с лишней кавычкой на конце: {trailing} (например, {samples})"
        )
    if text_prices:
        artifacts.append(
            "Нечисловые цены: " + "; ".join(text_prices[:5])
        )

    for keyword in ID_LIKE_TITLES:
        for index in _unique_indexes(headers, (keyword,)):
            values = [
                clean_text(row[index])
                for row in data_rows
                if index < len(row) and is_filled(row[index])
            ]
            repeated = [
                value for value, count in Counter(values).items() if count > 1
            ]
            if repeated:
                artifacts.append(
                    f"Повторяющиеся значения в колонке «{headers[index]}»: "
                    + ", ".join(repeated[:5])
                )

    for keyword in NAME_LIKE_TITLES:
        for index in _unique_indexes(headers, (keyword,)):
            title = headers[index].lower()
            if "групп" in title or "категор" in title or "хештег" in title:
                continue
            if _has_location_column(headers):
                continue
            values = [
                clean_text(row[index])
                for row in data_rows
                if index < len(row) and is_filled(row[index])
            ]
            repeated = [
                value for value, count in Counter(values).items() if count > 1
            ]
            if repeated:
                artifacts.append(
                    f"Повторяющиеся названия в колонке «{headers[index]}»: "
                    + ", ".join(f"«{value}»" for value in repeated[:5])
                )

    return tuple(artifacts[:MAX_ARTIFACTS])


def inspect_sheet(sheet, index: int) -> SheetInspection:
    """Собирает сведения о структуре одного листа."""
    raw_rows = read_sheet_rows(sheet)
    rows = trim_empty_rows(raw_rows)
    non_empty_rows = sum(1 for row in raw_rows if any(is_filled(cell) for cell in row))
    header_index = detect_header_row(rows)
    hidden = getattr(sheet, "sheet_state", "visible") != "visible"

    last_column = _last_filled_column(rows)
    headers = (
        header_titles(rows[header_index], last_column)
        if header_index is not None
        else [""] * last_column
    )
    data_rows = rows[header_index + 1 :] if header_index is not None else []
    first_data_number = (header_index + 2) if header_index is not None else 1

    columns: list[ColumnInfo] = []
    empty_columns: list[str] = []
    for column_index in range(last_column):
        filled = sum(
            1
            for row in data_rows
            if column_index < len(row) and is_filled(row[column_index])
        )
        letter = get_column_letter(column_index + 1)
        title = headers[column_index]
        columns.append(ColumnInfo(letter=letter, title=title, filled=filled))
        if filled == 0 and data_rows:
            empty_columns.append(f"{letter} «{title}»" if title else letter)

    warnings: list[str] = []
    if header_index is None:
        warnings.append("Не найдена строка заголовка: первая строка почти пустая.")
    if not data_rows:
        warnings.append("Лист пустой: строк данных нет, индексировать нечего.")
    blank_titles = sum(1 for title in headers if not title)
    if blank_titles and data_rows:
        warnings.append(
            f"Колонок без названия: {blank_titles}. Проверьте, не нужны ли они."
        )
    duplicates = [
        title
        for title, count in Counter(title for title in headers if title).items()
        if count > 1
    ]
    if duplicates:
        warnings.append(
            "Дубли названий колонок: " + ", ".join(f"«{name}»" for name in duplicates)
        )
    blank_rows = sum(
        1 for row in data_rows if not any(is_filled(cell) for cell in row)
    )
    if blank_rows:
        warnings.append(f"Пустых строк внутри данных: {blank_rows}.")

    return SheetInspection(
        index=index,
        title=sheet.title,
        hidden=hidden,
        header_row=(header_index + 1) if header_index is not None else None,
        total_rows=len(raw_rows),
        non_empty_rows=non_empty_rows,
        data_rows=len(data_rows),
        columns=tuple(columns),
        empty_columns=tuple(empty_columns),
        artifacts=_collect_artifacts(headers, data_rows, first_data_number),
        warnings=tuple(warnings),
    )


def inspect_workbook(path: Path) -> WorkbookInspection:
    """Открывает книгу только для чтения и проверяет все листы, включая скрытые."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Файл Excel не найден: {path}")

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = tuple(
            inspect_sheet(sheet, index)
            for index, sheet in enumerate(workbook.worksheets)
        )
    finally:
        workbook.close()
    return WorkbookInspection(path=path, sheets=sheets)



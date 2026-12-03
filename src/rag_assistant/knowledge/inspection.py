"""Текстовый отчёт по структуре Excel-базы знаний."""

from collections.abc import Sequence

from .schemas import SheetInspection, WorkbookInspection

MAX_COLUMNS_INLINE = 40


def _format_columns(sheet: SheetInspection) -> str:
    titles = [
        f"{column.letter}:{column.title or '—'}" for column in sheet.columns
    ]
    if len(titles) > MAX_COLUMNS_INLINE:
        titles = titles[:MAX_COLUMNS_INLINE] + ["…"]
    return " | ".join(titles)


def format_sheet(sheet: SheetInspection) -> str:
    """Форматирует отчёт по одному листу."""
    state = "скрытый" if sheet.hidden else "видимый"
    header = (
        f"строка {sheet.header_row}" if sheet.header_row is not None else "не найдена"
    )
    lines = [
        f"[{sheet.index + 1}] «{sheet.title}» ({state})",
        f"    строк в файле: {sheet.total_rows}, непустых: {sheet.non_empty_rows}, "
        f"строк данных: {sheet.data_rows}, заголовок: {header}",
        f"    колонки ({len(sheet.columns)}): {_format_columns(sheet)}",
    ]
    if sheet.empty_columns:
        lines.append(
            f"    пустые колонки ({len(sheet.empty_columns)}): "
            + ", ".join(sheet.empty_columns)
        )
    if sheet.artifacts:
        lines.append("    возможные артефакты данных:")
        lines.extend(f"      - {artifact}" for artifact in sheet.artifacts)
    if sheet.warnings:
        lines.append("    предупреждения:")
        lines.extend(f"      ! {warning}" for warning in sheet.warnings)
    return "\n".join(lines)


def format_workbook_inspection(inspection: WorkbookInspection) -> str:
    """Форматирует отчёт по всей книге, включая список пустых листов."""
    lines = [
        "=" * 70,
        "Инспекция базы знаний",
        "=" * 70,
        f"Файл: {inspection.path}",
        f"Листов: {len(inspection.sheets)}",
        "",
        "Состав книги:",
    ]
    lines.extend(
        f"  {index + 1}. {sheet.title}"
        f"{' (скрытый)' if sheet.hidden else ''}"
        f"{' — ПУСТОЙ' if sheet.is_empty else ''}"
        for index, sheet in enumerate(inspection.sheets)
    )
    lines.append("")
    for sheet in inspection.sheets:
        lines.append(format_sheet(sheet))
        lines.append("")

    empty_titles = [sheet.title for sheet in inspection.empty_sheets]
    lines.append("=" * 70)
    if empty_titles:
        lines.append(
            "Предупреждение: пустые листы без данных — "
            + ", ".join(f"«{title}»" for title in empty_titles)
            + ". Они не индексируются, но могут быть заполнены позже."
        )
    else:
        lines.append("Пустых листов нет.")
    return "\n".join(lines)


def format_sheet_titles(sheets: Sequence[SheetInspection]) -> str:
    """Короткая строка со всеми названиями листов."""
    return " | ".join(sheet.title for sheet in sheets)

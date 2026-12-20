"""Импорт реестра публикаций и планов из Excel в локальный SQLite.

Google Sheets используется только как источник чтения: строки попадают
в локальную базу, обратной записи нет.
"""

from pathlib import Path

from openpyxl import load_workbook

from ..knowledge.excel_reader import (
    clean_text,
    detect_header_row,
    header_titles,
    last_filled_column,
    read_sheet_rows,
    trim_empty_rows,
)
from ..knowledge.sheet_specs import find_spec
from .registry import ContentRegistry, Publication


def read_sheet_records(path: Path, sheet_key: str) -> list[dict[str, str]]:
    """Читает строки описанного листа в виде словарей по заголовкам."""
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet in workbook.worksheets:
            spec = find_spec(sheet.title)
            if spec is None or spec.key != sheet_key:
                continue
            rows = trim_empty_rows(read_sheet_rows(sheet))
            if not rows:
                return []
            header_index = detect_header_row(
                rows, expected_titles=spec.required_columns
            )
            if header_index is None:
                return []
            headers = header_titles(rows[header_index], last_filled_column(rows))
            records: list[dict[str, str]] = []
            for row in rows[header_index + 1 :]:
                record = {
                    header: clean_text(row[index]) if index < len(row) else ""
                    for index, header in enumerate(headers)
                }
                if any(record.values()):
                    records.append(record)
            return records
        return []
    finally:
        workbook.close()


def import_publications(path: Path, registry: ContentRegistry) -> int:
    """Переносит публикации из листа 11 в локальный реестр."""
    imported = 0
    sheet_ids: set[str] = set()
    for index, row in enumerate(read_sheet_records(path, "publications"), start=2):
        publication_id = row.get("publication_id") or f"import-{index}"
        sheet_ids.add(publication_id)
        publication = Publication(
            post_id=publication_id,
            published_at=row.get("published_at") or row.get("date") or "",
            location_id=row.get("location_id", ""),
            platform=row.get("platform", ""),
            format=row.get("format", ""),
            topic=row.get("topic", ""),
            title=row.get("title", ""),
            cta=row.get("cta", ""),
            hashtags=row.get("hashtags", ""),
            status=row.get("status", "") or "Готов к проверке",
            source="sheet",
            post_format=row.get("post_format", "") or "post",
        )
        if registry.add_publication(publication):
            imported += 1
    registry.mark_imported(sheet_ids)
    return imported


def prune_publications(path: Path, registry: ContentRegistry) -> int:
    """Удаляет из локального реестра импортированные записи, исчезнувшие из листа."""
    ids = {
        str(record.get("publication_id", "")).strip()
        for record in read_sheet_records(path, "publications")
    }
    ids.discard("")
    return registry.delete_publications_not_in(ids)


def import_plans(path: Path, registry: ContentRegistry) -> int:
    """Переносит строки листа 12 в локальные контент-планы."""
    grouped: dict[tuple[str, str, str, str], list[tuple[int, str, str, str]]] = {}
    for index, row in enumerate(read_sheet_records(path, "plans"), start=1):
        plan_id = row.get("plan_id", "")
        if not plan_id:
            continue
        key = (
            plan_id,
            row.get("location_id", ""),
            row.get("period_start", ""),
            row.get("period_end", ""),
        )
        grouped.setdefault(key, []).append(
            (
                index,
                row.get("date", ""),
                row.get("format", ""),
                row.get("topic", ""),
            )
        )

    imported = 0
    for (plan_id, location_id, period_start, period_end), items in grouped.items():
        if registry.add_plan(
            plan_id, location_id, period_start, period_end, items
        ):
            imported += 1
    return imported

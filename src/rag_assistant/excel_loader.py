"""Преобразование Excel-файлов (.xlsx) в текстовые чанки.

Одна непустая строка листа превращается в один чанк. Эмбеддинги не создаются,
к API модуль не обращается.
"""

from pathlib import Path

import pandas as pd

SUPPORTED_EXCEL_SUFFIX = ".xlsx"


def _column_name(value: object, index: int) -> str:
    """Возвращает читаемое название колонки."""
    name = str(value or "").strip()
    if not name or name.lower().startswith("unnamed"):
        return f"Колонка {index}"
    return name


def excel_to_chunks(path: Path) -> list[str]:
    """Читает все листы .xlsx и возвращает по чанку на каждую непустую строку.

    В начало чанка добавляется «Лист: <название>», каждая заполненная ячейка
    форматируется как «Название колонки: значение». Полностью пустые строки
    пропускаются.
    """
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Файл Excel не найден: {path}")

    sheets = pd.read_excel(
        path,
        sheet_name=None,
        dtype=str,
        keep_default_na=False,
        engine="openpyxl",
    )

    chunks: list[str] = []
    for sheet_name, frame in sheets.items():
        if frame is None or frame.empty:
            continue
        headers = [
            _column_name(column, index)
            for index, column in enumerate(frame.columns, start=1)
        ]
        frame = frame.fillna("")
        for row in frame.itertuples(index=False, name=None):
            lines: list[str] = []
            for header, value in zip(headers, row):
                text = "" if value is None else str(value).strip()
                if text:
                    lines.append(f"{header}: {text}")
            if not lines:
                continue
            chunks.append(f"Лист: {sheet_name}\n" + "\n".join(lines))
    return chunks

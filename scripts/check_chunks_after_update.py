"""Проверка содержимого чанков после обновления Excel.

Запуск:
    python scripts/check_chunks_after_update.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CHUNKS_FILE = PROJECT_ROOT / "storage" / "chunking_out.txt"
XLSX = PROJECT_ROOT / "data" / "raw" / "google" / "03_База_знаний.xlsx"

REQUIRED = (
    "Наживки для рыбалки",
    "Опарыш белый",
    "Опарыш красный",
    "Червь",
    "Дендробена",
    "Акция в Лукьяново",
    "ZH_L",
)


def parse_chunks(text: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    source = ""
    buffer: list[str] = []
    collecting = False
    for line in text.splitlines():
        header = re.match(r"=== Документ: (.+?) ===", line)
        if header:
            source = header.group(1)
            continue
        if line.startswith("--- Чанк "):
            if buffer:
                entries.append((source, "\n".join(buffer).strip()))
            buffer = []
            collecting = True
            continue
        if collecting:
            buffer.append(line)
    if buffer:
        entries.append((source, "\n".join(buffer).strip()))
    return entries


def main() -> None:
    if not CHUNKS_FILE.is_file():
        raise SystemExit("Сначала выполните python -m rag_assistant chunking")

    chunks = [chunk for chunk in parse_chunks(CHUNKS_FILE.read_text(encoding="utf-8"))]
    texts = [text for _source, text in chunks if text]
    lines: list[str] = [f"Чанков всего: {len(texts)}"]

    lines.append("\nНаличие значений в чанках:")
    for value in REQUIRED:
        count = sum(1 for text in texts if value.lower() in text.lower())
        lines.append(f"  {value}: {'НАЙДЕНО' if count else 'НЕ НАЙДЕНО'} ({count})")

    files = sorted({source for source, text in chunks if text})
    lines.append("\nФайлы: " + ", ".join(files))

    sheets = sorted(
        {
            match.group(1)
            for text in texts
            for match in [re.match(r"Лист: (.+)", text)]
            if match
        }
    )
    lines.append("Листы: " + ", ".join(sheets))

    columns_by_sheet: dict[str, list[str]] = {}
    for text in texts:
        match = re.match(r"Лист: (.+)\n(.+)", text, re.DOTALL)
        if not match:
            continue
        sheet = match.group(1).strip()
        for line in text.splitlines()[1:]:
            if ": " in line:
                column = line.split(": ", 1)[0]
                values = columns_by_sheet.setdefault(sheet, [])
                if column not in values:
                    values.append(column)
    for sheet in ("10_Товары Жидкого Хлеба", "07_Акции и новости"):
        if sheet in columns_by_sheet:
            lines.append(f"Колонки «{sheet}»: " + ", ".join(columns_by_sheet[sheet]))

    bait = next(
        (text for text in texts if "Опарыш белый" in text), None
    )
    lines.append("\n" + "=" * 60)
    lines.append("Чанк наживки:")
    lines.append("=" * 60)
    lines.append(bait or "Чанк с «Опарыш белый» не найден.")

    promo = next(
        (
            text
            for text in texts
            if "Акция в Лукьяново" in text
            or ("ZH_L" in text and "акци" in text.lower() and "07_Акции" in text)
        ),
        None,
    )
    lines.append("\n" + "=" * 60)
    lines.append("Чанк акции ZH_L:")
    lines.append("=" * 60)
    lines.append(promo or "Чанк с акцией ZH_L не найден.")

    report = "\n".join(lines)
    print(report)
    (PROJECT_ROOT / "storage" / "chunks_after_update.txt").write_text(
        report, encoding="utf-8"
    )

    if XLSX.is_file():
        sheets_data = pd.read_excel(
            XLSX,
            sheet_name=None,
            dtype=str,
            keep_default_na=False,
            engine="openpyxl",
        )
        header_lines = ["\nЗаголовки в Excel:"]
        for name, frame in sheets_data.items():
            header_lines.append(f"  {name}: " + " | ".join(map(str, frame.columns)))
        header_report = "\n".join(header_lines)
        print(header_report)
        with (PROJECT_ROOT / "storage" / "chunks_after_update.txt").open(
            "a", encoding="utf-8"
        ) as stream:
            stream.write("\n" + header_report)


if __name__ == "__main__":
    sys.exit(main())

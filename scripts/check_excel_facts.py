"""Проверка наличия фактов в Excel-базе знаний.

Запуск: python scripts/check_excel_facts.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
XLSX = PROJECT_ROOT / "data" / "raw" / "google" / "03_База_знаний.xlsx"


def main() -> None:
    sheets = pd.read_excel(
        XLSX,
        sheet_name=None,
        dtype=str,
        keep_default_na=False,
        engine="openpyxl",
    )
    lines: list[str] = []
    lines.append("Листы: " + ", ".join(f"{name} ({len(df)})" for name, df in sheets.items()))

    products = sheets["10_Товары Жидкого Хлеба"]
    fishing = products[
        products["Направление ТГ"].str.lower().str.contains("рыбалк")
    ]
    lines.append("\nРыбалка:")
    for _, row in fishing.iterrows():
        lines.append(
            f"  {row['Наименование']} | {row['Розничная цена']} | "
            f"{row['Ед. измерения']}"
        )

    crabs = products[products["Направление ТГ"].str.lower().str.contains("раки")]
    lines.append("\nРаки:")
    for _, row in crabs.iterrows():
        lines.append(
            f"  {row['Наименование']} | {row['Розничная цена']} | "
            f"{row['Ед. измерения']}"
        )

    profile = sheets["01_Профиль бизнеса"]
    lines.append("\nПрофили (адрес, часы, запись):")
    for _, row in profile.iterrows():
        lines.append(
            f"  {row['location_id']}: {row['Адрес']} | {row['Часы']} | "
            f"{row['Telegram']} | {row['Онлайн-запись']}"
        )

    promo = sheets["07_Акции и новости"]
    lines.append("\nАкции:")
    for _, row in promo.iterrows():
        lines.append(
            f"  {row['location_id']}: {row['Название']} | {row['Статус']}"
        )

    report = "\n".join(lines)
    print(report)
    (PROJECT_ROOT / "storage" / "excel_facts.txt").write_text(
        report, encoding="utf-8"
    )


if __name__ == "__main__":
    sys.exit(main())

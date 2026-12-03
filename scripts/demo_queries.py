"""Демонстрационный прогон контент-ассистента по реальной базе знаний.

Запуск из корня проекта:
    python scripts/demo_queries.py
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from rag_assistant.content.assistant import ContentAssistant  # noqa: E402
from rag_assistant.knowledge.locations import (  # noqa: E402
    LOCATION_TK,
    LOCATION_ZH_L,
)

SALON_REQUESTS = (
    ("quick", "Сделай предложения про уход за волосами зимой"),
    ("quick", "Сегодня и завтра надо увеличить количество окрашиваний, дай предложения"),
    ("post", "Маникюр: ровное покрытие и ухоженные руки. Стоимость 1900 ₽."),
)

SHOP_REQUESTS = (
    ("quick", "Нужны идеи про снеки и лимонады к выходным"),
    ("quick", "На завтра нужны посты по креветкам"),
    ("plan", ""),
)


def _trim(text: str, limit: int = 1600) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + "\n…"


def _render(assistant: ContentAssistant, location: str, kind: str, request: str) -> str:
    if kind == "quick":
        reply = assistant.quick(location, request)
    elif kind == "post":
        reply = assistant.post(location, request, "фото работы мастера")
    else:
        reply = assistant.plan(location, date.today(), 7)
    header = "-" * 70
    return "\n".join(
        [
            header,
            f"Локация: {location} | режим: {kind} | запрос: {request or 'план на неделю'}",
            header,
            _trim(reply.render()),
            "",
        ]
    )


def main() -> None:
    assistant = ContentAssistant()
    blocks = ["=" * 70, "САЛОН КРАСОТЫ «ТОЧКА КРАСОТЫ»", "=" * 70]
    for kind, request in SALON_REQUESTS:
        blocks.append(_render(assistant, LOCATION_TK, kind, request))
    blocks.extend(["=" * 70, "МАГАЗИН «ЖИДКИЙ ХЛЕБ» — ЛУКЬЯНОВО", "=" * 70])
    for kind, request in SHOP_REQUESTS:
        blocks.append(_render(assistant, LOCATION_ZH_L, kind, request))

    report = "\n".join(blocks)
    print(report)
    output_path = PROJECT_ROOT / "storage" / "demo_output.txt"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report, encoding="utf-8")
    print(f"\nОтчёт сохранён: {output_path}")


if __name__ == "__main__":
    main()

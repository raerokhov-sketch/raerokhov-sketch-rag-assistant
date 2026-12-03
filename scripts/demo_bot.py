"""Прогон диалога с Telegram-ботом без отправки в Telegram.

Запуск:
    python scripts/demo_bot.py
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from rag_assistant.bot.handlers import TelegramBot  # noqa: E402

CHAT_ID = 1
USER_ID = 1


def message(text: str) -> dict:
    return {
        "update_id": 1,
        "message": {"chat": {"id": CHAT_ID}, "from": {"id": USER_ID}, "text": text},
    }


def callback(data: str) -> dict:
    return {
        "update_id": 2,
        "callback_query": {
            "id": "cb",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        },
    }


def main() -> None:
    bot = TelegramBot()
    blocks: list[str] = []

    steps = [
        ("Пользователь: /start", message("/start")),
        ("Пользователь: кнопка «Быстрый запрос»", callback("mode:quick")),
        ("Пользователь: кнопка «Точка Красоты»", callback("loc:TK")),
        (
            "Пользователь: Нужны идеи про уход за волосами зимой",
            message("Нужны идеи про уход за волосами зимой"),
        ),
    ]

    for title, update in steps:
        blocks.append(f"\n>>> {title}")
        for outgoing in bot.handle(update):
            blocks.append("-" * 60)
            blocks.append(outgoing.text[:3000])

    report = "\n".join(blocks)
    print(report)
    output = PROJECT_ROOT / "storage" / "demo_bot.txt"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report, encoding="utf-8")
    print(f"\nОтчёт сохранён: {output}")


if __name__ == "__main__":
    main()

"""Консольный интерфейс контент-ассистента."""

from datetime import date

from ..knowledge.locations import (
    LOCATION_TK,
    LOCATION_ZH_L,
    LOCATION_ZH_S,
)
from .assistant import ContentAssistant, Reply

LOCATION_CHOICES = {
    "1": LOCATION_TK,
    "2": LOCATION_ZH_L,
    "3": LOCATION_ZH_S,
}
PERIOD_CHOICES = {
    "1": 7,
    "2": 14,
    "3": 30,
}
END_OF_INPUT = "."

HELP = (
    "Режимы: 1 — контент-план, 2 — идеи по плану, 3 — быстрый запрос, "
    "4 — черновик поста, 5 — проверка текста, 6 — готовый пост, 0 — выход."
)


def ask_location(input_fn=input, output=print) -> str | None:
    output("Локация: 1. Точка Красоты  2. Жидкий хлеб — Лукьяново  3. Жидкий хлеб — Скрипово")
    choice = input_fn("Выберите локацию: ").strip()
    return LOCATION_CHOICES.get(choice)


def ask_period(input_fn=input, output=print) -> int:
    output("Период: 1. неделя  2. две недели  3. месяц (30 дней)")
    choice = input_fn("Выберите период: ").strip()
    return PERIOD_CHOICES.get(choice, 7)


def read_multiline(input_fn=input, output=print) -> str:
    output(f"Введите текст. Пустая строка или «{END_OF_INPUT}» завершает ввод.")
    lines: list[str] = []
    while True:
        line = input_fn("")
        if line.strip() in {"", END_OF_INPUT}:
            break
        lines.append(line)
    return "\n".join(lines).strip()


def _print_reply(reply: Reply, output=print) -> None:
    output("")
    output(reply.render())
    output("")


def run_chat(
    assistant: ContentAssistant | None = None,
    input_fn=input,
    output=print,
) -> None:
    """Запускает консольный диалог со всеми шестью режимами."""
    assistant = assistant or ContentAssistant()
    output("Контент-ассистент (MVP). Публикации не выполняются.")
    output(HELP)

    while True:
        mode = input_fn("\nРежим: ").strip()
        if mode in {"0", "exit", "quit", "выход"}:
            output("Завершено.")
            return
        if mode == "help":
            output(HELP)
            continue

        location_id = ask_location(input_fn, output)
        if location_id is None:
            output("Неизвестная локация.")
            continue

        try:
            if mode == "1":
                days = ask_period(input_fn, output)
                reply = assistant.plan(location_id, date.today(), days)
                _print_reply(reply, output)
            elif mode == "2":
                output("Вставьте готовый план или оставьте пустым.")
                plan_text = read_multiline(input_fn, output)
                goal = input_fn("Бизнес-задача (можно пропустить): ").strip()
                reply = assistant.ideas(location_id, plan_text or None, goal or None)
                _print_reply(reply, output)
            elif mode == "3":
                request = input_fn("Запрос: ").strip()
                reply = assistant.quick(location_id, request)
                _print_reply(reply, output)
            elif mode == "4":
                idea = input_fn("Идея поста: ").strip()
                count_raw = input_fn("Сколько вариантов (3–5): ").strip()
                count = int(count_raw) if count_raw.isdigit() else 3
                reply = assistant.draft(location_id, idea, count)
                _print_reply(reply, output)
            elif mode == "5":
                text = read_multiline(input_fn, output)
                reply = assistant.check(location_id, text)
                _print_reply(reply, output)
            elif mode == "6":
                output("Вставьте основу поста.")
                text = read_multiline(input_fn, output)
                visual = input_fn("Визуал (материалы/медиабанк/описание): ").strip()
                reply = assistant.post(location_id, text, visual)
                _print_reply(reply, output)
            else:
                output("Неизвестный режим.")
        except ValueError as exc:
            output(f"Ошибка ввода: {exc}")
        except Exception as exc:  # сеть, модель, база
            output(f"Не удалось получить ответ: {exc}")

"""Клавиатуры Telegram-бота: режимы, локации, периоды."""

from .client import TelegramClient  # noqa: F401  (единая точка импорта для бота)


def _keyboard(rows: list[list[tuple[str, str]]]) -> dict:
    return {
        "inline_keyboard": [
            [{"text": label, "callback_data": data} for label, data in row]
            for row in rows
        ]
    }


def main_menu() -> dict:
    """Меню из шести режимов."""
    return _keyboard(
        [
            [("📅 Контент-план", "mode:plan"), ("💡 Идеи", "mode:ideas")],
            [("⚡ Быстрый запрос", "mode:quick"), ("✍️ Черновик", "mode:draft")],
            [("🔍 Проверка текста", "mode:check"), ("🧩 Готовый пост", "mode:post")],
        ]
    )


def locations_menu() -> dict:
    return _keyboard(
        [
            [("💅 Точка Красоты", "loc:TK")],
            [("🍺 Жидкий хлеб — Лукьяново", "loc:ZH_L")],
            [("🍺 Жидкий хлеб — Скрипово", "loc:ZH_S")],
            [("⬅️ Назад", "menu")],
        ]
    )


def periods_menu() -> dict:
    return _keyboard(
        [
            [("День", "period:1"), ("Неделя", "period:7")],
            [("Две недели", "period:14"), ("Месяц", "period:30")],
            [("⬅️ Назад", "menu")],
        ]
    )


def after_reply_menu() -> dict:
    return _keyboard([[("⬅️ В меню", "menu")]])


def no_plan_menu() -> dict:
    """Подсказка, когда для локации нет сохранённого плана."""
    return _keyboard(
        [
            [("⚡ Быстрый запрос", "mode:quick")],
            [("📅 Контент-план", "mode:plan")],
            [("⬅️ В меню", "menu")],
        ]
    )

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


def plan_actions() -> dict:
    """Подтверждение сохранения контент-плана."""
    return _keyboard(
        [
            [("✅ Сохранить план", "plan:save")],
            [("🔄 Перегенерировать план", "plan:regen")],
            [("❌ Отмена", "plan:cancel")],
        ]
    )


def plan_conflict_actions() -> dict:
    """Выбор при конфликте дат в листе 12."""
    return _keyboard(
        [
            [("♻️ Заменить конфликтные даты", "plan:conflict_replace")],
            [("⏭ Пропустить конфликтные даты", "plan:conflict_skip")],
            [("❌ Отменить сохранение", "plan:conflict_cancel")],
        ]
    )


def plan_choices(rows: list[dict]) -> dict:
    """Кнопки draft-строк листа 12 для генерации поста."""
    buttons = [
        [
            (
                f"{row.get('date', '')} · {row.get('format', '')} · "
                f"{row.get('topic', '')}"[:60],
                f"gp:{row.get('plan_id', '')}",
            )
        ]
        for row in rows
        if row.get("plan_id")
    ]
    buttons.append([("⬅️ В меню", "menu")])
    return _keyboard(buttons)


def plan_retry_actions() -> dict:
    """Кнопки при заблокированном/несохранённом плане."""
    return _keyboard(
        [
            [("✏️ Исправить", "plan:edit")],
            [("🔄 Перегенерировать план", "plan:regen")],
            [("❌ Отмена", "plan:cancel")],
        ]
    )


def post_actions(*, allow_approve: bool = True) -> dict:
    """Кнопки после показа черновика поста."""
    buttons: list[list[tuple[str, str]]] = []
    if allow_approve:
        buttons.append([("✅ Утвердить", "post:approve")])
    buttons.append([("🔄 Перегенерировать", "post:regen")])
    buttons.append([("❌ Отмена", "post:cancel")])
    return _keyboard(buttons)


def no_plan_menu() -> dict:
    """Подсказка, когда для локации нет сохранённого плана."""
    return _keyboard(
        [
            [("⚡ Быстрый запрос", "mode:quick")],
            [("📅 Контент-план", "mode:plan")],
            [("⬅️ В меню", "menu")],
        ]
    )

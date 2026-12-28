"""Клавиатуры Telegram-бота: режимы, локации, периоды."""

from ..knowledge.locations import location_label, selectable_locations
from .actions import (
    POST_FORMAT_BUTTONS,
    VISUAL_CHANGE_BUTTON,
    VISUAL_CHOICE_BUTTONS,
    VISUAL_DRAFT_BUTTONS,
    VISUAL_KEEP_BUTTON,
    VISUAL_RESTART_BUTTON,
)
from .client import TelegramClient  # noqa: F401  (единая точка импорта для бота)

LOCATION_EMOJI = {
    "TK": "💅",
    "TK_BB": "💅",
    "TK_BL": "💅",
    "ZH_L": "🍺",
    "ZH_S": "🍺",
}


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
    """Кнопки выбора локации: оба салона и два магазина."""
    rows = [
        [
            (
                f"{LOCATION_EMOJI.get(location_id, '📍')} "
                f"{location_label(location_id)}",
                f"loc:{location_id}",
            )
        ]
        for location_id in selectable_locations()
    ]
    rows.append([("⬅️ Назад", "menu")])
    return _keyboard(rows)


def salon_locations_menu(location_ids: tuple[str, ...] | list[str] = ()) -> dict:
    """Один вопрос с кнопками выбора точек бренда (без магазинов)."""
    codes = tuple(location_ids) or tuple(
        code for code in selectable_locations() if code.startswith("TK")
    )
    rows = [
        [
            (
                f"{LOCATION_EMOJI.get(location_id, '📍')} "
                f"{location_label(location_id)}",
                f"loc:{location_id}",
            )
        ]
        for location_id in codes
    ]
    rows.append([("⬅️ Назад", "menu")])
    return _keyboard(rows)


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


def post_actions(*, allow_approve: bool = True, post_format: str | None = None) -> dict:
    """Кнопки после показа черновика поста.

    Строка «Формат: Пост | Сторис | Пост и сторис» меняет формат черновика
    (callback ``fmt:post``/``fmt:story``/``fmt:both``) без перегенерации.
    """
    buttons: list[list[tuple[str, str]]] = []
    if allow_approve:
        buttons.append([("✅ Утвердить", "post:approve")])
    buttons.append([("🔄 Перегенерировать", "post:regen")])
    buttons.append(list(POST_FORMAT_BUTTONS))
    buttons.append([("❌ Отмена", "post:cancel")])
    return _keyboard(buttons)


def clarification_actions(matches: list[str] | tuple[str, ...] = ()) -> dict:
    """Кнопки под сообщением уточнения: найденные позиции и отмена."""
    buttons: list[list[tuple[str, str]]] = []
    for index, match in enumerate(matches):
        label = str(match or "").strip()
        if not label:
            continue
        buttons.append([(f"Использовать: {label}", f"clar:use:{index}")])
    buttons.append([("Отмена", "clar:cancel")])
    return _keyboard(buttons)


def visual_choice(*, fallback: bool = False) -> dict:
    """Ответ на обязательный вопрос о визуале (кнопки из реестра actions.py).

    ``fallback=True`` добавляет «Карточку без фото» — вариант доступен всегда
    для «Свободных окошек», в том числе когда генерация картинок недоступна.
    """
    from .actions import VISUAL_FALLBACK_BUTTONS

    buttons = [[item] for item in VISUAL_CHOICE_BUTTONS]
    if fallback:
        buttons.append([VISUAL_FALLBACK_BUTTONS[0]])
    return _keyboard(buttons)


def visual_actions(*, has_image: bool = False, allow_style: bool = False) -> dict:
    """Кнопки генерации картинки: только по согласию пользователя.

    ``allow_style`` добавляет «Стиль» — свободное пожелание по оформлению
    карточки «Свободные окошки» (запуск 12В).
    """
    from .actions import VISUAL_STYLE_BUTTON

    buttons: list[list[tuple[str, str]]] = [[VISUAL_DRAFT_BUTTONS[0]]]
    if has_image:
        buttons.append([VISUAL_DRAFT_BUTTONS[1]])
        if allow_style:
            buttons.append([VISUAL_STYLE_BUTTON])
    buttons.append([VISUAL_RESTART_BUTTON])
    return _keyboard(buttons)


def visual_fallback() -> dict:
    """Три понятных варианта, когда генерация картинок недоступна."""
    from .actions import VISUAL_FALLBACK_BUTTONS

    return _keyboard([[item] for item in VISUAL_FALLBACK_BUTTONS])


def visual_restart() -> dict:
    """Кнопка возврата при истёкшей сессии визуала."""
    return _keyboard([[VISUAL_RESTART_BUTTON], [("⬅️ В меню", "menu")]])


def visual_confirm_change() -> dict:
    """Вопрос «Визуал уже выбран. Изменить?»: кнопки «Изменить» и «Оставить»."""
    return _keyboard([[VISUAL_CHANGE_BUTTON], [VISUAL_KEEP_BUTTON]])


def stale_slots_actions() -> dict:
    """Устаревший файл расписания: пост только по явному подтверждению владельца."""
    return _keyboard(
        [
            [("✅ Сформировать по устаревшим данным", "slots:stale")],
            [("⬅️ В меню", "menu")],
        ]
    )


def approved_post_actions() -> dict:
    """Действия, когда дата поста уже утверждена (пункт 17)."""
    return _keyboard(
        [
            [("📅 Другая дата", "post:other_date")],
            [("🖼 Визуал к утверждённому посту", "post:approved_visual")],
            [("🆕 Новый пост на эту дату", "post:new_date")],
            [("⬅️ В меню", "menu")],
        ]
    )


def second_post_actions() -> dict:
    """Подтверждение второго поста на утверждённую дату (пункт 24)."""
    return _keyboard(
        [
            [("✅ Да, второй пост", "post:second_yes")],
            [("❌ Отмена", "post:second_cancel")],
        ]
    )


def no_plan_menu() -> dict:
    """Подсказка, когда для локации нет сохранённого плана."""
    return _keyboard(
        [
            [("⚡ Быстрый запрос", "mode:quick")],
            [("📅 Контент-план", "mode:plan")],
            [("⬅️ В меню", "menu")],
        ]
    )


def approved_publication_actions(*, allow_publish: bool = True) -> dict:
    """Кнопки после утверждения поста: «Опубликовать» (предпросмотр канала)."""
    rows: list[list[tuple[str, str]]] = []
    if allow_publish:
        rows.append([("📤 Опубликовать", "pub:preview")])
    rows.append([("⬅️ В меню", "menu")])
    return _keyboard(rows)


def publish_confirm_actions() -> dict:
    """Подтверждение публикации в канал: только после «Опубликовать сейчас»."""
    return _keyboard(
        [
            [("✅ Опубликовать сейчас", "pub:send")],
            [("❌ Отмена", "pub:cancel")],
        ]
    )


def publish_retry_actions() -> dict:
    """Кнопки после частичной публикации: досылка только недостающего."""
    return _keyboard(
        [
            [("🔁 Допубликовать", "pub:send")],
            [("⬅️ В меню", "menu")],
        ]
    )

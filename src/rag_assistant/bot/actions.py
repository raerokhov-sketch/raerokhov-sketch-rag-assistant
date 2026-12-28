"""Единый реестр callback-действий визуала.

Все данные кнопок и их действия описаны здесь, а клавиатуры и обработчики
`handlers.py` используют только этот реестр — префиксы не могут разойтись.
"""

from __future__ import annotations

VISUAL_CHOICE_BUTTONS: tuple[tuple[str, str], ...] = (
    ("📎 Предоставлю материалы", "visual:own"),
    ("🗂 Выбрать из медиабанка", "visual:bank"),
    ("🎨 Подготовить визуал самому", "visual:brief"),
    # Явный вариант «сгенерировать картинку» уже на вопросе о макетах (пункт 33).
    ("🖼 Сгенерировать картинку", "visual:generate"),
)
VISUAL_DRAFT_BUTTONS: tuple[tuple[str, str], ...] = (
    ("🖼 Сгенерировать картинку", "visual:generate"),
    ("🔁 Другая картинка", "visual:another"),
)
# Пожелание по стилю карточки свободным запросом (запуск 12В): кнопка есть
# только у карточки «Свободные окошки».
VISUAL_STYLE_BUTTON: tuple[str, str] = ("🎨 Стиль", "visual:style")
VISUAL_RESTART_BUTTON: tuple[str, str] = ("🔄 Начать заново", "visual:restart")
VISUAL_CHANGE_BUTTON: tuple[str, str] = ("Изменить", "visual:change")
VISUAL_KEEP_BUTTON: tuple[str, str] = ("Оставить", "visual:keep")
# Генерация картинки недоступна (402, сеть, таймаут): три понятных варианта.
VISUAL_FALLBACK_BUTTONS: tuple[tuple[str, str], ...] = (
    ("🖼 Карточка без фото", "visual:plain"),
    ("🗂 Из медиабанка", "visual:bank_only"),
    ("🚫 Без картинки", "visual:none"),
)

# Строка формата на карточке готового черновика (пункт 6.1).
POST_FORMAT_BUTTONS: tuple[tuple[str, str], ...] = (
    ("Пост", "fmt:post"),
    ("Сторис", "fmt:story"),
    ("Пост и сторис", "fmt:both"),
)
POST_FORMAT_ACTIONS = {
    "fmt:post": "post",
    "fmt:story": "story",
    "fmt:both": "both",
}
POST_FORMAT_CALLBACK_DATA = frozenset(POST_FORMAT_ACTIONS)


def post_format_action(data: str) -> str | None:
    """Формат по callback_data кнопки fmt:… или None."""
    return POST_FORMAT_ACTIONS.get(str(data or ""))

VISUAL_CHOICE_ACTIONS = {
    "visual:own": "own",
    "visual:bank": "bank",
    "visual:brief": "brief",
}
VISUAL_DRAFT_ACTIONS = {
    "visual:generate": "generate",
    "visual:another": "another",
}
VISUAL_FALLBACK_ACTIONS = {
    "visual:plain": "plain",
    "visual:bank_only": "bank_only",
    "visual:none": "none",
}
VISUAL_RESTART_ACTION = "restart"
VISUAL_CHANGE_ACTION = "change"
VISUAL_KEEP_ACTION = "keep"
VISUAL_STYLE_ACTION = "style"
VISUAL_ACTIONS = {
    **VISUAL_CHOICE_ACTIONS,
    **VISUAL_DRAFT_ACTIONS,
    **VISUAL_FALLBACK_ACTIONS,
    VISUAL_RESTART_BUTTON[1]: VISUAL_RESTART_ACTION,
    VISUAL_CHANGE_BUTTON[1]: VISUAL_CHANGE_ACTION,
    VISUAL_KEEP_BUTTON[1]: VISUAL_KEEP_ACTION,
    VISUAL_STYLE_BUTTON[1]: VISUAL_STYLE_ACTION,
}
VISUAL_CALLBACK_DATA = frozenset(VISUAL_ACTIONS)

VISUAL_OWN_TEXT_MARKERS = (
    "предостав",
    "свои материал",
    "пришлю",
    "пришлём",
    "пришлем",
    "мои материал",
    "мои фото",
    "материалы есть",
)
VISUAL_BANK_TEXT_MARKERS = (
    "медиабанк",
    "из банка",
    "выберем из",
    "выбрать из",
    "шаблон",
)
VISUAL_BRIEF_TEXT_MARKERS = (
    "самостоятельн",
    "подготовить визуал",
    "самому",
    "бриф",
)
VISUAL_GENERATE_TEXT_MARKERS = (
    "сгенерируй",
    "сгенерировать",
    "сгенерируйте",
    "генерируй",
    "сделай картинку",
    "generate",
)
VISUAL_ANOTHER_TEXT_MARKERS = (
    "другую картинку",
    "другая картинка",
    "другой вариант",
    "another",
)


# Просьба подготовить визуал к уже готовому черновику:
# «сделай/подготовь/сформируй визуал/картинку к этому посту».
VISUAL_REQUEST_OBJECT_MARKERS = (
    "визуал",
    "картинк",
    "изображени",
    "креатив",
    "фото",
    "фотк",
    "макет",
    "баннер",
)
VISUAL_REQUEST_VERB_MARKERS = (
    "сделай",
    "сделать",
    "сделаем",
    "создай",
    "создать",
    "создайте",
    "нарисуй",
    "нарисовать",
    "подготовь",
    "подготовить",
    "подготовим",
    "сформируй",
    "сформировать",
    "сформируем",
    "сгенерируй",
    "сгенерировать",
    "нужно",
    "надо",
    "добавь",
    "добавить",
    "прикрепи",
    "прикрепить",
    "хочу",
)


def visual_action(data: str) -> str | None:
    """Действие по callback_data или ``None``, если это не кнопка визуала."""
    return VISUAL_ACTIONS.get(str(data or ""))


def is_visual_callback(data: str) -> bool:
    return str(data or "") in VISUAL_CALLBACK_DATA


def parse_visual_answer(text: str) -> str | None:
    """Текстовый ответ на вопрос о визуале: own/bank/brief/generate/another."""
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized:
        return None
    if any(marker in normalized for marker in VISUAL_OWN_TEXT_MARKERS):
        return "own"
    if any(marker in normalized for marker in VISUAL_BANK_TEXT_MARKERS):
        return "bank"
    if any(marker in normalized for marker in VISUAL_BRIEF_TEXT_MARKERS):
        return "brief"
    if any(marker in normalized for marker in VISUAL_ANOTHER_TEXT_MARKERS):
        return "another"
    if any(marker in normalized for marker in VISUAL_GENERATE_TEXT_MARKERS):
        return "generate"
    return None


def is_visual_request(text: str) -> bool:
    """True для фразы «сделай/подготовь/сформируй визуал/картинку к посту»."""
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized:
        return False
    has_object = any(
        marker in normalized for marker in VISUAL_REQUEST_OBJECT_MARKERS
    )
    has_verb = any(marker in normalized for marker in VISUAL_REQUEST_VERB_MARKERS)
    return has_object and has_verb


def looks_like_visual_answer(text: str) -> bool:
    """Строгие маркеры ответа на визуал при уже неактивном состоянии."""
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized:
        return False
    strict = (
        "медиабанк",
        "предоставлю материалы",
        "пришлю материалы",
        "подготовить визуал",
        "сгенерируй картинку",
        "другую картинку",
    )
    return any(marker in normalized for marker in strict)

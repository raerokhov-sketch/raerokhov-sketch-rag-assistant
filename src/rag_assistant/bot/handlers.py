"""Логика Telegram-бота: режимы, вызов ассистента, ответы.

Бот не публикует контент, не пишет в Google Sheets и не генерирует изображения.
"""

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import inspect
import json
import logging
import re
import time

logger = logging.getLogger(__name__)

from ..knowledge.locations import (
    FREE_SLOTS_LOCATIONS,
    LOCATION_NAMES,
    LOCATION_TK,
    LOCATION_TK_BB,
    brand_locations,
    brand_needs_branch,
    canonical_location_id,
    place_mentions,
    same_location,
)
from .. import schedule as schedule_data
from ..config import (
    IMAGE_MODEL,
    PROJECT_TIMEZONE,
    SLOTS_AI_MAX_RETRIES,
    SLOTS_AI_ON_UNVERIFIED,
    SLOTS_BG_MAX_RETRIES,
    SLOTS_BG_TEXT_CHECK,
    SLOTS_CARD_MODE,
)
from ..content.assistant import GENERIC_CONTENT_WORDS
from ..content.facts import assess_request_coverage, collect_facts
from ..content.drafts import (
    POST_DRAFTS_DIR,
    POST_SOURCE_MODE_IDEA,
    POST_SOURCE_MODE_PLAN,
    POST_STATUS_APPROVED,
    load_post_draft,
    save_post_draft,
)
from ..content.free_slots import (
    OccupancyReportError,
    build_free_slots_draft,
    build_free_slots_plan_row,
    load_schedule_for_day,
    select_free_windows,
)
from ..content.free_slots_schedule import (
    CLOSING_HOURS_WARNING,
    build_schedule_slots_draft,
    build_schedule_slots_plan_row,
    build_schedule_slots_story,
    closing_minutes,
    collect_schedule_slots,
    date_sections,
    has_display_windows,
    slots_sections,
    start_times_answer,
)
from ..content import yclients_slots as yclients_slots_data
from ..content.yclients_slots import (
    admin_source_line,
    resolve_slots,
    resolve_slots_days,
)
from ..content.media_bank import (
    MEDIA_CACHE_DIR,
    MediaResolution,
    MediaResolver,
    load_media_index,
)
from ..content.visuals import (
    SOURCE_BRIEF,
    SOURCE_DRIVE,
    SOURCE_GENERATED,
    SOURCE_NONE,
    SOURCE_PLAIN,
    SOURCE_USER,
    find_media_template,
    generate_image,
    size_for_format,
)
from ..content.slots_visual import (
    SLOTS_MODE_AI,
    SLOTS_MODE_PHOTO,
    SLOTS_MODE_PLAIN,
    SlotsCardBuild,
    build_slots_card,
    resolve_mode as resolve_slots_card_mode,
    with_story_links,
)
from ..content.story_links import links_instruction as story_links_instruction
from ..content.slots_card import card_contact_lines as slots_card_contact_lines
from ..content.visual_text_check import verify_slots_card
from ..content.policies import (
    foreign_niche_markers,
    load_content_policy,
    load_platform_rule,
    niche_for_location,
    supply_confirmation_markers_for_location,
    supply_note_triggers_for_location,
)
from ..content.entities import names_match, normalize_name
from ..content.plan_editor import (
    PlanEditError,
    PlanNoChangeError,
    apply_plan_edit,
    validate_plan_drafts,
)
from ..content.plan_parser import parse_plan_reply
from ..content.post_generator import (
    PostGenerationError,
    generate_post,
    load_recent_publications,
)
from ..content.post_prompt import supply_note_required
from ..content.post_source import (
    POST_SOURCE_IDEA,
    POST_SOURCE_PLAN,
    POST_SOURCE_UNSUPPORTED,
    build_idea_row,
    detect_post_request,
    draft_rows,
    next_row,
    parse_target_date,
    project_today,
    request_date_from_text,
    rows_for_date,
)
from ..content.post_style import load_post_style
from ..content.place_names import canonicalize_draft_places
from ..content.branding import apply_brand, template_is_branded
from ..content.contacts import (
    append_contact_block,
    contacts_from_profile,
    get_contacts,
)
from ..content.safety import FREE_SLOTS_FORMAT
from ..content.dates import (
    MAX_POST_DATES,
    MONTHS_GENITIVE,
    DatesResult,
    resolve_dates,
)
from ..content.visual_text_check import has_text as background_has_text
from ..content.story import (
    FONT_MISSING_TEXT,
    POST_FORMAT_TITLES,
    STORY_FORMAT_BOTH,
    STORY_FORMAT_POST,
    STORY_FORMAT_STORY,
    StoryFontMissingError,
    detect_post_format,
    generate_story_text,
    normalize_post_format,
    render_story_image,
)
from ..content.voice import (
    MIN_VOICE_DURATION_SECONDS,
    MIN_VOICE_WORDS,
    VoiceError,
    looks_like_hallucination,
    transcribe_voice,
    voice_duration_seconds,
)
from ..content.quality_gate import validate_post_draft
from ..content.sheet_writer import approve_post
from ..content.quality_models import QualityGateError
from ..content.quality_reports import save_validation_report
from ..content import publication as publication_service
from ..content.publication_registry import (
    PUBLICATION_STATUS_PUBLISHED,
    PublicationRegistry,
)
from ..sheets.errors import PlanDateConflictError, SheetsError
from . import actions as visual_actions_registry
from . import keyboards
from .client import split_message
from .intents import detect_location, parse_voice_intent
from .session import DRAFT_VARIANTS, MODE_TITLES, MODES, SessionStore
from .visual_state import (
    VISUAL_STAGE_DRAFT,
    VISUAL_STAGE_QUESTION,
    VisualPending,
    VisualStateStore,
)

STATUS_READY = "Готов к проверке"
STATUS_FIX = "Требует правки"
STATUS_PREFIX = "Статус:"
MAX_PLAN_REGENERATIONS = 5
MAX_PREVIOUS_TOPICS_IN_SESSION = 10
SAVE_PLAN_COMMANDS = {"сохрани план", "сохранить план", "save plan"}
CANCEL_PLAN_COMMANDS = {"отмена плана", "отмени план", "cancel plan"}
# Общеязыковые маркеры: фраза означает «сделай план заново», а не правку.
PLAN_REGENERATION_MARKERS = (
    "перегенерируй",
    "перегенерировать",
    "переделай",
    "переделаем",
    "переделать",
    "сделай новый",
    "сделай новую",
    "сделай другой",
    "другой вариант",
    "новый вариант",
    "мне не нравится",
    "не нравится",
    "не то",
    "заново",
    "новый план",
    "другой план",
)
# Явные слотовые команды: это правка, даже если есть маркер регенерации.
PLAN_SLOT_EDIT_MARKERS = ("пункт", "местами", "акци", "замени", "придумай")
PLAN_WISH_NOISE = {"план", "плана", "пожалуйста", "давай", "его", "этот", "эту"}
ACCESS_DENIED_TEXT = (
    "Доступ ограничен: бот работает только для владельца и контент-менеджера."
)
# Действие «Свободные окна на сегодня/дату»: только для салона «Точка Красоты».
FREE_SLOTS_ACTION_WORDS = ("свободн",)
FREE_SLOTS_WINDOW_STEMS = ("окн", "окош", "слот")
FREE_SLOTS_SERVICE_WORDS = frozenset(
    {
        "свободные",
        "свободных",
        "свободное",
        "свободно",
        "окна",
        "окно",
        "окон",
        "окошки",
        "окошек",
        "окошко",
        "слоты",
        "слотов",
        "сделай",
        "сделать",
        "покажи",
        "показать",
        "пост",
        "поста",
        "посты",
        "сторис",
        "сториз",
        "на",
        "мне",
        "нужен",
        "нужны",
        "пожалуйста",
        "давай",
        "запиши",
        "запись",
    }
)
# Названия точек формата «Свободные окошки» — из единого списка локаций.
_FREE_SLOTS_LOCATION_TITLES = tuple(
    dict.fromkeys(
        LOCATION_NAMES.get(canonical_location_id(code), code)
        for code in FREE_SLOTS_LOCATIONS
    )
)
FREE_SLOTS_TK_ONLY_TEXT = (
    "Формат «Свободные окошки» доступен только для локации "
    + " и локации ".join(
        f"«{title}»" for title in _FREE_SLOTS_LOCATION_TITLES
    )
    + ": расписание подключено к ним."
)
FREE_SLOTS_NO_REPORT_TEXT = (
    "Нет отчёта по занятости на эту дату: файл data/free_slots/schedule.json "
    "не найден. Публикация не создаётся."
)
FREE_SLOTS_REPORT_ERROR_TEXT = (
    "Не удалось прочитать отчёт по занятости: {error}. Публикация не создаётся."
)
FREE_SLOTS_EMPTY_TEXT = (
    "Свободных окон нет ни сегодня, ни завтра утром — публикация не создаётся."
)
# Диапазон/перечисление дат длиннее MAX_POST_DATES дней (запуск 12Б-4):
# вежливый отказ с предложением уточнить даты.
FREE_SLOTS_TOO_MANY_DATES_TEXT = (
    f"За один пост можно показать не больше {MAX_POST_DATES} дней. "
    "Уточните, пожалуйста, даты — например, «завтра-послезавтра» "
    "или «29 и 30 декабря»."
)
# Обязательный вопрос о визуале: не входит в лимит уточняющих вопросов.
VISUAL_QUESTION_TEXT = (
    "Какие макеты или фотографии будем использовать: предоставите материалы, "
    "выберем из медиабанка или подготовить визуал для самостоятельного создания?"
)
VISUAL_QUESTION_HINT = (
    "Ответьте кнопкой ниже или текстом: «предоставлю материалы», "
    "«выберем из медиабанка» или «подготовить визуал самостоятельно»."
)
VISUAL_OWN_MARKERS = (
    "предостав",
    "свои материал",
    "пришлю",
    "пришлём",
    "пришлем",
    "мои материал",
    "мои фото",
    "материалы есть",
)
VISUAL_BANK_MARKERS = (
    "медиабанк",
    "из банка",
    "выберем",
    "выбрать из",
    "шаблон",
)
VISUAL_BRIEF_MARKERS = (
    "самостоятельн",
    "самому",
    "сама",
    "сам ",
    "подготовить визуал",
    "бриф",
    "описание",
)
VISUAL_TEMPLATE_FOUND_TEXT = (
    "Шаблон из медиабанка приложен к черновику: файлов — {count}."
)
VISUAL_TEMPLATE_FOUND_NO_FILE_TEXT = (
    "Шаблон в медиабанке найден ({rows} записей), но файл ещё не скачан в кеш. "
    "Выполните media-sync — и шаблон появится в боте."
)
VISUAL_TEMPLATE_NONE_TEXT = (
    "Шаблон в медиабанке не найден. Можно сгенерировать картинку кнопкой ниже "
    "или подготовить визуал самостоятельно."
)
VISUAL_OWN_TEXT = (
    "Хорошо: материалы пришлёте сами — прикрепите их к публикации при выкладке. "
    "Описание кадра оставлено в поле «Визуал»."
)
VISUAL_BRIEF_TEXT = (
    "Хорошо: визуал подготовите самостоятельно. Описание кадра — в поле «Визуал»."
)
VISUAL_NO_DRAFT_TEXT = "Нет черновика для генерации картинки."
# Локация черновика не совпала с локацией слотов/контактов: чужие данные не публикуем.
FREE_SLOTS_LOCATION_MISMATCH_TEXT = (
    "Данные локации не совпали: черновик не создан. Выберите локацию заново."
)
# «Сделай визуал к этому посту», когда черновика ещё нет.
VISUAL_NEEDS_DRAFT_TEXT = "Сначала нужен черновик"
VISUAL_STATE_SAVED_TEXT = "Визуал черновика обновлён."
VISUAL_ACTION_CURRENT = "current"
# Визуал к последнему утверждённому посту (активного черновика нет).
VISUAL_ACTION_APPROVED = "approved"
VISUAL_ALREADY_CHOSEN_TEXT = "Визуал для этого поста уже выбран"
# Повторная просьба о визуале, когда визуал уже выбран (пункт 18).
VISUAL_ALREADY_CHOSEN_QUESTION = "Визуал уже выбран ({label}). Изменить?"
VISUAL_KEPT_TEXT = "Оставил текущий визуал."
# Короткие фразы-локации в ответ на отложенный запрос (пункт 19):
# служебные слова, которые можно убрать перед проверкой «только локация».
LOCATION_ONLY_SERVICE_WORDS = frozenset(
    {"пост", "для", "создай", *GENERIC_CONTENT_WORDS}
)
LOCATION_ONLY_FILLER = frozenset(
    {
        "для",
        "в",
        "во",
        "на",
        "из",
        "по",
        "и",
        "с",
        "к",
        "точка",
        "точки",
        "точке",
        "точку",
        "точкой",
        "красоты",
        "красота",
        "салон",
        "салона",
        "салоне",
        "салону",
        "салоном",
        "жидкий",
        "жидкого",
        "жидкому",
        "жидком",
        "жидким",
        "жидкие",
        "хлеб",
        "хлеба",
        "хлебу",
        "хлебом",
        "лукьяново",
        "лукьянова",
        "лукьянове",
        "лукьянов",
        "скрипово",
        "скрипова",
        "скрипове",
        "скрипов",
        "беляево",
        "бабушкинская",
        "бабушкинской",
        "миклухо",
        "маклая",
        "юзао",
        "свао",
        "тк",
        "tk",
        "деревня",
        "деревне",
        "деревни",
        "деревню",
    }
)
# Окно защиты от двойного нажатия кнопки локации (пункт 21а).
LOCATION_PICK_DEDUP_SECONDS = 2.0
# Жизнь last_approved — 24 часа.
LAST_APPROVED_TTL = timedelta(hours=24)
VISUAL_GENERATED_TEXT = (
    "Картинка сгенерирована: {name} ({model}, {size}). "
    "Нажмите «Другая картинка», чтобы получить новый вариант."
)
VISUAL_GENERATE_ERROR_TEXT = "Не удалось сгенерировать картинку: {error}"
# Фон окошек после повторов всё равно с текстом: результат оставляем, но
# предупреждаем — второй вариант можно получить кнопкой (запуск 12А).
SLOTS_BG_TEXT_WARNING = (
    "На фоне может быть текст: нажмите «Другая картинка», чтобы получить "
    "новый вариант."
)
# Понятное сообщение вместо технической ошибки генерации (402, сеть, таймаут).
VISUAL_GENERATE_UNAVAILABLE_TEXT = (
    "Генерация картинок сейчас недоступна, проверьте баланс у провайдера. "
    "Можно выбрать вариант ниже."
)
VISUAL_PLAIN_TEXT = (
    "Готово: карточка без фото на фирменном фоне — логотип и цвета бренда."
)
VISUAL_PLAIN_NO_DRAFT_TEXT = "Карточка без фото готова."
VISUAL_NONE_TEXT = "Хорошо, оставим пост без картинки."
VISUAL_BANK_ONLY_NONE_TEXT = (
    "Шаблон в медиабанке не найден. Можно выбрать «Карточка без фото» "
    "или оставить пост без картинки."
)
# Бренд назван без филиала, а точек у бренда несколько — уточняем одной кнопкой.
SALON_LOCATION_CHOICE_TEXT = (
    "У «Точки Красоты» две локации. Уточните, пожалуйста:"
)
# Императивные просьбы сделать пост/окошки (в отличие от простого вопроса).
FREE_SLOTS_REQUEST_VERBS = frozenset(
    {
        "сделай",
        "сделать",
        "сделаем",
        "создай",
        "создать",
        "создайте",
        "подготовь",
        "подготовить",
        "сформируй",
        "сформировать",
        "нужен",
        "нужны",
        "пост",
        "поста",
        "черновик",
        "черновика",
    }
)
VISUAL_EXPIRED_TEXT = "Сессия визуала истекла. Начнём заново?"
VISUAL_INACTIVE_TEXT = (
    "Выбор визуала уже не активен. Выберите режим и локацию заново — "
    "и пришлю новый вопрос о визуале."
)
VISUAL_PHOTO_ATTACHED_TEXT = "Фото прикреплено к черновику: {name}."
VISUAL_PHOTO_NO_DRAFT_TEXT = (
    "Фото получено. Выберите режим и локацию, и я прикреплю его к черновику"
)
VISUAL_PHOTO_TOO_BIG_TEXT = "Фото больше 20 МБ — Telegram не отдаёт такие файлы."
VISUAL_PHOTO_BAD_TYPE_TEXT = "Нужно изображение (JPEG, PNG, WebP). Файл не принят."
VISUAL_PHOTO_ERROR_TEXT = "Не удалось загрузить фото: {error}"
VOICE_LOCATION_AMBIGUOUS_TEXT = (
    "Уточните точку «Жидкого хлеба»: Лукьяново или Скрипово?"
)
OWN_MESSAGE_PREFIXES = (
    "черновик поста",
    "пост утверждён:",
    "пост утвержден:",
    "cqg:",
    "замечания:",
    "🎤 распознано:",
)
OWN_MESSAGE_TEXT = (
    "Похоже, это моё сообщение. Пришлите идею или дату плана."
)
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
INCOMING_PHOTO_DIR = POST_DRAFTS_DIR.parent / "post_images" / "_incoming"
VOICE_RECOGNIZED_PREFIX = "🎤 Распознано: "
VOICE_DOWNLOAD_ERROR_TEXT = "Не удалось загрузить голосовое сообщение: {error}"
VOICE_TRANSCRIBE_ERROR_TEXT = "Не удалось распознать голосовое сообщение: {error}"
VOICE_EMPTY_TEXT = "Не удалось распознать речь. Попробуйте записать ещё раз."
VOICE_UNRECOGNIZED_TEXT = (
    "Не удалось разобрать голосовое, повторите или напишите текстом."
)


def _parse_visual_answer(text: str) -> str | None:
    """Ответ на вопрос о визуале (делегирует в единый реестр actions.py)."""
    return visual_actions_registry.parse_visual_answer(text)


def _default_media_resolver():
    """Медиабанк Google Drive для бота; None, если реестр ещё не готов."""
    from ..drive.public_provider import PublicDriveProvider

    try:
        index = load_media_index()
    except FileNotFoundError:
        logger.warning("Реестр медиа не найден: медиабанк недоступен.")
        return None
    except Exception:
        logger.warning("Не удалось прочитать реестр медиа.", exc_info=True)
        return None
    try:
        provider = PublicDriveProvider()
    except Exception:
        logger.warning(
            "Провайдер Google Drive недоступен: медиабанк без скачивания.",
            exc_info=True,
        )
        provider = None
    return MediaResolver(index, provider=provider, cache_dir=MEDIA_CACHE_DIR)


def _photo_payload(message: dict) -> dict | None:
    """Фото или документ-изображение из сообщения; иначе ``None``."""
    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        largest = max(
            (item for item in photos if isinstance(item, dict)),
            key=lambda item: int(item.get("file_size") or 0) or int(item.get("width") or 0) * int(item.get("height") or 0),
            default=None,
        )
        if largest and largest.get("file_id"):
            return {
                "file_id": str(largest["file_id"]),
                "file_size": int(largest.get("file_size") or 0),
                "mime_type": "image/jpeg",
                "file_name": "",
                "is_document": False,
            }
    document = message.get("document")
    if isinstance(document, dict) and document.get("file_id"):
        mime = str(document.get("mime_type") or "").lower()
        if mime.startswith("image/"):
            return {
                "file_id": str(document["file_id"]),
                "file_size": int(document.get("file_size") or 0),
                "mime_type": mime,
                "file_name": str(document.get("file_name") or ""),
                "is_document": True,
            }
        return {
            "file_id": str(document["file_id"]),
            "file_size": int(document.get("file_size") or 0),
            "mime_type": mime,
            "file_name": str(document.get("file_name") or ""),
            "is_document": True,
            "unsupported": True,
        }
    return None


MODE_HINTS = {
    "ideas": "Пришлите готовый план текстом или «-», чтобы взять темы из базы.",
    "quick": "Опишите бизнес-задачу: что и для какой аудитории нужно.",
    "draft": "Опишите идею поста.",
    "check": "Пришлите текст поста на проверку.",
    "post": (
        "Пришлите идею или дату плана: «по плану», «на завтра», "
        "«на 11 декабря», «следующий пост». Без текста будет план на сегодня. "
        "Для салона доступно действие «Свободные окна на сегодня»."
    ),
}
MENU_TEXT = (
    "Контент-ассистент. Выберите режим:\n"
    "1. Контент-план\n2. Идеи по плану\n3. Быстрый запрос\n"
    "4. Черновик поста\n5. Проверка текста\n6. Готовый пост\n\n"
    "Бот не публикует контент: результат всегда в статусе "
    "«Готов к проверке» или «Требует правки»."
)
NO_PLAN_TEXT = (
    "Для этой локации пока нет сохранённого контент-плана, поэтому идеи "
    "по плану построить не из чего.\n\n"
    "Предлагаю режим «Быстрый запрос»: опишите бизнес-задачу — пришлю "
    "4–5 идей по базе знаний."
)


POST_PUB_ID_HINT = (
    "Публикации по pub-… не собираю: напишите идею или дату плана — "
    "например, «на завтра»."
)
POST_NO_PLAN_TEXT = (
    "На эту дату строки плана нет. Пришлите идею поста текстом "
    "или сформируйте план в режиме «Контент-план»."
)
POST_APPROVED_TEXT = (
    "На эту дату пост уже утверждён (строка {plan_id}). "
    "Пришлите идею или выберите другую дату."
)
POST_SECOND_POST_TEXT = (
    "На эту дату уже есть утверждённый пост {publication_id}. Создать второй?"
)
POST_SECOND_POST_NO_ID_TEXT = (
    "На эту дату уже есть утверждённый пост. Создать второй?"
)
POST_SECOND_POST_CANCELLED_TEXT = (
    "Отмена: второй пост не создан. В таблицу ничего не записано."
)
POST_SECOND_POST_INACTIVE_TEXT = "Подтверждение второго поста уже не активно."
POST_OTHER_DATE_TEXT = "Пришлите другую дату — например, «на завтра» или «на 20 декабря»."
POST_APPROVED_NO_POST_TEXT = (
    "Утверждённого поста для визуала нет. Сначала подготовьте и утвердите пост."
)
POST_MULTIPLE_TEXT = "На эту дату несколько строк плана. Выберите нужную:"
POST_READ_ERROR = (
    "Не удалось прочитать лист 12: {error}. Пришлите идею поста текстом."
)
POST_IDEA_FOREIGN_TEXT = (
    "Идея похожа на другую нишу (маркеры: {markers}). "
    "Подтвердите: отправьте «подтверждаю» или пришлите другую идею."
)
POST_IDEA_DECLINE_TEXT = (
    "Хорошо. Пришлите другую идею или дату плана — например, «на завтра»."
)
POST_IDEA_CONFIRM_PREFIXES = ("подтвержд",)
POST_IDEA_CONFIRM_WORDS = {"да", "верно", "все верно", "ок", "хорошо"}
POST_IDEA_DECLINE_WORDS = {"нет", "отмена", "не надо", "другая идея"}
POST_CONFIRM_WORDS = {
    "утверждаю",
    "утвердить",
    "подтверждаю",
    "approve",
    "да",
}
POST_CONFIRM_PREFIXES = ("утвержд", "подтвержд")
# Подтверждение внутри фразы вместе с просьбой о визуале.
POST_CONFIRM_WORD_FORMS = frozenset(
    {"утверждаю", "утверждаем", "подтверждаю", "подтверждаем", "утвердить"}
)
# Предупреждение при сбросе неутверждённого черновика (смена режима/локации).
PENDING_POST_DROPPED_TEXT = "Черновик {publication_id} не утверждён и сброшен"
# Явные признаки правки черновика: с ними фраза остаётся ответом по черновику.
POST_EDIT_MARKERS = (
    "перепиши",
    "переписать",
    "переделай",
    "исправь",
    "поправь",
    "замени",
    "убери",
    "добавь",
    "сократи",
    "короче",
    "измени",
)
# Просьбы подтвердить наличие после превью: фактов наличия в индексе нет.
POST_STOCK_PHRASES = (
    "все товары в наличии",
    "все в наличии",
    "в наличии",
    "подтверждаю наличие",
    "подтвердить наличие",
)
POST_STOCK_UNSUPPORTED_TEXT = (
    "Не могу подтвердить наличие: колонка «Наличие» не входит в "
    "проиндексированные факты, а политика требует формулировку "
    "«Наличие уточняйте перед поездкой». Черновик не изменён."
)
POST_CONFIRM_HINT_TEXT = (
    "Черновик готов. Отправьте «утверждаю», чтобы записать его в лист 11, "
    "или воспользуйтесь кнопками «Перегенерировать»/«Отмена»."
)
# Сторис (пункт 6.5): бот не публикует — отдаёт картинку с подписью и поля.
STORY_FIELDS_HEADER = "Сторис: поля для проверки"
STORY_RU_LOAD_NOTE = (
    "Бот не публикует сторис: картинка и подпись — для ручной загрузки."
)
STORY_PREPARE_ERROR_TEXT = "Не удалось подготовить сторис: {error}"
STORY_NO_DRAFT_TEXT = "Нет черновика для смены формата."


@dataclass(frozen=True)
class OutgoingMessage:
    """Сообщение, которое нужно отправить в Telegram."""

    chat_id: int
    text: str
    reply_markup: dict | None = None
    photo_paths: tuple[str, ...] = ()
    # Текст — подпись (caption) к картинке, а не отдельное сообщение.
    photo_caption: bool = False


@dataclass(frozen=True)
class VisualOutcome:
    """Результат применения выбранного визуала к черновику."""

    draft: object
    photo_paths: tuple[str, ...] = ()
    extra_messages: tuple[tuple[str, dict | None], ...] = ()
    brand_applied: str = ""


VISUAL_SOURCE_LABELS = {
    "drive": "шаблон из медиабанка",
    "generated": "сгенерировано",
    "user": "материалы пользователя",
    "brief": "подготовит пользователь",
    "none": "не выбран",
}


def _default_assistant():
    from ..content.assistant import ContentAssistant

    return ContentAssistant()


def _default_plan_edit_llm():
    """LLM для правки плана: ленивый OpenAI-клиент из .env."""

    def chat(system: str, user: str, temperature: float) -> str:
        from ..config import CHAT_MODEL, create_openai_client

        response = create_openai_client().chat.completions.create(
            model=CHAT_MODEL,
            temperature=temperature,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        return response.choices[0].message.content or ""

    return chat


def _default_writer():
    from ..config import (
        GOOGLE_SERVICE_ACCOUNT_JSON,
        GOOGLE_SHEET_PLANS,
        GOOGLE_SHEET_PUBLICATIONS,
        GOOGLE_SHEETS_RETRIES,
        GOOGLE_SHEETS_TIMEOUT,
        GOOGLE_SPREADSHEET_ID,
    )
    from ..sheets.client import GoogleSheetsClient
    from ..sheets.writer import SheetsWriter

    client = GoogleSheetsClient(
        service_account_json=GOOGLE_SERVICE_ACCOUNT_JSON,
        spreadsheet_id=GOOGLE_SPREADSHEET_ID,
        retries=GOOGLE_SHEETS_RETRIES,
        timeout=GOOGLE_SHEETS_TIMEOUT,
    )
    return SheetsWriter(
        client,
        plans_sheet=GOOGLE_SHEET_PLANS,
        publications_sheet=GOOGLE_SHEET_PUBLICATIONS,
    )


def _location_title(location_id: str | None) -> str:
    return LOCATION_NAMES.get(location_id or "", location_id or "не выбрана")


def format_reply(reply, *, include_issues: bool = True) -> str:
    """Добавляет статус и контекст к ответу ассистента."""
    if include_issues:
        text = reply.render().strip()
    else:
        text = f"{reply.text.strip()}\n\n{STATUS_PREFIX} {reply.status}"
    if STATUS_PREFIX not in text:
        text = f"{text}\n\n{STATUS_PREFIX} {reply.status}"
    mode_title = (
        "уточнение"
        if reply.mode == "clarification"
        else MODE_TITLES.get(reply.mode, reply.mode)
    )
    header = (
        f"Локация: {_location_title(reply.location_id)}\n"
        f"Режим: {mode_title}\n"
    )
    return f"{header}\n{text}"


def _clarification_matches(reply) -> tuple[str, ...]:
    """Ближайшие подтверждённые позиции из текста уточнения."""
    text = str(getattr(reply, "text", "") or "")
    marker = "Ближайшее подтверждённое в базе:"
    if marker not in text:
        return ()
    tail = text.split(marker, 1)[1].strip().splitlines()[0].strip()
    if not tail or "подходящих позиций нет" in tail:
        return ()
    value = tail.rstrip(".").strip()
    return (value,) if value else ()


def _free_slots_requested(text: str) -> bool:
    """True для действия «Свободные окна на сегодня/дату»."""
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized:
        return False
    words = re.findall(r"[а-яa-z0-9.]+", normalized)
    has_action = any(
        any(marker in word for marker in FREE_SLOTS_ACTION_WORDS) for word in words
    )
    has_window = any(
        any(word.startswith(stem) or stem in word for stem in FREE_SLOTS_WINDOW_STEMS)
        for word in words
    )
    return has_action and has_window


def _free_slots_post_request(text: str) -> bool:
    """True для явной просьбы «сделай пост/окошки» (не простой вопрос).

    «Сделай свободные окошки для Беляева» — запрос черновика, а «Есть свободные
    окна на завтра?» — справочный вопрос о расписании.
    """
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized or not _free_slots_requested(normalized):
        return False
    if "?" in str(text or "") or "врем" in normalized:
        return False
    words = set(re.findall(r"[а-яa-z]+", normalized))
    return bool(words & FREE_SLOTS_REQUEST_VERBS)


def _brand_only_request(text: str, location_id: str | None) -> bool:
    """Бренд назван без филиала: «Точка Красоты»/«салон» без Беляево/Бабушкинской.

    У «Точки Красоты» две точки, поэтому такой запрос уточняется кнопкой выбора
    вместо молчаливого выбора общего кода TK.
    """
    if not brand_needs_branch(location_id):
        return False
    return not place_mentions(text)


def _free_slots_named_date(text: str, *, today):
    """Дата, если она названа во фразе; ``None`` — дата не названа.

    Понимает «сегодня», «завтра», «послезавтра», «на 25.12», «на 11 декабря»,
    причём в исходной фразе: служебные слова («по мастерам», «по свободным
    окошкам») дату не скрывают.
    """
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized:
        return None
    if re.search(r"\bпослезавтра\b", normalized):
        return today + timedelta(days=2)
    if re.search(r"\bзавтра\b", normalized):
        return today + timedelta(days=1)
    if re.search(r"\bсегодня\b", normalized):
        return today
    named = re.search(
        r"(?:^|\s)(?:на\s+)?(\d{1,2}\s+[а-я]+(?:\s+\d{4})?)(?:\s|$)", normalized
    )
    numeric = re.search(
        r"(?<!\d)(\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?)(?!\d)", normalized
    )
    for candidate in (named.group(1) if named else None, numeric.group(1) if numeric else None):
        if not candidate:
            continue
        target = parse_target_date(candidate, today=today)
        if target is not None:
            return target
    return None


def _free_slots_named_dates(text: str, *, today) -> DatesResult:
    """Даты из фразы для поста «Свободные окошки» (диапазоны и перечисления).

    Понимает «завтра-послезавтра», «сегодня и завтра», «на 29 и 30»,
    «29-30 декабря», «на 29.12 и 30.12». Пусто — дата не названа; больше
    ``MAX_POST_DATES`` дней — ``too_many`` (вежливый отказ с уточнением).
    """
    return resolve_dates(text, today=today, max_days=MAX_POST_DATES)


def _free_slots_target_date(text: str, *, today):
    """Дата поста по фразе «свободные окна на сегодня/завтра/11 декабря».

    Без названной даты возвращается «сегодня»: тогда в публикацию попадает и
    завтрашнее утро до 12:00 (правило запуска 10в).
    """
    return _free_slots_named_date(text, today=today) or today


def _post_confirmed_in_text(text: str) -> bool:
    """В фразе есть подтверждение («утверждаю», «подтверждаю»)."""
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized:
        return False
    if normalized in POST_CONFIRM_WORDS or normalized.startswith(
        POST_CONFIRM_PREFIXES
    ):
        return True
    words = set(re.findall(r"[а-яa-z]+", normalized))
    return bool(words & POST_CONFIRM_WORD_FORMS)


def _draft_visual_applied(draft) -> bool:
    """Визуал черновика уже выбран (не пусто и не «не выбран»)."""
    source = str(getattr(draft, "visual_source", "") or "")
    return bool(source) and source != SOURCE_NONE


def _draft_visual_attached(draft) -> bool:
    """Визуал не только назван словом, но и реально приложен файлами.

    «Предоставлю материалы»/«подготовлю сам» без файлов — обещание, а не
    выбранный визуал: на повторную просьбу снова спрашиваем о макетах.
    """
    if not _draft_visual_applied(draft):
        return False
    return bool(tuple(getattr(draft, "visual_paths", ()) or ()))


def _visual_label(draft) -> str:
    """Короткая подпись выбранного визуала для вопроса «Изменить?»."""
    source = str(getattr(draft, "visual_source", "") or "")
    label = VISUAL_SOURCE_LABELS.get(source, source or "визуал")
    paths = tuple(getattr(draft, "visual_paths", ()) or ())
    names = ", ".join(Path(str(item)).name for item in paths[:2] if str(item))
    return f"{label}: {names}" if names else label


def _location_only_request(text: str) -> str | None:
    """Локация из фразы без темы: «Пост для Скрипова», «для салона», «Лукьяново».

    Служебные слова («пост», «для», «создай», ``GENERIC_CONTENT_WORDS``)
    отбрасываются; если после них остались только слова локации, возвращается
    её идентификатор. Тема или дата во фразе → ``None`` (это новый запрос).
    """
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized:
        return None
    tokens = [
        token
        for token in re.findall(r"[а-яa-z0-9]+", normalized)
        if token not in LOCATION_ONLY_SERVICE_WORDS
    ]
    if not tokens:
        return None
    if any(token not in LOCATION_ONLY_FILLER for token in tokens):
        return None
    location_id, ambiguous = detect_location(normalized)
    if ambiguous:
        return None
    if location_id is None:
        if any(token.startswith("салон") for token in tokens):
            return LOCATION_TK
        return None
    return location_id


def _strip_location_header(messages: list[OutgoingMessage]) -> list[OutgoingMessage]:
    """Убирает повторную строку «Локация: …» из ответа по отложенному запросу."""
    result: list[OutgoingMessage] = []
    for message in messages:
        text = str(message.text or "")
        if text.startswith("Локация: ") and "\n" in text:
            _first_line, rest = text.split("\n", 1)
            if rest.startswith("Режим:"):
                result.append(
                    OutgoingMessage(
                        message.chat_id,
                        rest.lstrip("\n"),
                        message.reply_markup,
                        message.photo_paths,
                    )
                )
                continue
        result.append(message)
    return result


def _parse_utc_datetime(value: object) -> datetime | None:
    """ISO-строка с датой-временем в UTC (для TTL ``last_approved``)."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _post_edit_requested(text: str) -> bool:
    """True, если фраза явно похожа на правку черновика («перепиши», «короче»)."""
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized:
        return False
    return any(marker in normalized for marker in POST_EDIT_MARKERS)


def _human_error(exc: Exception) -> str:
    """Человекочитаемая причина без технических кодов (402, латиницы, ссылок)."""
    text = " ".join(str(exc or "").split())
    if not text or len(text) > 200:
        return ""
    if re.search(r"[A-Za-z0-9]", text):
        return ""
    return text


def _is_slots_background(draft) -> bool:
    """True для постов «Свободные окошки»: фон проверяется на текст."""
    return (
        " ".join(str(getattr(draft, "format", "") or "").split())
        == FREE_SLOTS_FORMAT
    )


def _safe_background_verdict(checker, path) -> bool | None:
    """Ответ проверки фона: любая ошибка проверяющего — ``None`` (не мешает)."""
    try:
        return checker(path)
    except Exception:  # noqa: BLE001 — проверка не должна ломать генерацию
        logger.warning("Проверка фона на текст упала.", exc_info=True)
        return None


def _with_bg_warning(text: str, warning: str) -> str:
    """Текст сообщения с предупреждением о возможном тексте на фоне."""
    return f"{text}\n{warning}" if warning else text


# --- карточка «Свободные окошки»: режимы и стиль (запуск 12В) ----------------
SLOTS_STYLE_ASK_TEXT = (
    "Опишите одной фразой пожелание по оформлению карточки: цвета, украшения, "
    "настроение. Время и имена на карточке не изменятся."
)
SLOTS_STYLE_EMPTY_TEXT = (
    "Пожелание не распознано. Напишите одной фразой, например «добавь "
    "новогоднее настроение» или «в синих тонах»."
)
SLOTS_STYLE_SAVED_TEXT = "Стиль карточки обновлён: {wish}."
SLOTS_STYLE_NO_DRAFT_TEXT = (
    "Нет карточки окошек: сначала подготовьте пост «Свободные окошки»."
)
# Служебные слова запроса окошек, которые не являются пожеланием по стилю.
WISH_STOP_TOKENS = frozenset(
    {
        *FREE_SLOTS_SERVICE_WORDS,
        *LOCATION_ONLY_FILLER,
        *MONTHS_GENITIVE.values(),
        "сегодня",
        "завтра",
        "послезавтра",
        "добавь",
        "добавить",
        "хочу",
        "хочется",
        "чтобы",
        "чтоб",
        "бы",
        "немного",
        "чуть",
        "чуток",
        "плюс",
        "стиль",
        "стиле",
        "стиля",
        "оформи",
        "оформить",
        "оформление",
        "карточку",
        "карточке",
        "карточка",
        "карточки",
    }
)


def _visual_wish_from_request(text: str) -> str:
    """Пожелание по стилю из уже разобранного запроса окошек.

    Используется существующий разбор фразы: локации, даты и служебные слова
    (``FREE_SLOTS_SERVICE_WORDS``, ``LOCATION_ONLY_FILLER``) отбрасываются, а
    остаток («новогоднее настроение», «синих тонах», «поспокойнее») становится
    ``visual_wish``. Отдельного парсера запросов не появляется.
    """
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized:
        return ""
    tokens = re.findall(r"[а-яa-z]+", normalized)
    kept = [
        token
        for token in tokens
        if token not in WISH_STOP_TOKENS
        and not token.isdigit()
        and len(token) > 1
    ]
    return " ".join(kept)


def _callable_takes_prompt(func) -> bool:
    """Принимает ли генератор картинки аргумент ``prompt`` (иначе — фон 12А)."""
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    if "prompt" in parameters:
        return True
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


class TelegramBot:
    """Обрабатывает обновления Telegram и возвращает ответы для отправки."""

    def __init__(
        self,
        assistant=None,
        *,
        assistant_factory=None,
        writer_factory=None,
        post_generator_factory=None,
        facts_factory=None,
        plan_edit_llm_factory=None,
        schedule_loader_factory=None,
        visual_gate: bool = False,
        media_resolver_factory=None,
        image_generator_factory=None,
        slots_bg_text_checker=None,
        slots_card_verifier=None,
        voice_fetcher_factory=None,
        voice_transcriber_factory=None,
        visual_state_store: VisualStateStore | None = None,
        allowed_user_ids=(),
        sessions: SessionStore | None = None,
        story_text_factory=None,
        story_renderer=None,
        story_images_dir=None,
        publication_channels=None,
        publish_client=None,
        publish_client_factory=None,
        publish_dry_run: bool | None = None,
        publication_registry=None,
        publication_registry_factory=None,
        publish_sleep=None,
        post_drafts_dir=None,
    ) -> None:
        self._assistant = assistant
        self._assistant_factory = assistant_factory or _default_assistant
        self._writer_factory = writer_factory
        self._post_generator_factory = post_generator_factory or (lambda: generate_post)
        self._facts_factory = facts_factory or collect_facts
        self._plan_edit_llm_factory = plan_edit_llm_factory
        self._schedule_loader_factory = schedule_loader_factory
        self._visual_gate = visual_gate
        self._media_resolver_factory = media_resolver_factory
        self._image_generator_factory = image_generator_factory
        # Проверка фона окошек на текст (запуск 12А): по умолчанию — вопрос к
        # chat-модели с поддержкой изображений (content.visual_text_check).
        self._slots_bg_text_checker = slots_bg_text_checker
        # Проверка цифр AI-карточки окошек (запуск 12В): по умолчанию —
        # content.visual_text_check.verify_slots_card.
        self._slots_card_verifier = slots_card_verifier
        self._voice_fetcher_factory = voice_fetcher_factory
        self._voice_transcriber_factory = voice_transcriber_factory
        self._visual_states = (
            visual_state_store
            if visual_state_store is not None
            else VisualStateStore()
        )
        self._allowed = set(allowed_user_ids)
        self._sessions = sessions if sessions is not None else SessionStore()
        self._story_text_factory = story_text_factory or self._default_story_text
        self._story_renderer = story_renderer
        self._story_images_dir = story_images_dir
        self._publish_channels = publication_channels
        self._publish_client = publish_client
        self._publish_client_factory = publish_client_factory
        self._publish_dry_run = publish_dry_run
        self._publish_registry = publication_registry
        self._publish_registry_factory = publication_registry_factory
        self._publish_sleep = publish_sleep
        self._post_drafts_dir = post_drafts_dir
        # Последнее нажатие кнопки локации: (location_id, момент) — защита от
        # двойного клика (пункт 21а).
        self._location_picks: dict[int, tuple[str, float]] = {}

    def _default_story_text(self, draft):
        """Текст сторис по умолчанию: контакты из профиля локации."""
        try:
            contacts = get_contacts(
                str(getattr(draft, "location_id", "") or "")
            )
        except Exception:  # noqa: BLE001 — без профиля сторис всё равно выйдет
            logger.warning(
                "Контакты для сторис недоступны: подпись будет без контактов.",
                exc_info=True,
            )
            contacts = None
        return generate_story_text(draft, contacts=contacts)

    def _get_writer(self):
        if self._writer_factory is None:
            return _default_writer()
        return self._writer_factory()

    # --- публичный вход ---------------------------------------------------

    def handle(self, update: dict) -> list[OutgoingMessage]:
        """Преобразует обновление Telegram в список ответов."""
        callback = update.get("callback_query")
        if isinstance(callback, dict):
            return self._handle_callback(callback)
        message = update.get("message")
        if isinstance(message, dict):
            return self._handle_message(message)
        return []

    # --- внутренняя логика ------------------------------------------------

    @property
    def assistant(self):
        if self._assistant is None:
            self._assistant = self._assistant_factory()
        return self._assistant

    def _is_allowed(self, user: dict | None) -> bool:
        if not self._allowed:
            return True
        return (user or {}).get("id") in self._allowed

    def _handle_message(self, message: dict) -> list[OutgoingMessage]:
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return []
        if not self._is_allowed(message.get("from")):
            return [OutgoingMessage(int(chat_id), ACCESS_DENIED_TEXT)]

        text = str(message.get("text") or "").strip()
        session = self._sessions.get(int(chat_id))
        voice = message.get("voice")
        audio = message.get("audio")
        is_voice = isinstance(voice, dict) and bool(voice.get("file_id"))
        media = voice if is_voice else audio
        if not text and isinstance(media, dict) and media.get("file_id"):
            return self._handle_voice_message(
                int(chat_id), session, media, is_voice=is_voice
            )
        photo_payload = _photo_payload(message)
        if not text and photo_payload is not None:
            return self._handle_photo_message(
                int(chat_id), session, photo_payload
            )
        if not text:
            if (
                session.awaiting_text
                and session.mode == "post"
                and session.location_id
            ):
                return self._handle_post_request(
                    int(chat_id), session, session.location_id, ""
                )
            return [
                OutgoingMessage(
                    int(chat_id),
                    "Поддерживаются только текстовые запросы.",
                    keyboards.main_menu(),
                )
            ]
        return self._route_text(int(chat_id), session, text)

    def _download_photo(self, file_id: str) -> tuple[str, bytes]:
        # Загружает фото через ту же фабрику, что и голосовые (без сети в тестах).
        if self._voice_fetcher_factory is None:
            raise VoiceError("Загрузчик файлов не настроен.")
        fetcher = self._voice_fetcher_factory()
        if fetcher is None:
            raise VoiceError("Загрузчик файлов не настроен.")
        if hasattr(fetcher, "fetch_file"):
            return fetcher.fetch_file(file_id)
        if hasattr(fetcher, "fetch_voice"):
            return fetcher.fetch_voice(file_id)
        return fetcher(file_id)

    def _handle_photo_message(
        self, chat_id: int, session, payload: dict
    ) -> list[OutgoingMessage]:
        """Фото/документ-изображение: прикрепление к черновику или во временное хранилище."""
        if payload.get("unsupported"):
            return [
                OutgoingMessage(
                    chat_id, VISUAL_PHOTO_BAD_TYPE_TEXT, keyboards.after_reply_menu()
                )
            ]
        mime = str(payload.get("mime_type") or "").lower()
        if mime and not mime.startswith("image/"):
            return [
                OutgoingMessage(
                    chat_id, VISUAL_PHOTO_BAD_TYPE_TEXT, keyboards.after_reply_menu()
                )
            ]
        declared = int(payload.get("file_size") or 0)
        if declared > 20 * 1024 * 1024:
            return [
                OutgoingMessage(
                    chat_id, VISUAL_PHOTO_TOO_BIG_TEXT, keyboards.after_reply_menu()
                )
            ]
        file_id = str(payload.get("file_id") or "")
        try:
            filename, content = self._download_photo(file_id)
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    VISUAL_PHOTO_ERROR_TEXT.format(error=exc),
                    keyboards.after_reply_menu(),
                )
            ]
        if len(content) > 20 * 1024 * 1024:
            return [
                OutgoingMessage(
                    chat_id, VISUAL_PHOTO_TOO_BIG_TEXT, keyboards.after_reply_menu()
                )
            ]
        suffix = Path(str(payload.get("file_name") or filename or "")).suffix.lower()
        if suffix not in PHOTO_EXTENSIONS:
            suffix = ".jpg" if mime in {"image/jpeg", "image/jpg", ""} else ".png"
        draft = session.pending_post
        visual_pending = self._visual_states.get(chat_id)
        visual_active = visual_pending is not None and not self._visual_states.is_expired(
            visual_pending
        )
        if draft is not None and (visual_active or session.visual_mode == "own"):
            directory = POST_DRAFTS_DIR.parent / "post_images"
            directory.mkdir(parents=True, exist_ok=True)
            index = 1
            target = directory / f"{draft.publication_id}-user-{index}{suffix}"
            while target.exists():
                index += 1
                target = directory / f"{draft.publication_id}-user-{index}{suffix}"
            try:
                target.write_bytes(content)
            except OSError as exc:
                return [
                    OutgoingMessage(
                        chat_id,
                        VISUAL_PHOTO_ERROR_TEXT.format(error=exc),
                        keyboards.after_reply_menu(),
                    )
                ]
            paths = tuple(dict.fromkeys((*draft.visual_paths, str(target))))
            updated = replace(draft, visual_source=SOURCE_USER, visual_paths=paths)
            _draft_visual, card_visual, _brand_method = self._branded_visual(
                str(target), updated
            )
            try:
                save_post_draft(updated)
            except Exception:
                logger.warning("Черновик с картинкой не сохранён.", exc_info=True)
            session.pending_post = updated
            session.visual_mode = "own"
            self._remember_draft_visual_state(chat_id, updated, session)
            return [
                OutgoingMessage(
                    chat_id,
                    VISUAL_PHOTO_ATTACHED_TEXT.format(name=Path(card_visual).name),
                    keyboards.post_actions(
                        allow_approve=(
                            getattr(session.pending_post_report, "decision", "")
                            == "approve"
                        )
                    ),
                    photo_paths=(card_visual,),
                )
            ]
        incoming = INCOMING_PHOTO_DIR
        incoming.mkdir(parents=True, exist_ok=True)
        index = 1
        target = incoming / f"{chat_id}-{index}{suffix}"
        while target.exists():
            index += 1
            target = incoming / f"{chat_id}-{index}{suffix}"
        try:
            target.write_bytes(content)
        except OSError as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    VISUAL_PHOTO_ERROR_TEXT.format(error=exc),
                    keyboards.after_reply_menu(),
                )
            ]
        stored = [str(item) for item in (session.user_visual_paths or ())]
        stored.append(str(target))
        session.user_visual_paths = stored
        return [
            OutgoingMessage(
                chat_id, VISUAL_PHOTO_NO_DRAFT_TEXT, keyboards.main_menu()
            )
        ]

    def _download_voice(self, file_id: str) -> tuple[str, bytes]:
        """Загружает голосовое через фабрику из bot/app.py (без сети в тестах)."""
        if self._voice_fetcher_factory is None:
            raise VoiceError("Загрузчик голосовых не настроен.")
        fetcher = self._voice_fetcher_factory()
        if fetcher is None:
            raise VoiceError("Загрузчик голосовых не настроен.")
        if hasattr(fetcher, "fetch_voice"):
            return fetcher.fetch_voice(file_id)
        return fetcher(file_id)

    def _transcribe_audio(self, audio: bytes, filename: str) -> str:
        if self._voice_transcriber_factory is None:
            result = transcribe_voice(audio, filename=filename)
        else:
            transcriber = self._voice_transcriber_factory()
            result = transcriber(audio, filename=filename)
        return " ".join(str(getattr(result, "text", result) or "").split())

    def _handle_voice_message(
        self, chat_id: int, session, voice: dict, *, is_voice: bool = True
    ) -> list[OutgoingMessage]:
        """Голосовое → «🎤 Распознано: …» → та же маршрутизация, что для текста."""
        file_id = str(voice.get("file_id") or "")
        # Голосовое короче секунды — тишина: аудио не разбираем и не маршрутизируем.
        duration = voice_duration_seconds(voice.get("duration"))
        if (
            is_voice
            and duration is not None
            and duration < MIN_VOICE_DURATION_SECONDS
        ):
            return [
                OutgoingMessage(
                    chat_id, VOICE_UNRECOGNIZED_TEXT, keyboards.after_reply_menu()
                )
            ]
        try:
            filename, audio = self._download_voice(file_id)
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    VOICE_DOWNLOAD_ERROR_TEXT.format(error=exc),
                    keyboards.after_reply_menu(),
                )
            ]
        try:
            text = self._transcribe_audio(audio, filename)
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    VOICE_TRANSCRIBE_ERROR_TEXT.format(error=exc),
                    keyboards.after_reply_menu(),
                )
            ]
        if not text:
            return [
                OutgoingMessage(
                    chat_id, VOICE_EMPTY_TEXT, keyboards.after_reply_menu()
                )
            ]
        # Защита от галлюцинаций Whisper (тишина, шум, титры): короткий текст
        # и служебные фразы не маршрутизируем; режим, локация и состояние
        # сессии не меняются. Служебные команды («/start», «/cancel») — команды.
        # Короткие фразы-локации («Лукьяново», «для салона») не отсекаем
        # порогом слов, пока ждём локацию или есть отложенный запрос (пункт 19).
        location_expected = bool(session.deferred_request) or (
            bool(session.mode) and not session.location_id
        )
        if (
            is_voice
            and not text.startswith("/")
            and looks_like_hallucination(
                text,
                duration=duration,
                min_words=1 if location_expected else MIN_VOICE_WORDS,
            )
        ):
            return [
                OutgoingMessage(
                    chat_id, VOICE_UNRECOGNIZED_TEXT, keyboards.after_reply_menu()
                )
            ]
        recognised = OutgoingMessage(
            chat_id, f"{VOICE_RECOGNIZED_PREFIX}{text}"
        )
        if not text.startswith("/") and session.deferred_request:
            # Ответил только локацией — применяем её и выполняем отложенный
            # запрос целиком, не сбрасывая его (пункт 19).
            location_id = _location_only_request(text)
            if location_id is not None:
                return [
                    recognised,
                    *self._apply_deferred_location(chat_id, session, location_id),
                ]
        if (
            not text.startswith("/")
            and schedule_data.is_schedule_question(text)
            and not self._schedule_legacy_request(session, text)
        ):
            # Вопрос о свободных окнах мастеров отвечает по расписанию и не
            # меняет режим/локацию/отложенный запрос.
            return [recognised, *self._route_text(chat_id, session, text)]
        if text.startswith("/") or visual_actions_registry.is_visual_request(text):
            # Команды и просьба о визуале не меняют режим и локацию:
            # «сделай визуал к готовому посту» — это визуал, а не «Готовый пост».
            if not text.startswith("/"):
                session.deferred_request = None
            return [recognised, *self._route_text(chat_id, session, text)]
        intent = parse_voice_intent(text, today=self._today())
        resolved: list[OutgoingMessage] = []
        session.deferred_request = None
        if intent.mode and intent.mode != session.mode:
            # Режим из фразы важнее текущего: «сделай пост …» = «Готовый пост».
            # Локация сессии сохраняется, если во фразе она не названа.
            warning = self._drop_pending_post(chat_id, session)
            if warning:
                resolved.append(OutgoingMessage(chat_id, warning))
            session.mode = intent.mode
            session.awaiting_text = False
            session.awaiting_post_confirmation = False
            session.awaiting_post_idea_confirmation = False
        if intent.location_ambiguous:
            # «Жидкий хлеб» без деревни: запрос ждёт уточнения локации.
            session.deferred_request = text
            return [
                recognised,
                *resolved,
                OutgoingMessage(
                    chat_id,
                    VOICE_LOCATION_AMBIGUOUS_TEXT,
                    keyboards.locations_menu(),
                ),
            ]
        if intent.location_id:
            if intent.location_id != session.location_id:
                warning = self._drop_pending_post(chat_id, session)
                if warning:
                    resolved.append(OutgoingMessage(chat_id, warning))
            session.location_id = intent.location_id
            resolved.append(
                OutgoingMessage(
                    chat_id,
                    f"Локация: {_location_title(intent.location_id)}.",
                )
            )
        if session.mode is None:
            return [
                recognised,
                *resolved,
                OutgoingMessage(
                    chat_id,
                    "Сначала выберите режим и локацию.",
                    keyboards.main_menu(),
                ),
            ]
        if not session.location_id:
            # Локация не выбрана и не названа — спрашиваем локацию, а не режим;
            # запрос выполним сразу после выбора локации.
            session.deferred_request = text
            return [
                recognised,
                *resolved,
                OutgoingMessage(
                    chat_id,
                    f"Режим: {MODE_TITLES.get(session.mode, session.mode)}. "
                    "Выберите локацию:",
                    keyboards.locations_menu(),
                ),
            ]
        session.awaiting_text = True
        return [recognised, *resolved, *self._route_text(chat_id, session, text)]

    def _route_text(
        self, chat_id: int, session, text: str
    ) -> list[OutgoingMessage]:
        normalized_own = " ".join(str(text or "").lower().replace("ё", "е").split())
        if any(normalized_own.startswith(prefix) for prefix in OWN_MESSAGE_PREFIXES):
            return [
                OutgoingMessage(
                    chat_id, OWN_MESSAGE_TEXT, keyboards.after_reply_menu()
                )
            ]
        command = text.split()[0].lower()
        if command in {"/start", "/menu", "/help"}:
            self._visual_states.clear(chat_id)
            self._sessions.reset(chat_id)
            return [OutgoingMessage(chat_id, MENU_TEXT, keyboards.main_menu())]
        if command in {"/cancel", "/reset"}:
            self._visual_states.clear(chat_id)
            self._sessions.reset(chat_id)
            return [
                OutgoingMessage(
                    chat_id,
                    "Диалог сброшен. Выберите режим.",
                    keyboards.main_menu(),
                )
            ]
        if getattr(session, "awaiting_visual_style", False):
            # Ответ на «Стиль»: одна фраза пожелания по оформлению карточки.
            return self._apply_visual_style(chat_id, session, text)
        if session.deferred_request:
            # Фраза-локация («Пост для Скрипова», «Лукьяново») — применяем
            # локацию и выполняем отложенный запрос (пункт 19).
            location_id = _location_only_request(text)
            if location_id is not None:
                return self._apply_deferred_location(chat_id, session, location_id)
        if _free_slots_post_request(text):
            # «Сделай свободные окошки для Беляева» — черновик окошек (как в
            # «Готовом посте»), даже если режим ещё не выбран; простой вопрос
            # «Есть свободные окна?» остаётся справкой по расписанию.
            return self._handle_free_slots_post_request(chat_id, session, text)
        if schedule_data.is_schedule_question(text) and not self._schedule_legacy_request(
            session, text
        ):
            # «Есть свободные окна на завтра?» — ответ по таблице расписания;
            # в генерацию не идёт и текущий диалог (включая локацию) не меняет.
            return self._handle_schedule_request(chat_id, session, text)

        lowered = " ".join(text.lower().replace("ё", "е").split())
        if lowered in SAVE_PLAN_COMMANDS:
            return self._save_pending_plan(chat_id, session)
        if lowered in CANCEL_PLAN_COMMANDS:
            return self._cancel_pending_plan(chat_id, session)
        visual_pending = self._visual_states.get(chat_id)
        if visual_pending is not None:
            if self._visual_states.is_expired(visual_pending):
                return self._visual_expired(chat_id, session)
            choice = _parse_visual_answer(text)
            if choice is None:
                if visual_pending.stage == VISUAL_STAGE_QUESTION:
                    return [
                        OutgoingMessage(
                            chat_id,
                            f"{VISUAL_QUESTION_TEXT}\n{VISUAL_QUESTION_HINT}",
                            keyboards.visual_choice(),
                        )
                    ]
            elif choice in {"own", "bank", "brief"}:
                if visual_pending.stage == VISUAL_STAGE_QUESTION:
                    return self._resolve_visual_choice(chat_id, session, choice)
            elif choice == "generate":
                # «Сгенерируй картинку» на вопросе о макетах — выбор варианта
                # генерации, а не кнопка «Другая картинка» (пункт 33).
                if visual_pending.stage == VISUAL_STAGE_QUESTION:
                    return self._resolve_visual_choice(chat_id, session, choice)
                return self._handle_visual_callback(
                    chat_id, session, "visual:generate"
                )
            else:
                return self._handle_visual_callback(
                    chat_id,
                    session,
                    {"own": "visual:own", "bank": "visual:bank", "brief": "visual:brief"}.get(
                        choice, f"visual:{choice}"
                    ),
                )
        if visual_actions_registry.is_visual_request(text):
            return self._handle_visual_request(chat_id, session, text)
        if visual_pending is None and visual_actions_registry.looks_like_visual_answer(text):
            return [
                OutgoingMessage(
                    chat_id, VISUAL_INACTIVE_TEXT, keyboards.visual_restart()
                )
            ]
        if session.pending_clarification:
            return self._resolve_clarification_text(chat_id, session, text)
        if session.awaiting_plan_edit or (
            session.mode == "plan" and session.pending_plans
        ):
            return self._edit_pending_plan(chat_id, session, text)
        if (
            session.awaiting_post_confirmation
            and session.pending_post
            and session.mode == "post"
        ):
            if not self._is_new_post_request(text):
                return self._handle_post_confirmation_text(chat_id, session, text)
            # Фраза с датой — новый запрос, а не правка текущего черновика:
            # неутверждённый черновик сбрасываем и собираем новый.
            warning = self._drop_pending_post(chat_id, session)
            replies: list[OutgoingMessage] = []
            if warning:
                replies.append(OutgoingMessage(chat_id, warning))
            if session.mode and session.location_id:
                session.awaiting_text = True
                return [
                    *replies,
                    *self._dispatch(
                        chat_id, session.mode, session.location_id, text
                    ),
                ]
            return replies or [
                OutgoingMessage(
                    chat_id, POST_CONFIRM_HINT_TEXT, keyboards.after_reply_menu()
                )
            ]
        if (
            session.awaiting_post_idea_confirmation
            and session.mode == "post"
            and session.location_id
        ):
            return self._resolve_post_idea_confirmation(chat_id, session, text)
        if session.awaiting_text and session.mode and session.location_id:
            return self._dispatch(chat_id, session.mode, session.location_id, text)

        if session.mode and not session.location_id:
            # Запрос ждёт выбора локации и выполнится сразу после неё.
            session.deferred_request = text
            return [
                OutgoingMessage(
                    chat_id,
                    f"Режим: {MODE_TITLES.get(session.mode, session.mode)}. "
                    "Выберите локацию:",
                    keyboards.locations_menu(),
                )
            ]
        return [
            OutgoingMessage(
                chat_id,
                "Сначала выберите режим и локацию.",
                keyboards.main_menu(),
            )
        ]


    def _handle_callback(self, callback: dict) -> list[OutgoingMessage]:
        chat_id = ((callback.get("message") or {}).get("chat") or {}).get("id")
        if chat_id is None:
            return []
        if not self._is_allowed(callback.get("from")):
            return [OutgoingMessage(int(chat_id), ACCESS_DENIED_TEXT)]

        data = str(callback.get("data") or "")
        session = self._sessions.get(int(chat_id))

        if data.startswith("pub:"):
            return self._handle_publication_callback(int(chat_id), session, data)
        if visual_actions_registry.is_visual_callback(data):
            return self._handle_visual_callback(int(chat_id), session, data)
        if visual_actions_registry.post_format_action(data) is not None:
            return self._handle_post_format_callback(int(chat_id), session, data)
        if data.startswith("clar:"):
            return self._handle_clarification_callback(int(chat_id), session, data)
        if data == "slots:stale":
            # Пост по устаревшему файлу расписания — только по подтверждению.
            return self._confirm_stale_slots(int(chat_id), session)
        if data == "menu":
            replies: list[OutgoingMessage] = []
            if session.pending_post is not None:
                warning = self._drop_pending_post(int(chat_id), session)
                if warning:
                    replies.append(OutgoingMessage(int(chat_id), warning))
            session.reset()
            return [
                *replies,
                OutgoingMessage(int(chat_id), MENU_TEXT, keyboards.main_menu()),
            ]

        if data.startswith("mode:"):
            mode = data.split(":", 1)[1]
            if mode not in MODES:
                return [OutgoingMessage(int(chat_id), "Неизвестный режим.")]
            replies: list[OutgoingMessage] = []
            warning = self._drop_pending_post(int(chat_id), session)
            if warning:
                replies.append(OutgoingMessage(int(chat_id), warning))
            session.mode = mode
            session.location_id = None
            session.awaiting_text = False
            session.pending_clarification = None
            session.deferred_request = None
            session.post_format = STORY_FORMAT_POST
            session.pending_story = None
            session.pending_story_id = ""
            return [
                *replies,
                OutgoingMessage(
                    int(chat_id),
                    f"Режим: {MODE_TITLES[mode]}. Выберите локацию:",
                    keyboards.locations_menu(),
                ),
            ]

        if data.startswith("loc:"):
            location_id = data.split(":", 1)[1]
            pending_schedule = bool(
                session.deferred_request
                and schedule_data.is_schedule_question(session.deferred_request)
            )
            if session.mode is None and not pending_schedule:
                return [OutgoingMessage(int(chat_id), MENU_TEXT, keyboards.main_menu())]
            if self._is_repeated_location_pick(int(chat_id), session, location_id):
                # Двойное нажатие той же кнопки локации в том же состоянии:
                # повторное сообщение «Локация: …» не отправляем (пункт 21а).
                return []
            replies: list[OutgoingMessage] = []
            if session.location_id != location_id:
                if session.location_id:
                    self._reset_plan_history(session)
                warning = self._drop_pending_post(int(chat_id), session)
                if warning:
                    replies.append(OutgoingMessage(int(chat_id), warning))
            session.location_id = location_id
            deferred = session.deferred_request
            session.deferred_request = None
            if session.mode == "plan":
                plan_replies = [
                    *replies,
                    OutgoingMessage(
                        int(chat_id),
                        f"Локация: {_location_title(location_id)}. "
                        "Выберите период плана:",
                        keyboards.periods_menu(),
                    ),
                ]
                if deferred and schedule_data.is_schedule_question(deferred):
                    # Вопрос о свободных окнах ждал выбора локации.
                    plan_replies.extend(
                        self._route_text(int(chat_id), session, deferred)
                    )
                return plan_replies
            if session.mode == "draft":
                messages = self._start_draft_mode(int(chat_id), session, location_id)
                if deferred:
                    session.awaiting_text = True
                    messages = [
                        *messages,
                        *_strip_location_header(
                            self._route_text(int(chat_id), session, deferred)
                        ),
                    ]
                return [*replies, *messages]
            deferred_schedule = bool(
                deferred and schedule_data.is_schedule_question(deferred)
            )
            session.awaiting_text = True
            if deferred_schedule:
                # Вопрос о расписании ждал выбора локации: сразу отвечаем по
                # расписанию, без подсказки «Пришлите запрос текстом.» (п. 5а).
                return [
                    *replies,
                    *_strip_location_header(
                        self._route_text(int(chat_id), session, deferred)
                    ),
                ]
            messages = [
                OutgoingMessage(
                    int(chat_id),
                    f"Локация: {_location_title(location_id)}.\n"
                    f"{MODE_HINTS.get(session.mode, 'Пришлите запрос текстом.')}",
                )
            ]
            if deferred:
                # Запрос, ждавший выбора локации, выполняем автоматически;
                # строка «Локация: …» уже выведена — в ответе ассистента её не
                # повторяем (пункт 21а).
                messages.extend(
                    _strip_location_header(
                        self._route_text(int(chat_id), session, deferred)
                    )
                )
            return [*replies, *messages]

        if data.startswith("period:"):
            days = int(data.split(":", 1)[1] or 7)
            if session.mode != "plan" or not session.location_id:
                return [OutgoingMessage(int(chat_id), MENU_TEXT, keyboards.main_menu())]
            new_key = (session.location_id, self._today(), days)
            if (
                session.previous_plan_key is not None
                and session.previous_plan_key != new_key
            ):
                self._reset_plan_history(session)
            return self._run_plan(int(chat_id), session, days, plan_key=new_key)

        if data == "plan:save":
            return self._save_pending_plan(int(chat_id), session)
        if data == "plan:cancel":
            return self._cancel_pending_plan(chat_id, session)
        if data == "plan:regen":
            if not session.mode or not session.location_id:
                return [OutgoingMessage(chat_id, "Выберите режим и локацию заново.")]
            return self._run_plan(
                int(chat_id), session, self._pending_plan_days(session), is_regen=True
            )
        if data == "plan:edit":
            if not session.pending_plans:
                return [OutgoingMessage(chat_id, "Нет плана для правки.")]
            session.awaiting_plan_edit = True
            return [
                OutgoingMessage(
                    chat_id,
                    "Опишите правку плана: например «Поменяй местами 3 и 4» "
                    "или «Убери акцию в пункте 5».",
                    keyboards.plan_retry_actions(),
                )
            ]
        if data in {
            "plan:conflict_replace",
            "plan:conflict_skip",
            "plan:conflict_cancel",
        }:
            action = data.split(":", 1)[1]
            if action.startswith("conflict_"):
                action = action[len("conflict_") :]
            return self._resolve_plan_conflicts(int(chat_id), session, action)

        if data.startswith("gp:"):
            return self._generate_plan_post(
                int(chat_id), session, data.split(":", 1)[1]
            )
        if data == "post:approve":
            return self._approve_pending_post(int(chat_id), session)
        if data == "post:second_yes":
            if not session.awaiting_second_post_confirm or not session.pending_post:
                return [
                    OutgoingMessage(
                        int(chat_id),
                        POST_SECOND_POST_INACTIVE_TEXT,
                        keyboards.after_reply_menu(),
                    )
                ]
            session.awaiting_second_post_confirm = False
            session.second_post_confirmed = True
            return self._approve_pending_post(int(chat_id), session)
        if data == "post:second_cancel":
            session.awaiting_second_post_confirm = False
            session.second_post_confirmed = False
            return [
                OutgoingMessage(
                    int(chat_id),
                    POST_SECOND_POST_CANCELLED_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        if data == "post:regen":
            if not session.pending_post_plan:
                return [OutgoingMessage(int(chat_id), "Нет плана для перегенерации.")]
            plan_row = session.pending_post_plan
            if plan_row.get("plan_id"):
                return self._generate_plan_post(
                    int(chat_id), session, plan_row.get("plan_id", "")
                )
            return self._generate_ready_post(
                int(chat_id),
                session,
                plan_row,
                catalog_miss=session.pending_post_catalog_miss,
                idea_source=True,
            )
        if data == "post:cancel":
            self._visual_states.clear(int(chat_id))
            session.reset()
            return [
                OutgoingMessage(
                    int(chat_id),
                    "Черновик отменён. В таблицу ничего не записано.",
                    keyboards.main_menu(),
                )
            ]
        if data == "post:other_date":
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    int(chat_id),
                    POST_OTHER_DATE_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        if data == "post:approved_visual":
            session.awaiting_text = True
            return self._handle_visual_request(
                int(chat_id), session, "Сделай визуал к утверждённому посту"
            )
        if data == "post:new_date":
            row = dict(session.pending_post_plan or {})
            if not row:
                return [
                    OutgoingMessage(
                        int(chat_id),
                        POST_NO_PLAN_TEXT,
                        keyboards.no_plan_menu(),
                    )
                ]
            # Строку плана не сбрасываем: иначе повторное нажатие кнопки
            # отвечало бы «На эту дату строки плана нет».
            session.second_post_pending = True
            session.second_post_existing_publication = str(
                row.get("publication_id", "") or ""
            )
            session.second_post_confirmed = False
            session.awaiting_second_post_confirm = False
            session.allow_approved_date = True
            try:
                writer = self._writer_factory()
                return self._generate_ready_post(
                    int(chat_id), session, row, writer=writer
                )
            finally:
                session.allow_approved_date = False

        return [
            OutgoingMessage(
                int(chat_id), "Неизвестная команда.", keyboards.main_menu()
            )
        ]

    def _start_draft_mode(
        self, chat_id: int, session, location_id: str
    ) -> list[OutgoingMessage]:
        """Показывает draft-планы локации; иначе старый режим идеи."""
        try:
            writer = self._writer_factory() if self._writer_factory else None
            rows = (
                draft_rows(writer.read_plans(), location_id, self._today())
                if writer is not None
                else []
            )
        except Exception:
            logger.warning(
                "Не удалось прочитать контент-план: список пуст.", exc_info=True
            )
            rows = []
        if not rows:
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    f"Нет draft-планов для «{_location_title(location_id)}». "
                    "Опишите идею поста текстом.",
                    keyboards.after_reply_menu(),
                )
            ]
        # Строки в прошлом скрыты (draft_rows), порядок — по дате: первая
        # кнопка всегда ближайшая будущая строка. Текст тоже принимаем:
        # дата («на завтра») выбирает строку плана на эту дату.
        session.awaiting_text = True
        session.pending_post = None
        session.pending_post_plan = None
        session.pending_post_report = None
        session.awaiting_post_confirmation = False
        return [
            OutgoingMessage(
                chat_id,
                f"Локация: {_location_title(location_id)}. "
                "Выберите строку контент-плана:",
                keyboards.plan_choices(rows),
            )
        ]

    def _safe_plans(self, writer) -> list[dict]:
        try:
            return list(writer.read_plans())
        except Exception:
            logger.warning("Контент-план недоступен.", exc_info=True)
            return []

    def _recent_publications(self, writer, location_id: str) -> list[dict]:
        try:
            return load_recent_publications(writer, location_id, days=30)
        except Exception:
            logger.warning("Недавние публикации недоступны.", exc_info=True)
            return []

    def _switch_named_location(
        self, chat_id: int, session, text: str
    ) -> list[OutgoingMessage]:
        """Переключает локацию сессии, если в запросе назван другой салон.

        Так слоты, адрес, контакты, бренд и хештеги берутся из одной локации:
        «свободные окна по Беляево» при выбранной Бабушкинской — это Беляево.
        Неоднозначная локация («Жидкий хлеб») не переключается: её уточняют.
        """
        location_in_text, ambiguous = detect_location(text)
        if ambiguous or not location_in_text:
            return []
        if location_in_text == session.location_id:
            return []
        warning = self._drop_pending_post(chat_id, session)
        replies: list[OutgoingMessage] = []
        if warning:
            replies.append(OutgoingMessage(chat_id, warning))
        self._reset_plan_history(session)
        session.location_id = location_in_text
        replies.append(
            OutgoingMessage(
                chat_id, f"Локация: {_location_title(location_in_text)}."
            )
        )
        return replies

    def _schedule_legacy_request(self, session, text: str) -> bool:
        """«Свободные окна на сегодня» в режимах поста/черновика — прежний формат поста.

        Вопрос о свободных окнах мастеров («Есть свободные окна на завтра?»,
        «окна у Карины», «окошки на 22 декабря») расписанием отвечает всегда;
        здесь остаётся только старая фраза запроса формата «Свободные окошки».
        """
        if session.mode not in {"post", "draft"} or not _free_slots_requested(text):
            return False
        normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
        if "?" in str(text or "") or "врем" in normalized:
            return False
        words = set(re.findall(r"[а-яa-z]+", normalized))
        question_words = {
            "есть",
            "ли",
            "когда",
            "какие",
            "какой",
            "сколько",
            "покажи",
            "покажите",
            "найди",
            "найдите",
            "запись",
            "у",
        }
        return not (words & question_words)

    def _handle_schedule_request(
        self, chat_id: int, session, text: str
    ) -> list[OutgoingMessage]:
        """«Есть свободные окна на завтра?» — ответ по таблице расписания.

        Данные только из таблицы: филиал берётся по локации сессии (или из
        текста запроса), окна короче 30 минут не показываются, в посты ничего
        не попадает. Текущий диалог и deferred_request не сбрасываются.
        """
        if not schedule_data.is_configured():
            return [
                OutgoingMessage(
                    chat_id,
                    schedule_data.SCHEDULE_NOT_CONNECTED_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        location_in_text, ambiguous = detect_location(text)
        named_location = location_in_text is not None and not ambiguous
        if ambiguous:
            location_in_text = None
        if (
            named_location
            and _brand_only_request(text, location_in_text)
            and not same_location(session.location_id or "", location_in_text)
        ):
            # «Точка Красоты» без филиала: уточняем одной кнопкой выбора.
            if not session.deferred_request:
                session.deferred_request = text
            return [
                OutgoingMessage(
                    chat_id,
                    SALON_LOCATION_CHOICE_TEXT,
                    keyboards.salon_locations_menu(
                        brand_locations(location_in_text)
                    ),
                )
            ]
        location_id = location_in_text or session.location_id
        if not location_id:
            # Локация не выбрана и не названа — спрашиваем тем же вопросом,
            # что и при создании поста; открытый deferred_request не затираем.
            if not session.deferred_request:
                session.deferred_request = text
            return [
                OutgoingMessage(
                    chat_id,
                    schedule_data.SCHEDULE_LOCATION_QUESTION,
                    keyboards.locations_menu(),
                )
            ]
        branch = schedule_data.branch_for_location(location_id)
        if not branch:
            return [
                OutgoingMessage(
                    chat_id,
                    schedule_data.SCHEDULE_NO_BRANCH_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        day = request_date_from_text(text, today=self._today())
        try:
            data = schedule_data.load_schedule()
        except schedule_data.ScheduleNotConfigured:
            return [
                OutgoingMessage(
                    chat_id,
                    schedule_data.SCHEDULE_NOT_CONNECTED_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        except schedule_data.ScheduleError as exc:
            return [
                OutgoingMessage(
                    chat_id, str(exc), keyboards.after_reply_menu()
                )
            ]
        masters_in_table = sorted({row.master for row in data.rows if row.master})
        master = schedule_data.find_master(text, masters_in_table)
        masters = schedule_data.get_free_windows(
            day,
            branch,
            master=master,
            min_minutes=schedule_data.MIN_VISIBLE_WINDOW_MINUTES,
            data=data,
        )
        if not masters:
            texts = [schedule_data.SCHEDULE_NO_DATA_TEXT]
        elif named_location:
            # Локация названа прямо в вопросе — отвечаем временами начала,
            # с должностями и мастерами (без интервалов).
            texts = start_times_answer(
                day, _location_title(location_id), masters
            )
        else:
            texts = schedule_data.format_schedule_messages(
                day, _location_title(location_id), masters
            )
        if data.from_cache and data.fetched_at is not None:
            note = (
                "Данные из сохранённой копии расписания от "
                f"{schedule_data.format_local_moment(data.fetched_at)}."
            )
            texts[-1] = f"{texts[-1]}\n{note}"
        messages = [OutgoingMessage(chat_id, part) for part in texts]
        messages[-1] = OutgoingMessage(
            chat_id, messages[-1].text, keyboards.after_reply_menu()
        )
        return messages

    def _is_repeated_location_pick(
        self, chat_id: int, session, location_id: str
    ) -> bool:
        """True для повторного нажатия той же локации в том же состоянии.

        Защита от двойного клика по кнопке ``loc:`` (по образцу ``visual:bank``):
        то же нажатие в пределах короткого окна игнорируется (пункт 21а).
        """
        now = time.monotonic()
        previous = self._location_picks.get(chat_id)
        if (
            previous is not None
            and previous[0] == location_id
            and session.location_id == location_id
            and now - previous[1] <= LOCATION_PICK_DEDUP_SECONDS
        ):
            self._location_picks[chat_id] = (location_id, now)
            return True
        self._location_picks[chat_id] = (location_id, now)
        return False

    def _apply_deferred_location(
        self, chat_id: int, session, location_id: str
    ) -> list[OutgoingMessage]:
        """Применяет локацию из короткой фразы и выполняет отложенный запрос.

        Используется и текстом, и голосом: deferred_request не сбрасывается в
        пользу фразы-локации, а выполняется целиком (пункт 19).
        """
        replies: list[OutgoingMessage] = []
        if session.location_id and session.location_id != location_id:
            self._reset_plan_history(session)
        if session.location_id != location_id:
            warning = self._drop_pending_post(chat_id, session)
            if warning:
                replies.append(OutgoingMessage(chat_id, warning))
        session.location_id = location_id
        replies.append(
            OutgoingMessage(
                chat_id, f"Локация: {_location_title(location_id)}."
            )
        )
        deferred = session.deferred_request
        session.deferred_request = None
        if deferred:
            session.awaiting_text = True
            replies.extend(
                _strip_location_header(
                    self._route_text(chat_id, session, deferred)
                )
            )
        else:
            session.awaiting_text = True
        return replies

    def _handle_post_request(self, chat_id: int, session, location_id: str, text: str):
        # Формат из фразы запроса: «сторис» → story, «пост и сторис» → both.
        session.post_format = detect_post_format(text)
        if _free_slots_requested(text):
            # Формат из фразы сохраняется: «сторис свободные окошки» — сторис.
            # Названный в запросе салон переключает локацию сессии, чтобы слоты,
            # контакты и бренд были из одной локации (п.5).
            switched = self._switch_named_location(chat_id, session, text)
            location_id = session.location_id or location_id
            return [
                *switched,
                *self._start_free_slots_post(chat_id, session, location_id, text),
            ]
        request = detect_post_request(text, today=self._today())
        if request.kind == POST_SOURCE_UNSUPPORTED:
            return [
                OutgoingMessage(
                    chat_id, POST_PUB_ID_HINT, keyboards.after_reply_menu()
                )
            ]
        if self._writer_factory is None:
            if self._visual_gate and not session.visual_mode:
                return self._ask_visual_question(
                    chat_id,
                    session,
                    action="post",
                    location_id=location_id,
                    text=text,
                )
            return self._run(
                chat_id,
                lambda: self.assistant.post(location_id, request.idea or text),
                session,
            )
        if request.kind == POST_SOURCE_IDEA:
            if self._visual_gate and not session.visual_mode:
                return self._ask_visual_question(
                    chat_id,
                    session,
                    action="post",
                    location_id=location_id,
                    text=text,
                )
            return self._start_idea_post(
                chat_id, session, location_id, request.idea
            )
        # Запрос по дате: «уже утверждён» проверяется до вопроса о визуале.
        return self._start_plan_post(chat_id, session, location_id, request)

    def _today(self):
        return project_today()

    def _slots_now(self):
        """Момент времени проекта для слотов: дата бота и текущее время МСК.

        В тестах «сегодня» бота фиксируется (``project_today``), поэтому время
        берётся с той же датой: возраст файла не зависит от реальной даты, а
        прошедшее сегодня время отбрасывается по времени проекта.
        """
        day = self._today()
        current = datetime.now(timezone.utc).astimezone(ZoneInfo(PROJECT_TIMEZONE))
        return current.replace(year=day.year, month=day.month, day=day.day)

    def _slots_admin_messages(self, chat_id: int, notes) -> list[OutgoingMessage]:
        """Предупреждения администратору отдельными сообщениями (без деталей)."""
        return [
            OutgoingMessage(chat_id, str(note))
            for note in notes or ()
            if str(note or "").strip()
        ]

    def _confirm_stale_slots(self, chat_id: int, session) -> list[OutgoingMessage]:
        """Явное подтверждение владельца: пост по устаревшему файлу расписания."""
        pending = getattr(session, "pending_stale_slots", None) or {}
        session.pending_stale_slots = None
        location_id = str(pending.get("location_id") or session.location_id or "")
        if not location_id:
            return [OutgoingMessage(chat_id, MENU_TEXT, keyboards.main_menu())]
        return self._start_free_slots_post(
            chat_id,
            session,
            location_id,
            str(pending.get("text") or ""),
            allow_stale=True,
        )

    def _drop_pending_post(self, chat_id: int, session) -> str | None:
        """Сбрасывает неутверждённый черновик и состояние визуала этого чата.

        Возвращает предупреждение «Черновик pub-… не утверждён и сброшен»,
        если черновик был, иначе ``None``.
        """
        warning = None
        draft = session.pending_post
        if draft is not None:
            publication_id = str(getattr(draft, "publication_id", "") or "")
            warning = PENDING_POST_DROPPED_TEXT.format(
                publication_id=publication_id
            )
        session.pending_post = None
        session.pending_story = None
        session.pending_story_id = ""
        session.pending_report_path = None
        session.pending_post_plan = None
        session.pending_post_report = None
        session.pending_post_path = None
        session.post_format = STORY_FORMAT_POST
        session.awaiting_post_confirmation = False
        session.pending_post_idea = None
        session.awaiting_post_idea_confirmation = False
        session.pending_post_supply = False
        session.pending_post_catalog_miss = False
        session.pending_visual_approve = False
        session.awaiting_visual_answer = False
        session.pending_visual_request = None
        session.pending_visual_action = None
        session.pending_visual_location = None
        self._visual_states.clear(chat_id)
        return warning

    def _is_new_post_request(self, text: str) -> bool:
        """Фраза с датой/планом — новый запрос, а не правка черновика."""
        if _post_edit_requested(text):
            return False
        request = detect_post_request(text, today=self._today())
        return request.kind == POST_SOURCE_PLAN

    def _approved_draft(self, session):
        """Черновик последнего утверждённого поста (для визуала к нему).

        ``last_approved`` живёт 24 часа с момента утверждения. Если в сессии
        его нет (например, бот перезапускался), берём последний утверждённый
        черновик этой локации из JSON-файлов публикаций.
        """
        info = getattr(session, "last_approved", None)
        now = datetime.now(timezone.utc)
        if isinstance(info, dict):
            approved_at = _parse_utc_datetime(info.get("approved_at"))
            if approved_at is not None and now - approved_at <= LAST_APPROVED_TTL:
                draft = info.get("draft")
                if draft is not None:
                    return draft
            session.last_approved = None
        fallback = self._latest_approved_draft(session, now)
        if fallback is None:
            return None
        draft, payload = fallback
        approved_at = _parse_utc_datetime(
            payload.get("approved_at") or payload.get("saved_at")
        ) or now
        session.last_approved = {
            "publication_id": str(
                payload.get("publication_id", "") or draft.publication_id
            ),
            "location_id": str(getattr(draft, "location_id", "") or ""),
            "format": str(getattr(draft, "format", "") or ""),
            "visual_description": str(
                getattr(draft, "visual_description", "") or ""
            ),
            "approved_at": approved_at.isoformat(),
            "draft": draft,
        }
        return draft

    def _latest_approved_draft(self, session, now: datetime):
        """Последняя утверждённая публикация из листа 12 и JSON черновиков."""
        location_id = str(getattr(session, "location_id", "") or "").strip()
        allowed_ids: set[str] = set()
        if self._writer_factory is not None:
            try:
                rows = list(self._writer_factory().read_plans())
            except Exception:
                logger.warning(
                    "Не удалось прочитать лист плана: утверждённые не найдены.",
                    exc_info=True,
                )
                rows = []
            for row in rows:
                if str(row.get("status", "")).strip().lower() != POST_STATUS_APPROVED:
                    continue
                row_location = str(row.get("location_id", "")).strip()
                if location_id and not same_location(row_location, location_id):
                    continue
                publication_id = str(row.get("publication_id", "")).strip()
                if publication_id:
                    allowed_ids.add(publication_id)
        directory = Path(POST_DRAFTS_DIR)
        if not directory.is_dir():
            return None
        latest = None
        latest_at: datetime | None = None
        for path in directory.glob("*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                logger.warning(
                    "Черновик %s не прочитан как JSON.", path.name, exc_info=True
                )
                continue
            if not isinstance(payload, dict):
                continue
            publication_id = str(payload.get("publication_id", "")).strip()
            status = str(payload.get("status", "")).strip().lower()
            if publication_id not in allowed_ids and status != POST_STATUS_APPROVED:
                continue
            if (
                location_id
                and not same_location(
                    str(payload.get("location_id", "")).strip(), location_id
                )
            ):
                continue
            approved_at = _parse_utc_datetime(
                payload.get("approved_at") or payload.get("saved_at")
            )
            if approved_at is None or now - approved_at > LAST_APPROVED_TTL:
                continue
            if latest_at is not None and approved_at <= latest_at:
                continue
            try:
                draft = load_post_draft(path)
            except Exception:
                logger.warning(
                    "Черновик %s не загружен.", path.name, exc_info=True
                )
                continue
            latest = (draft, payload)
            latest_at = approved_at
        return latest

    def _remember_approved_row(self, session, row: dict) -> None:
        """Запоминает утверждённую строку плана для визуала к её публикации."""
        publication_id = str(row.get("publication_id", "") or "").strip()
        if not publication_id:
            return
        try:
            draft = load_post_draft(Path(POST_DRAFTS_DIR) / f"{publication_id}.json")
        except Exception:
            logger.warning(
                "Утверждённый черновик %s не найден.", publication_id, exc_info=True
            )
            return
        session.last_approved = {
            "publication_id": publication_id,
            "location_id": str(getattr(draft, "location_id", "") or ""),
            "format": str(getattr(draft, "format", "") or ""),
            "visual_description": str(
                getattr(draft, "visual_description", "") or ""
            ),
            "approved_at": datetime.now(timezone.utc)
            .replace(microsecond=0)
            .isoformat(),
            "draft": draft,
        }

    def _ask_visual_question(
        self, chat_id: int, session, *, action: str, location_id: str, text: str
    ) -> list[OutgoingMessage]:
        """Обязательный вопрос о визуале; не входит в лимит уточняющих вопросов."""
        session.pending_visual_action = action
        session.pending_visual_request = text
        session.pending_visual_location = location_id
        session.awaiting_visual_answer = True
        session.awaiting_text = True
        self._visual_states.set(
            chat_id,
            VisualPending(
                action=action,
                stage=VISUAL_STAGE_QUESTION,
                location_id=location_id or "",
                request_text=text or "",
                created_at=self._visual_states.now(),
            ),
        )
        return [
            OutgoingMessage(
                chat_id,
                f"{VISUAL_QUESTION_TEXT}\n{VISUAL_QUESTION_HINT}",
                keyboards.visual_choice(fallback=action == "free_slots"),
            )
        ]

    def _resolve_visual_choice(
        self, chat_id: int, session, choice: str
    ) -> list[OutgoingMessage]:
        """Запоминает выбор визуала и продолжает прерванное действие."""
        # choice == "generate" (кнопка «Сгенерировать картинку» на вопросе о
        # макетах) тоже просто запоминается: генерацию выполнит _apply_visual.
        session.visual_mode = choice
        session.awaiting_visual_answer = False
        session.awaiting_visual_change_confirm = False
        session.awaiting_text = False
        session.visual_template_found = False
        session.visual_generated = False
        pending = self._visual_states.take(chat_id)
        action = (
            (pending.action if pending is not None else None)
            or session.pending_visual_action
            or "post"
        )
        text = (
            (pending.request_text if pending is not None else None)
            or session.pending_visual_request
            or ""
        )
        location_id = (
            (pending.location_id if pending is not None else None)
            or session.pending_visual_location
            or session.location_id
            or ""
        )
        session.pending_visual_action = None
        session.pending_visual_request = None
        session.pending_visual_location = None
        if action == "free_slots":
            return self._start_free_slots_post(chat_id, session, location_id, text)
        if action == "draft":
            return self._dispatch(chat_id, "draft", location_id, text)
        if action == "story":
            return self._apply_story_visual(chat_id, session, choice)
        if action == VISUAL_ACTION_CURRENT:
            return self._apply_visual_to_current_draft(chat_id, session, choice)
        if action == VISUAL_ACTION_APPROVED:
            return self._apply_visual_to_approved_draft(chat_id, session, choice)
        return self._handle_post_request(chat_id, session, location_id, text)

    def _handle_visual_request(
        self, chat_id: int, session, text: str
    ) -> list[OutgoingMessage]:
        """«Сделай визуал к этому посту» — визуал к черновику или утверждённому посту."""
        draft = session.pending_post
        action = VISUAL_ACTION_CURRENT
        if draft is None:
            draft = self._approved_draft(session)
            action = VISUAL_ACTION_APPROVED
        if draft is None:
            session.pending_visual_approve = False
            return [
                OutgoingMessage(
                    chat_id, VISUAL_NEEDS_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        # «Утверждаю, нужно сформировать визуал»: сначала визуал, потом утверждение.
        session.pending_visual_approve = (
            action == VISUAL_ACTION_CURRENT and _post_confirmed_in_text(text)
        )
        if _parse_visual_answer(text) == "generate":
            return self._generate_visual_for_pending_post(chat_id, session)
        if _draft_visual_attached(draft):
            # Визуал для этого поста уже выбран — спрашиваем, менять ли его
            # (пункт 18), вместо повторного вопроса о макетах.
            session.pending_visual_approve = False
            session.awaiting_visual_change_confirm = True
            return [
                OutgoingMessage(
                    chat_id,
                    VISUAL_ALREADY_CHOSEN_QUESTION.format(
                        label=_visual_label(draft)
                    ),
                    keyboards.visual_confirm_change(),
                )
            ]
        location_id = str(
            getattr(draft, "location_id", "") or session.location_id or ""
        )
        return self._ask_visual_question(
            chat_id,
            session,
            action=action,
            location_id=location_id,
            text=text,
        )

    def _apply_visual_to_current_draft(
        self, chat_id: int, session, choice: str
    ) -> list[OutgoingMessage]:
        """Применяет выбранный визуал к текущему черновику без новой генерации."""
        draft = session.pending_post
        if draft is None:
            session.pending_visual_approve = False
            return [
                OutgoingMessage(
                    chat_id, VISUAL_NEEDS_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        outcome = self._apply_visual(chat_id, draft, session)
        updated = outcome.draft
        try:
            save_post_draft(updated)
        except Exception:
            logger.warning("Черновик после визуала не сохранён.", exc_info=True)
        session.pending_post = updated
        self._remember_draft_visual_state(chat_id, updated, session)
        replies: list[OutgoingMessage] = []
        for index, (message_text, markup) in enumerate(outcome.extra_messages):
            replies.append(
                OutgoingMessage(
                    chat_id,
                    message_text,
                    markup,
                    photo_paths=outcome.photo_paths if index == 0 else (),
                )
            )
        if not replies:
            replies.append(
                OutgoingMessage(
                    chat_id, VISUAL_STATE_SAVED_TEXT, keyboards.after_reply_menu()
                )
            )
        # Визуал выбран — теперь утверждаем черновик.
        if session.pending_visual_approve and _draft_visual_applied(updated):
            session.pending_visual_approve = False
            replies.extend(self._approve_pending_post(chat_id, session))
        return replies

    def _apply_visual_to_approved_draft(
        self, chat_id: int, session, choice: str
    ) -> list[OutgoingMessage]:
        """Визуал к последнему утверждённому посту.

        В JSON черновика меняются только ``visual_source`` и ``visual_paths``;
        лист 11 и схема публикации не меняются.
        """
        draft = self._approved_draft(session)
        if draft is None:
            return [
                OutgoingMessage(
                    chat_id, VISUAL_NEEDS_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        outcome = self._apply_visual(chat_id, draft, session)
        updated = outcome.draft
        self._save_approved_draft_visual(session, updated)
        self._remember_draft_visual_state(chat_id, updated, session)
        # Визуал применён к утверждённому посту — цель «визуал к посту» закрыта.
        session.last_approved = None
        replies: list[OutgoingMessage] = []
        for index, (message_text, markup) in enumerate(outcome.extra_messages):
            replies.append(
                OutgoingMessage(
                    chat_id,
                    message_text,
                    markup,
                    photo_paths=outcome.photo_paths if index == 0 else (),
                )
            )
        if not replies:
            replies.append(
                OutgoingMessage(
                    chat_id, VISUAL_STATE_SAVED_TEXT, keyboards.after_reply_menu()
                )
            )
        return replies

    @staticmethod
    def _save_approved_draft_visual(session, updated) -> None:
        """Пишет visual_source/visual_paths в JSON черновика утверждённого поста."""
        info = session.last_approved
        if isinstance(info, dict):
            session.last_approved = {
                **info,
                "draft": updated,
                "visual_source": str(getattr(updated, "visual_source", "") or ""),
                "visual_paths": list(getattr(updated, "visual_paths", ()) or ()),
            }
        try:
            save_post_draft(updated)
        except Exception:
            logger.warning(
                "Визуал утверждённого поста не сохранён.", exc_info=True
            )

    # --- состояние визуала: кнопки, истечение, привязка к черновику -------

    def _visual_expired(self, chat_id: int, session) -> list[OutgoingMessage]:
        # Сообщение при истёкшей сессии визуала + кнопка «Начать заново».
        self._visual_states.clear(chat_id)
        session.awaiting_visual_answer = False
        return [
            OutgoingMessage(
                chat_id,
                VISUAL_EXPIRED_TEXT,
                keyboards.visual_restart(),
            )
        ]

    def _remember_draft_visual_state(
        self, chat_id: int, draft, session=None
    ) -> None:
        # Привязывает активный шаг визуала к черновику (pub_id + продление).
        pending = self._visual_states.get(chat_id)
        if pending is None and session is None:
            return
        action = (
            pending.action if pending is not None else None
        ) or getattr(session, "pending_visual_action", None) or "post"
        location_id = (
            (pending.location_id if pending is not None else "")
            or str(getattr(draft, "location_id", "") or "")
        )
        request_text = (
            (pending.request_text if pending is not None else "")
            or getattr(session, "pending_visual_request", None)
            or ""
        )
        self._visual_states.set(
            chat_id,
            VisualPending(
                action=action,
                stage=VISUAL_STAGE_DRAFT,
                location_id=location_id,
                request_text=request_text,
                publication_id=str(draft.publication_id or ""),
                created_at=self._visual_states.now(),
            ),
        )

    def _handle_visual_callback(
        self, chat_id: int, session, data: str
    ) -> list[OutgoingMessage]:
        # Единый обработчик всех кнопок визуала (реестр actions.py).
        action = visual_actions_registry.visual_action(data)
        if action is None:
            return [
                OutgoingMessage(
                    chat_id, "Неизвестная команда.", keyboards.main_menu()
                )
            ]
        pending = self._visual_states.get(chat_id)
        if action == "restart":
            self._visual_states.clear(chat_id)
            session.reset()
            return [
                OutgoingMessage(
                    chat_id,
                    "Хорошо, начнём заново. Выберите режим:",
                    keyboards.main_menu(),
                )
            ]
        expired = pending is not None and self._visual_states.is_expired(pending)
        if action == "style":
            # «Стиль» у карточки окошек: ждём одну фразу с пожеланием.
            return self._ask_visual_style(chat_id, session)
        if action in {"plain", "none", "bank_only"}:
            # Варианты, когда генерация картинок недоступна.
            if (
                action == "plain"
                and pending is not None
                and pending.stage == VISUAL_STAGE_QUESTION
                and not expired
            ):
                # «Карточка без фото» на вопросе о макетах — выбор визуала.
                return self._resolve_visual_choice(chat_id, session, "plain")
            return self._handle_visual_fallback(chat_id, session, action)
        if expired and action in {"own", "bank", "brief"}:
            return self._visual_expired(chat_id, session)
        if action in {"own", "bank", "brief"}:
            if pending is not None and pending.stage != VISUAL_STAGE_QUESTION:
                target = session.pending_post or self._approved_draft(session)
                if (
                    target is not None
                    and _draft_visual_applied(target)
                    and (
                        not pending.publication_id
                        or pending.publication_id == str(target.publication_id)
                    )
                ):
                    # Визуал для этого поста уже выбран: сообщаем, состояние не сбрасываем.
                    return [
                        OutgoingMessage(
                            chat_id,
                            VISUAL_ALREADY_CHOSEN_TEXT,
                            keyboards.after_reply_menu(),
                        )
                    ]
            if pending is None or pending.stage != VISUAL_STAGE_QUESTION:
                return [
                    OutgoingMessage(
                        chat_id, VISUAL_INACTIVE_TEXT, keyboards.main_menu()
                    )
                ]
            return self._resolve_visual_choice(chat_id, session, action)
        if action in {"change", "keep"}:
            # Ответ на «Визуал уже выбран. Изменить?» (пункт 18).
            return self._resolve_visual_change_confirm(chat_id, session, action)
        if action == "generate" and (
            pending is not None
            and pending.stage == VISUAL_STAGE_QUESTION
            and not self._visual_states.is_expired(pending)
        ):
            # Кнопка «Сгенерировать картинку» на вопросе о макетах (пункт 33).
            return self._resolve_visual_choice(chat_id, session, "generate")
        # «Сгенерировать картинку» и «Другая картинка» вызывают реальную
        # генерацию (content/visuals.generate_image). Маршрут не зависит от
        # снимка состояния визуала: после TTL, перезапуска процесса или смены
        # черновика кнопка всё равно генерирует картинку к текущему черновику,
        # а ошибка генерации показывается текстом (пункт 22).
        if session.pending_post is None and self._approved_draft(session) is None:
            return [
                OutgoingMessage(
                    chat_id, VISUAL_NO_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        return self._generate_visual_for_pending_post(
            chat_id, session, regenerate=(action == "another")
        )

    def _resolve_visual_change_confirm(
        self, chat_id: int, session, action: str
    ) -> list[OutgoingMessage]:
        """«Изменить» — заново открыть вопрос о макетах; «Оставить» — без правок."""
        session.awaiting_visual_change_confirm = False
        if action == "keep":
            return [
                OutgoingMessage(
                    chat_id, VISUAL_KEPT_TEXT, keyboards.after_reply_menu()
                )
            ]
        draft = session.pending_post
        visual_action = VISUAL_ACTION_CURRENT
        if draft is None:
            draft = self._approved_draft(session)
            visual_action = VISUAL_ACTION_APPROVED
        if draft is None:
            session.pending_visual_approve = False
            return [
                OutgoingMessage(
                    chat_id, VISUAL_NEEDS_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        session.visual_mode = None
        session.pending_visual_approve = False
        location_id = str(
            getattr(draft, "location_id", "") or session.location_id or ""
        )
        pending = self._visual_states.get(chat_id)
        request_text = (
            (pending.request_text if pending is not None else "")
            or session.pending_visual_request
            or ""
        )
        return self._ask_visual_question(
            chat_id,
            session,
            action=visual_action,
            location_id=location_id,
            text=request_text,
        )

    def _find_visual_template(self, draft) -> MediaResolution:
        """Ищет шаблон в медиабанке по локации, теме и формату черновика."""
        formats: list[str | None] = [draft.format]
        needs_story_format = (
            str(draft.format or "").strip() == FREE_SLOTS_FORMAT
            or getattr(draft, "post_format", "post")
            in {STORY_FORMAT_STORY, STORY_FORMAT_BOTH}
        )
        if needs_story_format and "Сторис-серия" not in formats:
            formats.append("Сторис-серия")
        if self._media_resolver_factory is not None:
            try:
                resolver = self._media_resolver_factory()
            except Exception:
                logger.warning("Фабрика медиабанка упала.", exc_info=True)
                resolver = None
            if resolver is None:
                return MediaResolution(warnings=("Медиабанк недоступен.",))
            last = MediaResolution(warnings=("Медиабанк недоступен.",))
            for format_name in formats:
                try:
                    resolution = resolver.resolve(
                        draft.location_id,
                        topic=draft.topic,
                        format_name=format_name or "",
                        limit=5,
                        download=True,
                    )
                except Exception as exc:  # ошибки Диска — только предупреждение
                    return MediaResolution(
                        warnings=(f"Медиабанк недоступен: {exc}",)
                    )
                last = resolution
                if resolution.entries or resolution.files:
                    return resolution
            return last
        last = MediaResolution()
        for format_name in formats:
            resolution = find_media_template(draft, format_name=format_name)
            last = resolution
            if resolution.entries or resolution.files:
                return resolution
        return last

    def _remember_visual_originals(self, session, paths) -> None:
        """Запоминает исходные картинки до брендирования (фон сторис)."""
        if session is None:
            return
        originals: list[str] = []
        for item in paths or ():
            value = str(item or "").strip()
            if value and value not in originals:
                originals.append(value)
        session.visual_original_paths = originals

    def _apply_visual(self, chat_id: int, draft, session) -> VisualOutcome:
        """Применяет визуал: сначала медиабанк, генерация — по согласию."""
        if _is_slots_background(draft):
            slots_outcome = self._apply_slots_visual(chat_id, draft, session)
            if slots_outcome is not None:
                return slots_outcome
        mode = session.visual_mode
        if hasattr(session, "visual_template_branded"):
            session.visual_template_branded = False
        if not mode:
            return VisualOutcome(draft=draft)
        if mode == "own":
            saved = tuple(
                str(item) for item in (getattr(session, "user_visual_paths", None) or ())
            )
            # Оригиналы остаются фоном сторис; для фото-карточки берём копию с брендом.
            self._remember_visual_originals(session, saved)
            card_paths: list[str] = []
            brand_methods: list[str] = []
            for path in saved:
                _draft_path, card_path, method = self._branded_visual(path, draft)
                card_paths.append(card_path)
                if method:
                    brand_methods.append(method)
            return VisualOutcome(
                draft=replace(draft, visual_source=SOURCE_USER, visual_paths=saved),
                photo_paths=tuple(card_paths),
                brand_applied=brand_methods[0] if brand_methods else "",
                extra_messages=((VISUAL_OWN_TEXT, None),),
            )
        if mode == "brief":
            return VisualOutcome(
                draft=replace(draft, visual_source=SOURCE_BRIEF, visual_paths=()),
                extra_messages=((VISUAL_BRIEF_TEXT, None),),
            )
        if mode == "generate":
            # Явный выбор «Сгенерировать картинку»: генерация сразу, до поиска
            # шаблона в медиабанке (пункт 33).
            return self._generated_visual_outcome(chat_id, draft, session)
        if mode == "plain":
            # «Карточка без фото»: фирменный фон Pillow и логотип бренда.
            return self._plain_visual(chat_id, draft, session)
        resolution = self._find_visual_template(draft)
        if resolution.files:
            already_branded = template_is_branded(
                *[item.name for item in resolution.files],
                *[entry.entry_id for entry in resolution.entries],
                *[entry.topic for entry in resolution.entries],
                *[entry.rubric for entry in resolution.entries],
                *[entry.caption for entry in resolution.entries],
            )
            draft_paths: list[str] = []
            card_paths: list[str] = []
            brand_methods: list[str] = []
            originals: list[str] = []
            for item in resolution.files:
                if not item.local_path:
                    continue
                source_path = str(item.local_path)
                originals.append(source_path)
                if already_branded:
                    draft_paths.append(source_path)
                    card_paths.append(source_path)
                    continue
                draft_path, card_path, method = self._branded_visual(
                    source_path, draft
                )
                draft_paths.append(draft_path)
                card_paths.append(card_path)
                if method:
                    brand_methods.append(method)
            paths = tuple(draft_paths)
            session.visual_template_found = True
            session.visual_template_branded = bool(already_branded)
            self._remember_visual_originals(session, originals)
            if paths:
                message = VISUAL_TEMPLATE_FOUND_TEXT.format(count=len(paths))
            else:
                message = VISUAL_TEMPLATE_FOUND_NO_FILE_TEXT.format(
                    rows=len(resolution.entries)
                )
            return VisualOutcome(
                draft=replace(
                    draft, visual_source=SOURCE_DRIVE, visual_paths=paths
                ),
                photo_paths=tuple(card_paths),
                brand_applied=brand_methods[0] if brand_methods else "",
                extra_messages=((message, None),),
            )
        session.visual_template_found = False
        message = VISUAL_TEMPLATE_NONE_TEXT
        if resolution.warnings:
            message = f"{message} ({resolution.warnings[0]})"
        self._remember_draft_visual_state(chat_id, draft, session)
        return VisualOutcome(
            draft=replace(draft, visual_source=SOURCE_NONE, visual_paths=()),
            extra_messages=(
                (
                    message,
                    keyboards.visual_actions(has_image=session.visual_generated),
                ),
            ),
        )

    # --- карточка «Свободные окошки»: единый путь (запуск 12В) ------------

    def _slots_card_mode(self, session) -> str:
        """Режим карточки: явный выбор визуала важнее настройки SLOTS_CARD_MODE."""
        visual_mode = str(getattr(session, "visual_mode", "") or "")
        if visual_mode == "plain":
            return SLOTS_MODE_PLAIN
        if visual_mode == "bank":
            # Явно выбранный макет из медиабанка — фон с панелью (режим 12А).
            return SLOTS_MODE_PHOTO
        return resolve_slots_card_mode(SLOTS_CARD_MODE)

    def _slots_sections(self, session):
        """Секции окон последнего черновика: даты поста или снимок ``slots_context``.

        Отступ ``SLOTS_LEAD_MINUTES`` (запуск 12Б-6) считается от момента
        данных (``fetched_at``), как и в тексте поста, поэтому времена карточки
        остаются подмножеством текста.
        """
        days = tuple(getattr(session, "slots_days", ()) or ())
        close_minutes = getattr(session, "slots_close_minutes", None)
        if days:
            try:
                return date_sections(
                    days,
                    today=self._today(),
                    close_minutes=close_minutes,
                )
            except Exception:  # noqa: BLE001 — без секций карточку не рисуем
                logger.warning(
                    "Секции «Свободных окошек» недоступны.", exc_info=True
                )
                return ()
        context = getattr(session, "slots_context", None)
        if not context:
            return ()
        try:
            slots, tomorrow_slots, target = context
        except (TypeError, ValueError):
            return ()
        try:
            return slots_sections(
                slots,
                tomorrow_slots=tomorrow_slots,
                today=target,
                close_minutes=close_minutes,
            )
        except Exception:  # noqa: BLE001 — без секций карточку не рисуем
            logger.warning("Секции «Свободных окошек» недоступны.", exc_info=True)
            return ()

    def _slots_image_generator(self, draft):
        """Генератор картинки для карточки: ``callable(prompt | None)``.

        Подменённый в тестах генератор вызывается по прежней подписи
        ``(draft, crop_story=True)`` — без аргумента ``prompt``.
        """
        generator = self._image_generator_factory or generate_image
        takes_prompt = _callable_takes_prompt(generator)

        def call(prompt):
            if prompt is not None and takes_prompt:
                return generator(draft, crop_story=True, prompt=prompt)
            return generator(draft, crop_story=True)

        return call

    def _slots_prepared_at(self, session):
        """Момент подготовки окон: единая точка времени проекта (fetched_at).

        Он же даёт «По данным на ЧЧ:ММ» в тексте поста и «Свободные окна
        сформированы на ЧЧ:ММ МСК» на карточке — значения не расходятся.
        """
        context = getattr(session, "slots_context", None)
        if not context:
            return None
        try:
            slots = context[0]
        except (TypeError, IndexError, KeyError):
            return None
        return getattr(slots, "fetched_at", None)

    def _slots_card_build(
        self,
        draft,
        session,
        *,
        source=None,
        mode: str | None = None,
        brand_source: bool = False,
    ) -> SlotsCardBuild | None:
        """Единственная точка построения карточки: ai, plain или photo.

        Ошибки генерации не скрываются: вызывающий код показывает понятное
        сообщение (как при обычной генерации картинки).
        """
        sections = self._slots_sections(session)
        if not sections:
            return None
        resolved = mode or self._slots_card_mode(session)
        verifier = self._slots_card_verifier or verify_slots_card
        # Контакты — из профиля локации: если в сессии их нет (перезапуск,
        # повторная отрисовка), карточка берёт их сама по location_id.
        contacts = tuple(getattr(session, "slots_contacts", ()) or ()) or None
        return build_slots_card(
            draft,
            sections,
            mode=resolved,
            source=source,
            generator=self._slots_image_generator(draft),
            verifier=verifier,
            visual_wish=str(getattr(draft, "visual_wish", "") or ""),
            location_id=str(getattr(draft, "location_id", "") or ""),
            brand_source=brand_source,
            contacts_lines=contacts,
            max_retries=SLOTS_AI_MAX_RETRIES,
            on_unverified=SLOTS_AI_ON_UNVERIFIED,
            prepared_at=self._slots_prepared_at(session),
        )

    def _slots_generated_outcome(self, chat_id: int, draft, session) -> VisualOutcome:
        """Карточка по «Сгенерировать картинку» / «Другая картинка».

        Режим photo сохраняет поведение 12А (фон, проверка текста, панель бота);
        ai рисует карточку моделью и добавляет только бренд; plain рисует Pillow.
        """
        mode = self._slots_card_mode(session)
        if mode == SLOTS_MODE_PHOTO:
            generator = self._image_generator_factory or generate_image
            try:
                result, bg_warning = self._generate_image_checked(draft, generator)
            except Exception as exc:  # noqa: BLE001 — ошибка показывается текстом
                message, markup = self._generation_failed(exc)
                return VisualOutcome(
                    draft=replace(draft, visual_source=SOURCE_NONE, visual_paths=()),
                    extra_messages=((message, markup),),
                )
            path = str(result.path)
            try:
                build = self._slots_card_build(
                    draft,
                    session,
                    source=path,
                    mode=SLOTS_MODE_PHOTO,
                    brand_source=True,
                )
            except Exception:  # noqa: BLE001 — остаётся фон без панели
                logger.warning(
                    "Панель «Свободных окошек» не наложена.", exc_info=True
                )
                build = None
            card_path = str(build.path) if build is not None else path
            session.visual_generated = True
            self._remember_visual_originals(session, (path,))
            text = _with_bg_warning(
                VISUAL_GENERATED_TEXT.format(
                    name=Path(card_path).name,
                    model=getattr(result, "model", ""),
                    size=getattr(result, "size", ""),
                ),
                bg_warning,
            )
            extra_photo = [
                (
                    text,
                    keyboards.visual_actions(has_image=True, allow_style=True),
                )
            ]
            if build is not None:
                for warning in build.admin_warnings:
                    extra_photo.append(
                        (
                            warning,
                            keyboards.visual_actions(has_image=True, allow_style=True),
                        )
                    )
            return VisualOutcome(
                draft=with_story_links(
                    replace(
                        draft, visual_source=SOURCE_GENERATED, visual_paths=(path,)
                    ),
                    build,
                ),
                photo_paths=(card_path,),
                brand_applied=build.brand_applied if build is not None else "",
                extra_messages=tuple(extra_photo),
            )
        try:
            build = self._slots_card_build(draft, session, mode=mode)
        except Exception as exc:  # noqa: BLE001 — как при обычной генерации
            message, markup = self._generation_failed(exc)
            return VisualOutcome(
                draft=replace(draft, visual_source=SOURCE_NONE, visual_paths=()),
                extra_messages=((message, markup),),
            )
        if build is None:
            # Карточку собрать не удалось — точная карточка Pillow вместо фона.
            return self._plain_visual(chat_id, draft, session)
        session.visual_generated = True
        self._remember_visual_originals(
            session, (str(build.source or build.path),)
        )
        if build.mode == SLOTS_MODE_PLAIN:
            visual_source = SOURCE_PLAIN
            text = VISUAL_PLAIN_TEXT
        else:
            visual_source = SOURCE_GENERATED
            text = VISUAL_GENERATED_TEXT.format(
                name=Path(str(build.path)).name,
                model=IMAGE_MODEL,
                size=size_for_format(FREE_SLOTS_FORMAT),
            )
        messages: list[tuple[str, dict | None]] = [
            (text, keyboards.visual_actions(has_image=True, allow_style=True))
        ]
        if build.warning:
            messages.append(
                (
                    build.warning,
                    keyboards.visual_actions(has_image=True, allow_style=True),
                )
            )
        for warning in build.admin_warnings:
            messages.append(
                (
                    warning,
                    keyboards.visual_actions(has_image=True, allow_style=True),
                )
            )
        return VisualOutcome(
            draft=with_story_links(
                replace(
                    draft,
                    visual_source=visual_source,
                    visual_paths=(str(build.path),),
                ),
                build,
            ),
            photo_paths=(str(build.path),),
            brand_applied=build.brand_applied,
            extra_messages=tuple(messages),
        )

    def _slots_bank_outcome(self, chat_id: int, draft, session) -> VisualOutcome:
        """Макет из медиабанка: бренд и панель со слотами (режим photo)."""
        resolution = self._find_visual_template(draft)
        if not resolution.files:
            session.visual_template_found = False
            message = VISUAL_TEMPLATE_NONE_TEXT
            if resolution.warnings:
                message = f"{message} ({resolution.warnings[0]})"
            self._remember_draft_visual_state(chat_id, draft, session)
            return VisualOutcome(
                draft=replace(draft, visual_source=SOURCE_NONE, visual_paths=()),
                extra_messages=(
                    (
                        message,
                        keyboards.visual_actions(
                            has_image=session.visual_generated, allow_style=True
                        ),
                    ),
                ),
            )
        already_branded = template_is_branded(
            *[item.name for item in resolution.files],
            *[entry.entry_id for entry in resolution.entries],
            *[entry.topic for entry in resolution.entries],
            *[entry.rubric for entry in resolution.entries],
            *[entry.caption for entry in resolution.entries],
        )
        draft_paths: list[str] = []
        brand_methods: list[str] = []
        originals: list[str] = []
        card_source = ""
        for item in resolution.files:
            if not item.local_path:
                continue
            source_path = str(item.local_path)
            originals.append(source_path)
            if already_branded:
                draft_paths.append(source_path)
                card_source = card_source or source_path
                continue
            draft_path, card_path, method = self._branded_visual(source_path, draft)
            draft_paths.append(draft_path)
            card_source = card_source or card_path
            if method:
                brand_methods.append(method)
        try:
            build = (
                self._slots_card_build(
                    draft, session, source=card_source, mode=SLOTS_MODE_PHOTO
                )
                if card_source
                else None
            )
        except Exception:  # noqa: BLE001 — макет остаётся без панели
            logger.warning(
                "Панель «Свободных окошек» не наложена на макет.", exc_info=True
            )
            build = None
        card_paths = (str(build.path),) if build is not None else tuple(draft_paths)
        session.visual_template_found = True
        session.visual_template_branded = bool(already_branded)
        self._remember_visual_originals(session, originals)
        if draft_paths:
            message = VISUAL_TEMPLATE_FOUND_TEXT.format(count=len(draft_paths))
        else:
            message = VISUAL_TEMPLATE_FOUND_NO_FILE_TEXT.format(
                rows=len(resolution.entries)
            )
        bank_messages: list[tuple[str, dict | None]] = [
            (
                message,
                keyboards.visual_actions(has_image=True, allow_style=True),
            )
        ]
        if build is not None:
            for warning in build.admin_warnings:
                bank_messages.append(
                    (
                        warning,
                        keyboards.visual_actions(has_image=True, allow_style=True),
                    )
                )
        return VisualOutcome(
            draft=with_story_links(
                replace(
                    draft,
                    visual_source=SOURCE_DRIVE,
                    visual_paths=tuple(draft_paths),
                ),
                build,
            ),
            photo_paths=card_paths,
            brand_applied=brand_methods[0] if brand_methods else "",
            extra_messages=tuple(bank_messages),
        )

    def _apply_slots_visual(self, chat_id: int, draft, session):
        """Визуал окошек по выбранному варианту; ``None`` — общая ветка."""
        mode = str(getattr(session, "visual_mode", "") or "")
        if mode == "plain":
            return self._plain_visual(chat_id, draft, session)
        if mode == "generate":
            return self._slots_generated_outcome(chat_id, draft, session)
        if mode == "bank":
            return self._slots_bank_outcome(chat_id, draft, session)
        return None

    def _free_slots_card(
        self,
        source: str,
        draft,
        slots,
        tomorrow_slots,
        target,
    ) -> str:
        """Карточка «Свободных окошек» на копии картинки; при ошибке — ``""``.

        Текст карточки — те же времена начала и группы должностей, что в тексте
        поста; область бренда зарезервирована. Копия уже брендирована в
        ``_branded_visual`` для форматов post/both, второй бренд не кладём.
        """
        try:
            from ..content.slots_card import render_slots_card

            sections = slots_sections(
                slots, tomorrow_slots=tomorrow_slots, today=target
            )
            if not sections:
                return ""
            card = render_slots_card(
                source,
                sections,
                location_id=getattr(draft, "location_id", "") or "",
                brand=False,
            )
            return str(card.path)
        except Exception:  # noqa: BLE001 — без карточки остаётся исходная картинка
            logger.warning(
                "Не удалось собрать карточку «Свободных окошек».", exc_info=True
            )
            return ""

    def _branded_visual(self, path: str, draft) -> tuple[str, str, str]:
        """Пути визуала после брендирования: (черновик, фото-карточка, способ).

        Сторис получает бренд при отрисовке (верхняя безопасная зона), поэтому
        фон не брендируется. Для «пост и сторис» брендируется только копия для
        фото-карточки: фон сторис остаётся без второго логотипа.
        """
        post_format = normalize_post_format(getattr(draft, "post_format", "post"))
        if post_format == STORY_FORMAT_STORY:
            return path, path, ""
        branded = apply_brand(path, getattr(draft, "location_id", ""))
        if branded is None:
            return path, path, ""
        branded_path = str(branded.path)
        if post_format == STORY_FORMAT_BOTH:
            return path, branded_path, branded.method
        return branded_path, branded_path, branded.method

    def _generated_visual_outcome(
        self, chat_id: int, draft, session
    ) -> VisualOutcome:
        """Генерирует картинку по явному выбору «Сгенерировать картинку»."""
        if _is_slots_background(draft):
            # Окошки: карточка строится единой функцией (ai/plain/photo).
            return self._slots_generated_outcome(chat_id, draft, session)
        session.visual_template_found = False
        generator = self._image_generator_factory or generate_image
        try:
            result, bg_warning = self._generate_image_checked(draft, generator)
        except Exception as exc:
            message, markup = self._generation_failed(exc)
            return VisualOutcome(
                draft=replace(draft, visual_source=SOURCE_NONE, visual_paths=()),
                extra_messages=((message, markup),),
            )
        path = str(result.path)
        draft_path, card_path, brand_applied = self._branded_visual(path, draft)
        session.visual_generated = True
        self._remember_visual_originals(session, (path,))
        text = _with_bg_warning(
            VISUAL_GENERATED_TEXT.format(
                name=Path(card_path).name,
                model=getattr(result, "model", ""),
                size=getattr(result, "size", ""),
            ),
            bg_warning,
        )
        return VisualOutcome(
            draft=replace(
                draft, visual_source=SOURCE_GENERATED, visual_paths=(draft_path,)
            ),
            photo_paths=(card_path,),
            brand_applied=brand_applied,
            extra_messages=(
                (
                    text,
                    keyboards.visual_actions(has_image=True),
                ),
            ),
        )

    def _generate_image_checked(self, draft, generator):
        """Генерация картинки; для фонов окошек — проверка на текст и повтор.

        Возвращает ``(результат, предупреждение)``. Панель со временами и
        логотип бот накладывает сам, поэтому нарисованный моделью текст даёт
        дубль и накладку: такой фон перегенерируется не более
        ``SLOTS_BG_MAX_RETRIES`` раз. Если текст остался или проверить не
        удалось, генерация продолжается как обычно (запуск 12А).
        """
        result = generator(draft, crop_story=True)
        if not _is_slots_background(draft) or not SLOTS_BG_TEXT_CHECK:
            return result, ""
        checker = self._slots_bg_text_checker or background_has_text
        verdict = _safe_background_verdict(checker, getattr(result, "path", ""))
        attempts = 0
        retries = max(0, int(SLOTS_BG_MAX_RETRIES))
        while verdict is True and attempts < retries:
            attempts += 1
            try:
                result = generator(draft, crop_story=True)
            except Exception:  # noqa: BLE001 — повтор не должен ломать сценарий
                logger.warning(
                    "Повторная генерация фона «Свободных окошек» не удалась.",
                    exc_info=True,
                )
                break
            verdict = _safe_background_verdict(checker, getattr(result, "path", ""))
        if verdict is True:
            return result, SLOTS_BG_TEXT_WARNING
        return result, ""

    def _generate_visual_for_pending_post(
        self, chat_id: int, session, *, regenerate: bool = False
    ) -> list[OutgoingMessage]:
        """Генерирует картинку к черновику только по согласию (кнопкой)."""
        draft = session.pending_post
        approved = False
        if draft is None:
            draft = self._approved_draft(session)
            approved = draft is not None
        if draft is None:
            return [
                OutgoingMessage(
                    chat_id, VISUAL_NO_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        if _is_slots_background(draft):
            # «Другая картинка» и регенерация окошек — та же единая карточка.
            return self._slots_regenerate_messages(
                chat_id, session, draft, approved
            )
        generator = self._image_generator_factory or generate_image
        try:
            result, bg_warning = self._generate_image_checked(draft, generator)
        except Exception as exc:
            message, markup = self._generation_failed(exc)
            return [OutgoingMessage(chat_id, message, markup)]
        path = str(result.path)
        draft_path, card_path, brand_applied = self._branded_visual(path, draft)
        self._remember_visual_originals(session, (path,))
        updated = replace(
            draft, visual_source=SOURCE_GENERATED, visual_paths=(draft_path,)
        )
        if approved:
            # Последний утверждённый пост: обновляем только визуал в JSON черновика.
            self._save_approved_draft_visual(session, updated)
        else:
            try:
                save_post_draft(updated)
            except Exception:
                logger.warning(
                    "Черновик со сгенерированной картинкой не сохранён.",
                    exc_info=True,
                )
            session.pending_post = updated
        session.visual_generated = True
        self._remember_draft_visual_state(chat_id, updated, session)
        if (
            not approved
            and normalize_post_format(session.post_format)
            in {STORY_FORMAT_STORY, STORY_FORMAT_BOTH}
            and self._story_background(updated, session) is not None
        ):
            story_messages = self._story_messages(chat_id, session)
            if session.pending_visual_approve:
                session.pending_visual_approve = False
                return [
                    *story_messages,
                    *self._approve_pending_post(chat_id, session),
                ]
            return story_messages
        reply = OutgoingMessage(
            chat_id,
            _with_bg_warning(
                VISUAL_GENERATED_TEXT.format(
                    name=Path(card_path).name,
                    model=getattr(result, "model", ""),
                    size=getattr(result, "size", ""),
                ),
                bg_warning,
            ),
            keyboards.visual_actions(has_image=True),
            photo_paths=(card_path,),
        )
        if session.pending_visual_approve:
            # «Утверждаю, нужно сформировать визуал»: картинка готова — утверждаем.
            session.pending_visual_approve = False
            return [reply, *self._approve_pending_post(chat_id, session)]
        return [reply]

    def _slots_regenerate_messages(
        self, chat_id: int, session, draft, approved: bool
    ) -> list[OutgoingMessage]:
        """Ответ на «Другую картинку»/регенерацию: карточка со списком окон."""
        outcome = self._slots_generated_outcome(chat_id, draft, session)
        updated = outcome.draft
        self._save_visual_draft(updated, session, approved)
        self._remember_draft_visual_state(chat_id, updated, session)
        messages: list[OutgoingMessage] = []
        for index, (text, markup) in enumerate(outcome.extra_messages):
            messages.append(
                OutgoingMessage(
                    chat_id,
                    str(text),
                    markup,
                    photo_paths=outcome.photo_paths if index == 0 else None,
                )
            )
        if not messages:
            return [
                OutgoingMessage(
                    chat_id,
                    VISUAL_NEEDS_DRAFT_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        if session.pending_visual_approve:
            session.pending_visual_approve = False
            return [*messages, *self._approve_pending_post(chat_id, session)]
        return messages

    def _ask_visual_style(
        self, chat_id: int, session
    ) -> list[OutgoingMessage]:
        """Кнопка «Стиль»: просит одну фразу с пожеланием по оформлению."""
        draft = session.pending_post
        if draft is None:
            draft = self._approved_draft(session)
        if draft is None or not _is_slots_background(draft):
            return [
                OutgoingMessage(
                    chat_id, SLOTS_STYLE_NO_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        session.awaiting_visual_style = True
        session.awaiting_text = False
        return [
            OutgoingMessage(
                chat_id, SLOTS_STYLE_ASK_TEXT, keyboards.after_reply_menu()
            )
        ]

    def _apply_visual_style(
        self, chat_id: int, session, text: str
    ) -> list[OutgoingMessage]:
        """Сохраняет пожелание в ``visual_wish`` и перерисовывает карточку."""
        session.awaiting_visual_style = False
        draft = session.pending_post
        approved = False
        if draft is None:
            draft = self._approved_draft(session)
            approved = draft is not None
        if draft is None:
            return [
                OutgoingMessage(
                    chat_id, VISUAL_NO_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        wish = " ".join(str(text or "").split())
        if not re.search(r"[а-яa-z]", wish.lower()):
            session.awaiting_visual_style = True
            return [
                OutgoingMessage(
                    chat_id, SLOTS_STYLE_EMPTY_TEXT, keyboards.after_reply_menu()
                )
            ]
        updated = replace(draft, visual_wish=wish)
        try:
            build = self._slots_card_build(updated, session)
        except Exception as exc:  # noqa: BLE001 — карточка не перерисована
            logger.warning("Карточка окошек не перерисована.", exc_info=True)
            message, markup = self._generation_failed(exc)
            return [OutgoingMessage(chat_id, message, markup)]
        if build is None:
            self._save_visual_draft(updated, session, approved)
            return [
                OutgoingMessage(
                    chat_id, SLOTS_STYLE_EMPTY_TEXT, keyboards.after_reply_menu()
                )
            ]
        photo_paths = (str(build.path),)
        visual_source = (
            SOURCE_PLAIN if build.mode == SLOTS_MODE_PLAIN else SOURCE_GENERATED
        )
        final = replace(
            updated, visual_source=visual_source, visual_paths=photo_paths
        )
        self._save_visual_draft(final, session, approved)
        self._remember_draft_visual_state(chat_id, final, session)
        replies = [
            OutgoingMessage(
                chat_id,
                SLOTS_STYLE_SAVED_TEXT.format(wish=wish),
                keyboards.visual_actions(has_image=True, allow_style=True),
                photo_paths=photo_paths,
            )
        ]
        if build.warning:
            replies.append(
                OutgoingMessage(
                    chat_id,
                    build.warning,
                    keyboards.visual_actions(has_image=True, allow_style=True),
                )
            )
        return replies

    def _generation_failed(self, exc: Exception) -> tuple[str, dict]:
        """Понятное сообщение вместо технической ошибки + три кнопки выбора.

        Подробности ошибки пишутся в лог; технические коды (402 «Insufficient
        balance», латиница, ссылки) пользователю не показываются.
        """
        logger.warning("Генерация картинки недоступна: %s", exc, exc_info=True)
        lines = [VISUAL_GENERATE_UNAVAILABLE_TEXT]
        reason = _human_error(exc)
        if reason:
            lines.append(VISUAL_GENERATE_ERROR_TEXT.format(error=reason))
        return "\n".join(lines), keyboards.visual_fallback()

    def _handle_visual_fallback(
        self, chat_id: int, session, action: str
    ) -> list[OutgoingMessage]:
        """Кнопки «Карточка без фото», «Из медиабанка», «Без картинки»."""
        draft = session.pending_post
        approved = False
        if draft is None:
            draft = self._approved_draft(session)
            approved = draft is not None
        if draft is None:
            return [
                OutgoingMessage(
                    chat_id, VISUAL_NO_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        if action == "bank_only":
            # Медиабанк уже проверялся при выборе визуала: предлагаем варианты.
            return [
                OutgoingMessage(
                    chat_id,
                    VISUAL_BANK_ONLY_NONE_TEXT,
                    keyboards.visual_fallback(),
                )
            ]
        if action == "none":
            updated = replace(draft, visual_source=SOURCE_NONE, visual_paths=())
            self._save_visual_draft(updated, session, approved)
            return [
                OutgoingMessage(
                    chat_id, VISUAL_NONE_TEXT, keyboards.after_reply_menu()
                )
            ]
        outcome = self._plain_visual(chat_id, draft, session)
        updated = outcome.draft
        self._save_visual_draft(updated, session, approved)
        self._remember_draft_visual_state(chat_id, updated, session)
        reply = OutgoingMessage(
            chat_id,
            VISUAL_PLAIN_TEXT,
            keyboards.visual_actions(has_image=True),
            photo_paths=outcome.photo_paths,
        )
        if session.pending_visual_approve:
            session.pending_visual_approve = False
            return [reply, *self._approve_pending_post(chat_id, session)]
        return [reply]

    def _save_visual_draft(self, updated, session, approved: bool) -> None:
        """Сохраняет визуал черновика: активного или последнего утверждённого."""
        if approved:
            self._save_approved_draft_visual(session, updated)
            return
        try:
            save_post_draft(updated)
        except Exception:
            logger.warning("Черновик после визуала не сохранён.", exc_info=True)
        session.pending_post = updated

    def _plain_visual(self, chat_id: int, draft, session) -> VisualOutcome:
        """«Карточка без фото»: фирменный градиент Pillow и логотип бренда.

        Для «Свободных окошек» на тот же фон наносится карточка с окнами —
        вариант доступен всегда, даже когда генерация недоступна.
        """
        from ..content.plain_visual import render_plain_background

        location_id = str(getattr(draft, "location_id", "") or "")
        if _is_slots_background(draft):
            try:
                build = self._slots_card_build(
                    draft, session, mode=SLOTS_MODE_PLAIN
                )
            except Exception:  # noqa: BLE001 — остаётся фирменный фон
                logger.warning(
                    "Точная карточка «Свободных окошек» не собрана.",
                    exc_info=True,
                )
                build = None
            if build is not None:
                photo_paths = (str(build.path),)
                plain_messages: list[tuple[str, dict | None]] = [
                    (
                        VISUAL_PLAIN_TEXT,
                        keyboards.visual_actions(has_image=True, allow_style=True),
                    )
                ]
                for warning in build.admin_warnings:
                    plain_messages.append(
                        (
                            warning,
                            keyboards.visual_actions(has_image=True, allow_style=True),
                        )
                    )
                return VisualOutcome(
                    draft=with_story_links(
                        replace(
                            draft,
                            visual_source=SOURCE_PLAIN,
                            visual_paths=photo_paths,
                        ),
                        build,
                    ),
                    photo_paths=photo_paths,
                    extra_messages=tuple(plain_messages),
                )
        background = str(
            render_plain_background(
                location_id, name=str(draft.publication_id or "post")
            )
        )
        photo_paths = (background,)
        return VisualOutcome(
            draft=replace(
                draft, visual_source=SOURCE_PLAIN, visual_paths=(background,)
            ),
            photo_paths=photo_paths,
            extra_messages=(
                (VISUAL_PLAIN_TEXT, keyboards.visual_actions(has_image=True)),
            ),
        )

    def _free_slots_card_from_session(self, source: str, draft, session) -> str:
        """Карточка окошек по снимку окон сессии; без снимка — ``""``."""
        context = getattr(session, "slots_context", None)
        if not context:
            return ""
        try:
            slots, tomorrow_slots, target = context
        except (TypeError, ValueError):
            return ""
        return self._free_slots_card(
            source, draft, slots, tomorrow_slots, target
        )

    def _handle_free_slots_post_request(
        self, chat_id: int, session, text: str
    ) -> list[OutgoingMessage]:
        """«Сделай свободные окошки для Беляева» — черновик окошек в любом режиме.

        Локация определяется по фразе в любом падеже («Беляева», «Бабушкинской»,
        «Менжинского»), затем берётся из сессии. Бренд без филиала («Точка
        Красоты») уточняется одной кнопкой выбора, а не общим кодом TK.
        """
        session.post_format = detect_post_format(text)
        location_in_text, ambiguous = detect_location(text)
        if ambiguous:
            location_in_text = None
        session_location = str(session.location_id or "")
        brand_only = bool(location_in_text) and _brand_only_request(
            text, location_in_text
        )
        if brand_only and not same_location(session_location, location_in_text):
            session.mode = session.mode or "post"
            session.awaiting_text = True
            if not session.deferred_request:
                session.deferred_request = text
            return [
                OutgoingMessage(
                    chat_id,
                    SALON_LOCATION_CHOICE_TEXT,
                    keyboards.salon_locations_menu(
                        brand_locations(location_in_text)
                    ),
                )
            ]
        replies: list[OutgoingMessage] = []
        if (
            location_in_text
            and not brand_only
            and location_in_text != session.location_id
        ):
            replies.extend(self._switch_named_location(chat_id, session, text))
        location_id = str(session.location_id or location_in_text or "")
        if not location_id:
            session.mode = session.mode or "post"
            session.awaiting_text = True
            if not session.deferred_request:
                session.deferred_request = text
            return [
                OutgoingMessage(
                    chat_id,
                    f"Режим: {MODE_TITLES.get(session.mode, session.mode)}. "
                    "Выберите локацию:",
                    keyboards.locations_menu(),
                )
            ]
        session.mode = session.mode or "post"
        session.awaiting_text = True
        return [
            *replies,
            *self._start_free_slots_post(chat_id, session, location_id, text),
        ]

    def _start_free_slots_post(
        self,
        chat_id: int,
        session,
        location_id: str,
        text: str,
        *,
        allow_stale: bool = False,
    ) -> list[OutgoingMessage]:
        """Действие «Свободные окна на сегодня/дату»: салоны Бабушкинская и Беляево.

        Источник окон — цепочка «YClients → файл расписания» (``SLOTS_SOURCE``).
        ``allow_stale`` — явное подтверждение владельца: пост по устаревшему
        файлу формируется, клиентам такие окна без подтверждения не показываются.
        """
        if location_id not in FREE_SLOTS_LOCATIONS:
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id, FREE_SLOTS_TK_ONLY_TEXT, keyboards.after_reply_menu()
                )
            ]
        today = self._today()
        dates_result = _free_slots_named_dates(text, today=today)
        if dates_result.too_many:
            # Больше MAX_POST_DATES дней за один пост — вежливый отказ.
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    FREE_SLOTS_TOO_MANY_DATES_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        explicit_dates = list(dates_result.dates)
        explicit = bool(explicit_dates)
        target = explicit_dates[0] if explicit else today
        # Единый момент публикации (запуск 12Б-6): от него считаются отступ
        # SLOTS_LEAD_MINUTES, «По данным на ЧЧ:ММ» и время на карточке.
        slots_moment = self._slots_now()
        # Без названной даты публикация показывает «сегодня + завтра утром до
        # 12:00» как раньше; для явно названных дат — полный список дат,
        # правило «завтра до 12:00» не применяется.
        use_morning = (not explicit) and target == today
        # Legacy-отчёт по занятости (data/free_slots/schedule.json) ведётся
        # только по Бабушкинской (TK/TK_BB); Беляево всегда берёт окна из
        # таблицы расписания по своему филиалу (99817).
        uses_legacy_report = same_location(location_id, LOCATION_TK_BB)
        legacy_factory = (
            self._schedule_loader_factory is not None and uses_legacy_report
        )
        schedule_slots = None
        tomorrow_slots = None
        days_slots: tuple = ()
        resolution = None
        resolved_days = None
        close_minutes: int | None = None
        slot_source = ""
        admin_notes: list[str] = []
        if not legacy_factory and explicit:
            # Явно названные даты (1–3): один источник и одно время получения
            # на все секции, запросы и кеш по (company_id, дата).
            resolved_days = resolve_slots_days(
                location_id,
                tuple(explicit_dates),
                file_loader=collect_schedule_slots,
                now=slots_moment,
                allow_stale=allow_stale,
            )
            admin_notes.extend(resolved_days.admin_warnings)
            for note in resolved_days.admin_warnings:
                logger.warning("Свободные окошки: %s", note)
            if resolved_days.yclients_error:
                logger.warning(
                    "Источник слотов (%s): %s",
                    resolved_days.source or "нет",
                    resolved_days.yclients_error,
                )
            if resolved_days.stale and not allow_stale:
                session.pending_stale_slots = {
                    "location_id": location_id,
                    "target": target,
                    "dates": [value.isoformat() for value in explicit_dates],
                    "text": text,
                }
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id,
                        resolved_days.message
                        or yclients_slots_data.SLOTS_STALE_TEXT,
                        keyboards.stale_slots_actions(),
                    ),
                    *self._slots_admin_messages(chat_id, admin_notes),
                ]
            if not resolved_days.has_slots:
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id,
                        resolved_days.message
                        or yclients_slots_data.SLOTS_UNAVAILABLE_TEXT,
                        keyboards.after_reply_menu(),
                    ),
                    *self._slots_admin_messages(chat_id, admin_notes),
                ]
            days_slots = tuple(resolved_days.days)
            schedule_slots = days_slots[0]
            slot_source = resolved_days.source
            session.pending_stale_slots = None
        if not legacy_factory and not explicit:
            # Явно заданный загрузчик отчёта (тесты, интеграции) — приоритетный
            # источник для Бабушкинской: таблица расписания используется по
            # умолчанию, а для Беляево — всегда.
            resolution = resolve_slots(
                location_id,
                target,
                file_loader=collect_schedule_slots,
                use_morning=use_morning,
                now=slots_moment,
                allow_stale=allow_stale,
            )
            admin_notes.extend(resolution.admin_warnings)
            for note in resolution.admin_warnings:
                logger.warning("Свободные окошки: %s", note)
            if resolution.yclients_error:
                logger.warning(
                    "Источник слотов (%s): %s",
                    resolution.source or "нет",
                    resolution.yclients_error,
                )
            if resolution.stale and not allow_stale:
                # Клиентам устаревшие окна не показываем: только подтверждение.
                session.pending_stale_slots = {
                    "location_id": location_id,
                    "target": target,
                    "text": text,
                }
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id,
                        resolution.message or yclients_slots_data.SLOTS_STALE_TEXT,
                        keyboards.stale_slots_actions(),
                    ),
                    *self._slots_admin_messages(chat_id, admin_notes),
                ]
            if resolution.slots is None:
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id,
                        resolution.message
                        or yclients_slots_data.SLOTS_UNAVAILABLE_TEXT,
                        keyboards.after_reply_menu(),
                    ),
                    *self._slots_admin_messages(chat_id, admin_notes),
                ]
            schedule_slots = resolution.slots
            tomorrow_slots = resolution.tomorrow_slots
            slot_source = resolution.source
            session.pending_stale_slots = None
        story_text = None
        if schedule_slots is not None:
            # Источник — таблица расписания (SCHEDULE_SHEET_ID и филиал
            # локации заданы): строки и окна проверяются ДО вопроса о макетах.
            if explicit:
                has_windows = has_display_windows(
                    days_slots=days_slots, today=today
                )
            else:
                has_windows = has_display_windows(
                    schedule_slots,
                    tomorrow_slots=tomorrow_slots,
                    today=target,
                )
            if not has_windows:
                # «Нет данных» — только если нет ни сегодняшних окон, ни
                # завтрашнего утра; строки без окон — «свободных окон нет».
                # Для диапазона дат хотя бы один день с окнами даёт пост
                # (пустой день станет секцией «Свободных окон нет.»).
                session.awaiting_text = True
                if explicit:
                    days_message = (
                        resolved_days.message if resolved_days is not None else ""
                    )
                    first_has_rows = bool(
                        days_slots and getattr(days_slots[0], "has_rows", False)
                    )
                    text_error = days_message or (
                        schedule_data.SCHEDULE_NO_WINDOWS_TEXT
                        if (len(days_slots) > 1 or first_has_rows)
                        else schedule_data.SCHEDULE_NO_DATA_TEXT
                    )
                else:
                    text_error = resolution.message or (
                        schedule_data.SCHEDULE_NO_WINDOWS_TEXT
                        if schedule_slots.has_rows
                        else schedule_data.SCHEDULE_NO_DATA_TEXT
                    )
                return [
                    OutgoingMessage(
                        chat_id, text_error, keyboards.after_reply_menu()
                    ),
                    *self._slots_admin_messages(chat_id, admin_notes),
                ]
            if self._visual_gate and not session.visual_mode:
                return self._ask_visual_question(
                    chat_id,
                    session,
                    action="free_slots",
                    location_id=location_id,
                    text=text,
                )
            try:
                facts_factory = self._facts_factory or collect_facts
                facts = facts_factory(location_id, platform="Telegram")
            except Exception as exc:
                return [
                    OutgoingMessage(
                        chat_id,
                        f"Не удалось получить факты локации: {exc}",
                        keyboards.after_reply_menu(),
                    )
                ]
            # Правило закрытия: последнее начало не позже закрытия минус
            # SLOTS_MIN_SERVICE_MINUTES (часы работы из профиля локации).
            close_minutes = closing_minutes(facts)
            if close_minutes is None:
                admin_notes.append(CLOSING_HOURS_WARNING)
            if explicit:
                display_windows = has_display_windows(
                    days_slots=days_slots,
                    today=today,
                    close_minutes=close_minutes,
                )
            else:
                display_windows = has_display_windows(
                    schedule_slots,
                    tomorrow_slots=tomorrow_slots,
                    today=target,
                    close_minutes=close_minutes,
                )
            if not display_windows:
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id,
                        schedule_data.SCHEDULE_NO_WINDOWS_TEXT,
                        keyboards.after_reply_menu(),
                    ),
                    *self._slots_admin_messages(chat_id, admin_notes),
                ]
            draft = build_schedule_slots_draft(
                location_id,
                today=target,
                slots=schedule_slots,
                facts=facts,
                tomorrow_slots=tomorrow_slots,
                days_slots=days_slots or None,
                reference_today=today,
            )
            plan_row = build_schedule_slots_plan_row(
                location_id,
                today=target,
                slots=schedule_slots,
                tomorrow_slots=tomorrow_slots,
                days_slots=days_slots or None,
                close_minutes=close_minutes,
                reference_today=today,
            )
            # Основание CQG хранит и источник слотов (YClients/файл).
            if slot_source:
                plan_row["slots_source"] = slot_source
            # Сторис получает поля из окон, без отдельной генерации текста.
            # Для нескольких дней — ближайший день с окошками (запуск 12Б-4).
            story_slots = schedule_slots
            if explicit:
                story_slots = next(
                    (
                        item
                        for item in days_slots
                        if has_display_windows(item, close_minutes=close_minutes)
                    ),
                    None,
                )
            if story_slots is not None:
                story_text = build_schedule_slots_story(
                    story_slots,
                    today=self._today(),
                    caption=draft.text,
                    contacts=contacts_from_profile(location_id, facts.profile),
                    close_minutes=close_minutes,
                )
        else:
            if not uses_legacy_report:
                # У Беляево нет legacy-отчёта: таблица расписания не настроена
                # или филиал не задан — окон взять неоткуда.
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id,
                        schedule_data.SCHEDULE_NO_BRANCH_TEXT,
                        keyboards.after_reply_menu(),
                    )
                ]
            loader = self._schedule_loader_factory or load_schedule_for_day
            try:
                today_report, tomorrow_report = loader(target)
            except FileNotFoundError:
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id,
                        FREE_SLOTS_NO_REPORT_TEXT,
                        keyboards.after_reply_menu(),
                    )
                ]
            except OccupancyReportError as exc:
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id,
                        FREE_SLOTS_REPORT_ERROR_TEXT.format(error=exc),
                        keyboards.after_reply_menu(),
                    )
                ]
            except Exception as exc:  # чтение расписания не должно ронять бота
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id,
                        FREE_SLOTS_REPORT_ERROR_TEXT.format(error=exc),
                        keyboards.after_reply_menu(),
                    )
                ]
            selection = select_free_windows(today_report, tomorrow_report)
            if not selection.has_windows:
                # Данные проверяются до вопроса о макетах: без окон его нет.
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id, FREE_SLOTS_EMPTY_TEXT, keyboards.after_reply_menu()
                    )
                ]
            if self._visual_gate and not session.visual_mode:
                return self._ask_visual_question(
                    chat_id,
                    session,
                    action="free_slots",
                    location_id=location_id,
                    text=text,
                )
            try:
                facts_factory = self._facts_factory or collect_facts
                facts = facts_factory(location_id, platform="Telegram")
            except Exception as exc:
                return [
                    OutgoingMessage(
                        chat_id,
                        f"Не удалось получить факты локации: {exc}",
                        keyboards.after_reply_menu(),
                    )
                ]
            draft = build_free_slots_draft(
                location_id,
                today=target,
                today_report=today_report,
                tomorrow_report=tomorrow_report,
                facts=facts,
            )
            if draft is None:
                session.awaiting_text = True
                return [
                    OutgoingMessage(
                        chat_id, FREE_SLOTS_EMPTY_TEXT, keyboards.after_reply_menu()
                    )
                ]
            plan_row = (
                build_free_slots_plan_row(
                    location_id,
                    today=target,
                    today_report=today_report,
                    tomorrow_report=tomorrow_report,
                )
                or {}
            )
        # Локация черновика обязана совпадать с локацией слотов, контактов и
        # бренда: иначе в пост попадут чужие данные (сценарий 3).
        draft_location = str(getattr(draft, "location_id", "") or "")
        if not same_location(draft_location, location_id):
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    FREE_SLOTS_LOCATION_MISMATCH_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        draft = replace(
            draft, post_format=normalize_post_format(session.post_format)
        )
        # Пожелание по стилю из той же фразы запроса («добавь новогоднее
        # настроение»): хранится в черновике и идёт только в оформление карточки.
        visual_wish = _visual_wish_from_request(text)
        if visual_wish:
            draft = replace(draft, visual_wish=visual_wish)
        recent: list[dict] = []
        try:
            if self._writer_factory is not None:
                recent = self._recent_publications(
                    self._writer_factory(), location_id
                )
        except Exception:
            logger.warning(
                "Недавние публикации для «Свободных окошек» недоступны.",
                exc_info=True,
            )
            recent = []
        try:
            save_post_draft(draft)
            report = validate_post_draft(
                draft,
                plan_row=plan_row,
                facts=facts,
                today=self._today(),
                recent_publications=recent,
                check_contacts=True,
            )
            report_path = save_validation_report(report, draft.publication_id)
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось подготовить черновик: {exc}",
                    keyboards.after_reply_menu(),
                )
            ]
        # Снимок окон для «Карточки без фото» и повторной отрисовки карточки.
        session.slots_context = (
            (schedule_slots, tomorrow_slots, target)
            if schedule_slots is not None
            else None
        )
        # Явно названные даты поста: своя секция на каждую (карточка строится
        # по тем же секциям) и минуты закрытия из часов работы локации.
        session.slots_days = tuple(days_slots) if schedule_slots is not None else ()
        session.slots_close_minutes = (
            close_minutes if schedule_slots is not None else None
        )
        # Контакты карточки: адрес, телефон, Telegram, онлайн-запись и часы из
        # профиля локации (модель их не рисует, блок добавляет бот).
        session.slots_contacts = slots_card_contact_lines(
            contacts_from_profile(location_id, getattr(facts, "profile", {}) or {}),
            hours=str((getattr(facts, "profile", {}) or {}).get("hours", "") or ""),
        )
        outcome = self._apply_visual(chat_id, draft, session)
        draft = outcome.draft
        photo_paths = outcome.photo_paths
        # Карточка окошек уже собрана единой функцией внутри _apply_visual:
        # панель бота поверх AI-карточки не накладывается (запуск 12В).

        if getattr(outcome, "brand_applied", ""):
            try:
                report.brand_applied = outcome.brand_applied
                if report_path:
                    save_validation_report(report, draft.publication_id)
            except Exception:
                logger.warning(
                    "Признак брендирования не записан в отчёт CQG.", exc_info=True
                )
        if session.visual_mode:
            try:
                save_post_draft(draft)
            except Exception:
                logger.warning(
                    "Черновик «Свободных окошек» не сохранён после визуала.",
                    exc_info=True,
                )
        session.pending_post = draft
        session.pending_post_plan = plan_row
        session.pending_post_report = report
        session.pending_report_path = report_path
        session.pending_story = None
        session.pending_story_id = ""
        if story_text is not None:
            # Тексты сторис «Свободных окошек» готовы из окон расписания.
            session.pending_story = story_text
            session.pending_story_id = draft.publication_id
        session.pending_post_path = (
            POST_DRAFTS_DIR / f"{draft.publication_id}.json"
        )
        self._remember_draft_visual_state(chat_id, draft, session)
        session.pending_post_supply = False
        session.pending_post_catalog_miss = False
        session.awaiting_post_confirmation = True
        session.awaiting_post_idea_confirmation = False
        session.pending_post_idea = None
        session.awaiting_text = False
        replies = [
            OutgoingMessage(
                chat_id,
                self._format_post_preview(draft, report, report_path),
                keyboards.post_actions(
                    allow_approve=getattr(report, "decision", "") == "approve",
                    post_format=session.post_format,
                ),
                photo_paths=photo_paths,
            )
        ]
        # Источник слотов и предупреждения — администратору, без технических
        # подробностей и без персональных данных (детали уже в логе).
        source_note = admin_source_line(
            slot_source,
            getattr(schedule_slots, "fetched_at", None)
            if schedule_slots is not None
            else None,
        )
        if source_note:
            admin_notes.append(source_note)
        replies.extend(self._slots_admin_messages(chat_id, admin_notes))
        for text, markup in outcome.extra_messages:
            replies.append(OutgoingMessage(chat_id, text, markup))
        if session.post_format == STORY_FORMAT_STORY:
            # Для «Сторис» пост не отправляется — только сторис из окон.
            return self._story_messages(chat_id, session, outcome=outcome)
        if session.post_format == STORY_FORMAT_BOTH:
            return [
                *replies,
                *self._story_messages(chat_id, session, outcome=outcome),
            ]
        return replies

    def _start_plan_post(self, chat_id: int, session, location_id: str, request):
        try:
            writer = self._writer_factory()
            rows = list(writer.read_plans())
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    POST_READ_ERROR.format(error=exc),
                    keyboards.after_reply_menu(),
                )
            ]
        if request.follow_next:
            row = next_row(rows, location_id, self._today())
            candidates = [row] if row is not None else []
        else:
            target = request.date or self._today()
            candidates = rows_for_date(rows, location_id, target)
        if not candidates:
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id, POST_NO_PLAN_TEXT, keyboards.no_plan_menu()
                )
            ]
        if len(candidates) != 1:
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    POST_MULTIPLE_TEXT,
                    keyboards.plan_choices(candidates),
                )
            ]
        row = dict(candidates[0])
        status = str(row.get("status", "")).strip().lower()
        if status not in {"", "draft"} and not session.allow_approved_date:
            session.awaiting_text = True
            # Дата занята: сначала сообщаем об этом, визуал не спрашиваем.
            session.pending_post_plan = row
            self._remember_approved_row(session, row)
            return [
                OutgoingMessage(
                    chat_id,
                    POST_APPROVED_TEXT.format(
                        plan_id=row.get("plan_id", "")
                    ),
                    keyboards.approved_post_actions(),
                )
            ]
        if not status:
            row["status"] = "draft"
        if self._visual_gate and not session.visual_mode:
            return self._ask_visual_question(
                chat_id,
                session,
                action="post",
                location_id=location_id,
                text=request.raw,
            )
        return self._generate_ready_post(chat_id, session, row, writer=writer)

    def _start_idea_post(self, chat_id: int, session, location_id: str, idea: str):
        idea = " ".join(str(idea or "").split())
        if not idea:
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id, POST_NO_PLAN_TEXT, keyboards.no_plan_menu()
                )
            ]
        try:
            foreign = foreign_niche_markers(idea, location_id)
        except Exception:
            logger.warning(
                "Проверка чужих тем недоступна.", exc_info=True
            )
            foreign = ()
        if foreign:
            session.pending_post_idea = idea
            session.awaiting_post_idea_confirmation = True
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    POST_IDEA_FOREIGN_TEXT.format(
                        markers=", ".join(foreign[:5])
                    ),
                    keyboards.after_reply_menu(),
                )
            ]
        return self._generate_idea_post(
            chat_id, session, location_id, idea
        )

    def _resolve_post_idea_confirmation(
        self, chat_id: int, session, text: str
    ):
        normalized = " ".join(text.lower().replace("ё", "е").split())
        idea = session.pending_post_idea or ""
        confirmed = normalized in POST_IDEA_CONFIRM_WORDS or any(
            normalized.startswith(prefix)
            for prefix in POST_IDEA_CONFIRM_PREFIXES
        )
        if confirmed and idea:
            session.awaiting_post_idea_confirmation = False
            session.pending_post_idea = None
            return self._generate_idea_post(
                chat_id, session, session.location_id, idea
            )
        if normalized in POST_IDEA_DECLINE_WORDS:
            session.awaiting_post_idea_confirmation = False
            session.pending_post_idea = None
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    POST_IDEA_DECLINE_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        session.awaiting_post_idea_confirmation = False
        session.pending_post_idea = None
        return self._handle_post_request(
            chat_id, session, session.location_id, text
        )

    def _handle_post_confirmation_text(self, chat_id: int, session, text: str):
        """Текст после превью: подтверждение, вежливый отказ по наличию, подсказка."""
        normalized = " ".join(text.lower().replace("ё", "е").split())
        report = session.pending_post_report
        allow_approve = getattr(report, "decision", "") == "approve"
        confirmed = normalized in POST_CONFIRM_WORDS or normalized.startswith(
            POST_CONFIRM_PREFIXES
        )
        if confirmed:
            return self._approve_pending_post(chat_id, session)
        if "сторис" in normalized or "сториз" in normalized:
            # «Сторис» после черновика (в т.ч. «Свободных окошек») — формат
            # этого же черновика, а не новый пост и не «нет черновика».
            action = "fmt:both" if "пост" in normalized else "fmt:story"
            return self._handle_post_format_callback(chat_id, session, action)
        if any(phrase in normalized for phrase in POST_STOCK_PHRASES):
            return [
                OutgoingMessage(
                    chat_id,
                    POST_STOCK_UNSUPPORTED_TEXT,
                    keyboards.post_actions(allow_approve=allow_approve),
                )
            ]
        return [
            OutgoingMessage(
                chat_id,
                POST_CONFIRM_HINT_TEXT,
                keyboards.post_actions(allow_approve=allow_approve),
            )
        ]

    def _idea_target_date(self, idea: str, location_id: str):
        """Дата поста по идее: из текста запроса тем же разбором, что и по плану."""
        today = self._today()
        next_date = None
        normalized = " ".join(str(idea or "").lower().replace("ё", "е").split())
        if "следующий пост" in normalized or normalized in {
            "следующий",
            "ближайший пост",
            "пост следующий",
        }:
            try:
                writer = self._writer_factory() if self._writer_factory else None
                rows = list(writer.read_plans()) if writer is not None else []
            except Exception:
                logger.warning(
                    "План для «следующего поста» недоступен.", exc_info=True
                )
                rows = []
            row = next_row(rows, location_id, today) if rows else None
            if row is not None:
                try:
                    next_date = date.fromisoformat(str(row.get("date", "")).strip())
                except ValueError:
                    next_date = None
        return request_date_from_text(idea, today=today, next_date=next_date)

    def _generate_idea_post(
        self, chat_id: int, session, location_id: str, idea: str
    ):
        facts_factory = self._facts_factory or collect_facts
        facts = facts_factory(location_id, platform="Telegram")
        try:
            coverage = assess_request_coverage(
                idea, location_id, collection=self._collection()
            )
            catalog_miss = not coverage.covered
        except Exception:
            logger.warning(
                "Покрытие идеи базой не проверено.", exc_info=True
            )
            catalog_miss = True
        target_date = self._idea_target_date(idea, location_id)
        plan_row = build_idea_row(
            location_id,
            idea,
            date_value=target_date,
            format_name=self._default_post_format(location_id),
        )
        return self._generate_ready_post(
            chat_id,
            session,
            plan_row,
            facts=facts,
            catalog_miss=catalog_miss,
            idea_source=True,
        )

    def _collection(self):
        return getattr(self._assistant, "_collection", None)

    def _default_post_format(self, location_id: str):
        try:
            policy = load_content_policy(niche_for_location(location_id))
            rule = load_platform_rule(policy, "Telegram")
            return rule.allowed_formats[0] if rule.allowed_formats else ""
        except Exception:
            logger.warning(
                "Формат поста по политике не определён.", exc_info=True
            )
            return ""

    def _generate_plan_post(
        self, chat_id: int, session, plan_id: str
    ):
        writer = None
        try:
            writer = self._writer_factory()
            plan_row = writer.find_plan_row(plan_id)
            if plan_row is None:
                return [OutgoingMessage(chat_id, f"План {plan_id} не найден.")]
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось подготовить черновик: {exc}",
                    keyboards.main_menu(),
                )
            ]
        return self._generate_ready_post(
            chat_id, session, plan_row, writer=writer
        )

    def _allow_approved_generation(self, session) -> bool:
        """Генерация по утверждённой строке плана: только «второй пост»."""
        return bool(
            getattr(session, "allow_approved_date", False)
            or getattr(session, "second_post_pending", False)
        )

    def _generate_ready_post(
        self,
        chat_id: int,
        session,
        plan_row,
        *,
        writer=None,
        facts=None,
        catalog_miss: bool = False,
        idea_source: bool = False,
    ):
        try:
            if writer is None:
                writer = self._writer_factory()
            location_id = str(plan_row.get("location_id", ""))
            facts_factory = self._facts_factory or collect_facts
            facts = facts or facts_factory(location_id, platform="Telegram")
            try:
                style = load_post_style(
                    getattr(writer, "client", None),
                    location_id=location_id,
                    allowed_cta=tuple(facts.all_cta()),
                )
                style_text = style.text
                style_warnings = style.warnings
            except Exception:
                logger.warning(
                    "Примеры стиля постов недоступны.", exc_info=True
                )
                style_text = ""
                style_warnings = ()
            triggers = supply_note_triggers_for_location(location_id)
            require_supply = supply_note_required(
                plan_row, facts, triggers
            )
            generator = self._post_generator_factory()
            recent = self._recent_publications(writer, location_id)
            draft = generator(
                plan_row,
                platform="Telegram",
                facts=facts,
                today=self._today(),
                style_examples=style_text,
                style_warnings=style_warnings,
                recent_publications=recent,
                catalog_miss=catalog_miss,
                require_supply_note=require_supply,
                source_mode=(POST_SOURCE_MODE_IDEA if idea_source else POST_SOURCE_MODE_PLAN),
                allow_approved_date=self._allow_approved_generation(session),
            )
            if idea_source:
                draft = replace(draft, source_mode=POST_SOURCE_MODE_IDEA)
            draft = replace(
                draft,
                post_format=normalize_post_format(session.post_format),
            )
            draft, place_fixes = canonicalize_draft_places(draft)
            if place_fixes:
                extra_notes = "\n".join(
                    f"! {fix}" for fix in place_fixes
                )
                notes = "\n".join(
                    part for part in (draft.notes, extra_notes) if part
                )
                draft = replace(draft, notes=notes)
            contacts_added = False
            contact_fixes: tuple[str, ...] = ()
            if normalize_post_format(
                getattr(draft, "post_format", "post")
            ) != STORY_FORMAT_STORY:
                new_text, contacts_added = append_contact_block(
                    draft.text, contacts_from_profile(location_id, facts.profile)
                )
                if contacts_added:
                    draft = replace(
                        draft,
                        text=new_text,
                        notes="\n".join(
                            part
                            for part in (
                                draft.notes,
                                "! Добавлен контактный блок из профиля локации.",
                            )
                            if part
                        ),
                    )
                    contact_fixes = ("Добавлен контактный блок",)
            report = validate_post_draft(
                draft,
                plan_row=plan_row,
                facts=facts,
                today=self._today(),
                recent_publications=recent,
                require_supply_note=require_supply,
                no_claims_as_warning=catalog_miss,
                check_contacts=True,
            )
            try:
                report.contacts_added = contacts_added
            except Exception:
                logger.warning(
                    "Признак добавления контактов не записан в отчёт.", exc_info=True
                )
            report_path = save_validation_report(
                report, draft.publication_id
            )
        except PostGenerationError as exc:
            rows = [
                row
                for row in (self._safe_plans(writer) if writer else [])
                if row.get("plan_id") == plan_row.get("plan_id", "")
            ]
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось сгенерировать пост: {exc}",
                    keyboards.plan_choices(rows)
                    if rows
                    else keyboards.after_reply_menu(),
                )
            ]
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось подготовить черновик: {exc}",
                    keyboards.main_menu(),
                )
            ]
        session.pending_post_plan = plan_row
        session.pending_post_report = report
        session.pending_report_path = report_path
        session.pending_story = None
        session.pending_story_id = ""
        session.pending_post_path = (
            POST_DRAFTS_DIR / f"{draft.publication_id}.json"
        )
        session.pending_post_supply = require_supply
        session.pending_post_catalog_miss = catalog_miss
        session.awaiting_post_confirmation = True
        session.awaiting_post_idea_confirmation = False
        session.pending_post_idea = None
        outcome = self._apply_visual(chat_id, draft, session)
        draft = outcome.draft
        if getattr(outcome, "brand_applied", ""):
            try:
                report.brand_applied = outcome.brand_applied
                if report_path:
                    save_validation_report(report, draft.publication_id)
            except Exception:
                logger.warning(
                    "Признак брендирования не записан в отчёт CQG.", exc_info=True
                )
        if session.visual_mode:
            try:
                save_post_draft(draft)
            except Exception:
                logger.warning(
                    "Черновик не сохранён после выбора визуала.", exc_info=True
                )
        session.pending_post = draft
        self._remember_draft_visual_state(chat_id, draft, session)
        replies = [
            OutgoingMessage(
                chat_id,
                self._format_post_preview(draft, report, report_path),
                keyboards.post_actions(
                    allow_approve=getattr(report, "decision", "") == "approve",
                    post_format=session.post_format,
                ),
                photo_paths=outcome.photo_paths,
            )
        ]
        for text, markup in outcome.extra_messages:
            replies.append(OutgoingMessage(chat_id, text, markup))
        if session.post_format == STORY_FORMAT_STORY:
            # Для «Сторис» пост не отправляется — только сторис.
            return self._story_messages(chat_id, session, outcome=outcome)
        if session.post_format == STORY_FORMAT_BOTH:
            story_replies = self._story_messages(
                chat_id, session, outcome=outcome
            )
            return [*replies, *story_replies]
        return replies

    def _format_post_preview(self, draft, report, report_path):
        visual_line = f"Визуал: {draft.visual_description or '—'}"
        source_label = VISUAL_SOURCE_LABELS.get(
            getattr(draft, "visual_source", "") or ""
        )
        if source_label:
            visual_line += f"\nИсточник визуала: {source_label}"
            paths = getattr(draft, "visual_paths", ()) or ()
            if paths:
                visual_line += f" (файлов: {len(paths)})"
        lines = [
            "Черновик поста",
            f"Дата: {draft.date}",
            f"Заголовок: {draft.title}",
            "Формат: "
            + POST_FORMAT_TITLES.get(
                normalize_post_format(getattr(draft, "post_format", "post")),
                POST_FORMAT_TITLES[STORY_FORMAT_POST],
            ),
            "",
            draft.text,
            "",
            f"CTA: {draft.cta}",
            f"Хештеги: {draft.hashtags or '—'}",
            visual_line,
        ]
        if draft.notes:
            technical = [
                line.strip()
                for line in str(draft.notes).splitlines()
                if line.strip().startswith("!")
            ]
            if technical:
                lines.extend(["", "Что проверить:"])
                lines.extend(
                    f"- {line.lstrip('!').strip()}" for line in technical
                )
        status = STATUS_READY if report.decision == "approve" else STATUS_FIX
        lines.extend(
            [
                "",
                f"Статус: {status}",
                f"CQG: {report.decision} · score {report.score:.1f}",
            ]
        )
        problems = [
            issue
            for issue in report.issues
            if issue.severity in {"error", "warning"}
        ]
        if problems:
            lines.append("Замечания:")
            lines.extend(
                f"- [{issue.severity}] {issue.message}"
                for issue in problems[:10]
            )
        lines.append(f"Отчёт: {report_path}")
        return "\n".join(lines)

    # --- формат сторис (пункт 6) ------------------------------------------

    def _story_background(self, draft, session=None) -> Path | None:
        """Фон сторис: ИСХОДНАЯ картинка без бренда поста, если она известна.

        Брендированная копия (``…-brand-vN.png``) в сторис не годится: логотип
        поста попал бы в кадр второй раз и обрезался при кропе 1080×1920.
        """
        candidates: list[str] = []
        for item in getattr(session, "visual_original_paths", ()) or ():
            candidates.append(str(item))
        for item in getattr(draft, "visual_paths", ()) or ():
            candidates.append(str(item))
        for item in candidates:
            path = Path(str(item))
            if path.is_file():
                return path
        return None

    def _ensure_story(self, session, draft):
        draft_id = str(getattr(draft, "publication_id", "") or "")
        cached = getattr(session, "pending_story", None)
        if (
            cached is not None
            and getattr(session, "pending_story_id", "") == draft_id
        ):
            return cached
        story = self._story_text_factory(draft)
        session.pending_story = story
        session.pending_story_id = draft_id
        return story

    def _render_story(self, background, story, draft, session=None):
        if self._story_renderer is not None:
            return self._story_renderer(background, story)
        return render_story_image(
            background,
            story,
            output_dir=self._story_images_dir,
            publication_id=str(getattr(draft, "publication_id", "") or ""),
            location_id=str(getattr(draft, "location_id", "") or ""),
            brand=self._story_brand_enabled(session, background),
        )

    def _story_brand_enabled(self, session, background=None) -> bool:
        """False, если бренд уже есть: макет из банка или сам фон с брендом.

        Второй раз логотип не накладываем — иначе на сторис их будет два
        (правый верхний бренд поста + бренд сторис вверху по центру).
        """
        if bool(getattr(session, "visual_template_branded", False)):
            return False
        if background is not None and template_is_branded(Path(background).name):
            return False
        return True

    def _story_fields_text(
        self,
        story,
        report,
        *,
        include_caption: bool = False,
        note: str = "",
    ) -> str:
        status = (
            STATUS_READY
            if getattr(report, "decision", "") == "approve"
            else STATUS_FIX
        )
        lines: list[str] = []
        if note:
            lines.extend([note, ""])
        lines.extend(
            [
                STORY_FIELDS_HEADER,
                f"Формат: {POST_FORMAT_TITLES[STORY_FORMAT_STORY]}",
                f"Заголовок: {story.title}",
                f"Оффер: {story.offer or '—'}",
                f"Призыв: {story.cta or '—'}",
            ]
        )
        if include_caption:
            lines.append(f"Подпись: {story.caption}")
        lines.extend(
            [
                "",
                STORY_RU_LOAD_NOTE,
                f"Статус: {status}",
                f"CQG: {getattr(report, 'decision', '')} · "
                f"score {float(getattr(report, 'score', 0.0)):.1f}",
            ]
        )
        return "\n".join(lines)

    def _story_messages(
        self, chat_id: int, session, *, outcome=None, report=None
    ) -> list[OutgoingMessage]:
        """Отдаёт сторис: картинку с подписью и поля title/offer/cta."""
        draft = session.pending_post
        if draft is None:
            return [
                OutgoingMessage(
                    chat_id, VISUAL_NO_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        report = report or session.pending_post_report
        try:
            story = self._ensure_story(session, draft)
        except Exception as exc:  # noqa: BLE001
            return [
                OutgoingMessage(
                    chat_id,
                    STORY_PREPARE_ERROR_TEXT.format(error=exc),
                    keyboards.post_actions(
                        allow_approve=False,
                        post_format=session.post_format,
                    ),
                )
            ]
        background = self._story_background(draft, session)
        if background is None:
            needs_question = (not session.visual_mode) or (
                session.visual_mode in {"own", "brief"}
            )
            if needs_question:
                # Визуал не выбран — тот же вопрос о макетах, затем наложим текст.
                return self._ask_visual_question(
                    chat_id,
                    session,
                    action="story",
                    location_id=str(
                        getattr(draft, "location_id", "")
                        or session.location_id
                        or ""
                    ),
                    text=str(
                        session.pending_visual_request
                        or getattr(draft, "topic", "")
                        or ""
                    ),
                )
            extras = (
                list(getattr(outcome, "extra_messages", ()) or ())
                if outcome is not None
                else []
            )
            if extras:
                return [
                    OutgoingMessage(
                        chat_id,
                        text,
                        markup,
                        photo_paths=outcome.photo_paths if index == 0 else (),
                    )
                    for index, (text, markup) in enumerate(extras)
                ]
            return [
                OutgoingMessage(
                    chat_id,
                    VISUAL_TEMPLATE_NONE_TEXT,
                    keyboards.visual_actions(
                        has_image=session.visual_generated
                    ),
                )
            ]
        markup = keyboards.post_actions(
            allow_approve=getattr(report, "decision", "") == "approve",
            post_format=session.post_format,
        )
        try:
            image = self._render_story(background, story, draft, session)
        except StoryFontMissingError:
            return [
                OutgoingMessage(
                    chat_id,
                    self._story_fields_text(
                        story,
                        report,
                        include_caption=True,
                        note=FONT_MISSING_TEXT,
                    ),
                    markup,
                )
            ]
        except Exception as exc:  # noqa: BLE001
            return [
                OutgoingMessage(
                    chat_id,
                    STORY_PREPARE_ERROR_TEXT.format(error=exc),
                    keyboards.post_actions(
                        allow_approve=False,
                        post_format=session.post_format,
                    ),
                )
            ]
        image_message = OutgoingMessage(
            chat_id,
            story.caption,
            None,
            photo_paths=(str(image.path),),
            photo_caption=True,
        )
        fields_message = OutgoingMessage(
            chat_id,
            self._story_fields_text(story, report),
            markup,
        )
        # Активные области карточки окошек (запуск 14): картинка не кликается,
        # строки становятся активными только стикерами «Ссылка» в редакторе
        # сторис. Сообщение выводится лишь для локаций из STORY_LINK_LOCATIONS.
        instruction = story_links_instruction(
            tuple(getattr(draft, "story_link_areas", ()) or ()),
            account=str(getattr(draft, "story_account", "") or ""),
        )
        if instruction:
            return [
                image_message,
                OutgoingMessage(chat_id, instruction, None),
                fields_message,
            ]
        return [image_message, fields_message]

    def _handle_post_format_callback(
        self, chat_id: int, session, data: str
    ) -> list[OutgoingMessage]:
        """Кнопки fmt:… меняют формат черновика без перегенерации поста."""
        post_format = visual_actions_registry.post_format_action(data)
        draft = session.pending_post
        if (
            post_format is None
            or draft is None
            or session.pending_post_report is None
        ):
            return [
                OutgoingMessage(
                    chat_id, STORY_NO_DRAFT_TEXT, keyboards.after_reply_menu()
                )
            ]
        session.post_format = post_format
        updated = replace(draft, post_format=post_format)
        session.pending_post = updated
        try:
            save_post_draft(updated)
        except Exception:
            logger.warning("Смена формата не сохранена в черновике.", exc_info=True)
        report = session.pending_post_report
        report_path = session.pending_report_path or session.pending_post_path or ""
        if post_format == STORY_FORMAT_POST:
            return [
                OutgoingMessage(
                    chat_id,
                    self._format_post_preview(updated, report, report_path),
                    keyboards.post_actions(
                        allow_approve=getattr(report, "decision", "")
                        == "approve",
                        post_format=post_format,
                    ),
                )
            ]
        story_messages = self._story_messages(
            chat_id, session, report=report
        )
        if post_format == STORY_FORMAT_BOTH:
            post_card = OutgoingMessage(
                chat_id,
                self._format_post_preview(updated, report, report_path),
                keyboards.post_actions(
                    allow_approve=getattr(report, "decision", "") == "approve",
                    post_format=post_format,
                ),
            )
            return [post_card, *story_messages]
        return story_messages

    def _apply_story_visual(
        self, chat_id: int, session, choice: str
    ) -> list[OutgoingMessage]:
        """Визуал для сторис выбран — применяем и накладываем текст."""
        draft = session.pending_post
        if draft is None:
            return [
                OutgoingMessage(
                    chat_id,
                    VISUAL_NEEDS_DRAFT_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        outcome = self._apply_visual(chat_id, draft, session)
        updated = outcome.draft
        try:
            save_post_draft(updated)
        except Exception:
            logger.warning(
                "Черновик сторис не сохранён после визуала.", exc_info=True
            )
        session.pending_post = updated
        self._remember_draft_visual_state(chat_id, updated, session)
        if self._story_background(updated, session) is None:
            extras = list(getattr(outcome, "extra_messages", ()) or ())
            if extras:
                return [
                    OutgoingMessage(
                        chat_id,
                        text,
                        markup,
                        photo_paths=outcome.photo_paths if index == 0 else (),
                    )
                    for index, (text, markup) in enumerate(extras)
                ]
            return self._ask_visual_question(
                chat_id,
                session,
                action="story",
                location_id=str(
                    getattr(updated, "location_id", "")
                    or session.location_id
                    or ""
                ),
                text=str(session.pending_visual_request or ""),
            )
        return self._story_messages(chat_id, session, outcome=outcome)

    def _approve_pending_post(
        self, chat_id: int, session
    ) -> list[OutgoingMessage]:
        if not session.pending_post or not session.pending_post_report:
            return [
                OutgoingMessage(
                    chat_id,
                    "Нет черновика для утверждения.",
                    keyboards.main_menu(),
                )
            ]
        report = session.pending_post_report
        if report.decision != "approve":
            return [
                OutgoingMessage(
                    chat_id,
                    "Утверждение невозможно: CQG "
                    f"{report.decision}. В лист 11 ничего не записано.\n"
                    + "\n".join(
                        f"- [{issue.severity}] {issue.message}"
                        for issue in report.issues[:10]
                    ),
                    keyboards.post_actions(allow_approve=False),
                )
            ]
        # Второй пост на уже утверждённую дату: спрашиваем одним сообщением
        # до записи в лист 11 (пункт 24).
        second_post = bool(getattr(session, "second_post_pending", False))
        if second_post and not getattr(session, "second_post_confirmed", False):
            existing = str(
                getattr(session, "second_post_existing_publication", "") or ""
            ).strip()
            session.awaiting_second_post_confirm = True
            text = (
                POST_SECOND_POST_TEXT.format(publication_id=existing)
                if existing
                else POST_SECOND_POST_NO_ID_TEXT
            )
            return [
                OutgoingMessage(chat_id, text, keyboards.second_post_actions())
            ]
        session.awaiting_second_post_confirm = False
        try:
            writer = self._writer_factory()
            plan_row = session.pending_post_plan or {}
            facts_factory = self._facts_factory or collect_facts
            facts = facts_factory(
                plan_row.get("location_id", ""), platform="Telegram"
            )
            approve_kwargs = {"link_plan": False} if second_post else {}
            record = approve_post(
                session.pending_post,
                writer,
                facts=facts,
                plan_row=plan_row or None,
                recent_publications=self._recent_publications(
                    writer, str(plan_row.get("location_id", ""))
                ),
                require_supply_note=session.pending_post_supply,
                no_claims_as_warning=session.pending_post_catalog_miss,
                **approve_kwargs,
            )
        except QualityGateError as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"CQG: {exc.report.decision}. В лист 11 ничего не записано.",
                    keyboards.post_actions(allow_approve=False),
                )
            ]
        except SheetsError as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось утвердить пост: {exc}",
                    keyboards.post_actions(),
                )
            ]
        approved_draft = replace(session.pending_post, status=POST_STATUS_APPROVED)
        approved_at = datetime.now(timezone.utc).replace(microsecond=0)
        location_id = str(getattr(approved_draft, "location_id", "") or "")
        profile: dict = {}
        try:
            profile = dict(getattr(facts, "profile", {}) or {})
        except Exception:
            profile = {}
        contacts = contacts_from_profile(location_id, profile) if profile else None
        session.reset()
        # Визуал к последнему утверждённому посту доступен до нового
        # утверждения, применения визуала или истечения TTL (24 часа).
        session.last_approved = {
            "publication_id": str(record["publication_id"]),
            "location_id": location_id,
            "format": str(getattr(approved_draft, "format", "") or ""),
            "visual_description": str(
                getattr(approved_draft, "visual_description", "") or ""
            ),
            "approved_at": approved_at.isoformat(),
            "draft": approved_draft,
            "report": report,
            "contacts": contacts,
        }
        linked_plan = record.get("plan_linked")
        plan_status_text = (
            "Лист 11 обновлён, лист 12 не менялся. "
            if second_post or linked_plan is False
            else "Лист 11 обновлён, лист 12 связан. "
        )
        return [
            OutgoingMessage(
                chat_id,
                f"Пост утверждён: {record['publication_id']}. "
                + plan_status_text
                + "Публикация — только после кнопки «Опубликовать» и подтверждения.",
                keyboards.approved_publication_actions(
                    allow_publish=self._publish_available(approved_draft)
                ),
            )
        ]
    # --- публикация утверждённого поста в канал ---------------------------

    def _publication_channels_map(self) -> dict:
        """Каналы локаций: из настроек бота или ``PUBLISH_CHAT_ID_<LOCATION_ID>``."""
        if self._publish_channels is not None:
            return dict(self._publish_channels)
        channels, warnings = publication_service.channels_from_env()
        for warning in warnings:
            logger.warning("%s", warning)
        return channels

    def _publication_registry_store(self) -> PublicationRegistry:
        if self._publish_registry is None:
            if self._publish_registry_factory is not None:
                self._publish_registry = self._publish_registry_factory()
            else:
                self._publish_registry = PublicationRegistry()
        return self._publish_registry

    def _publish_client_instance(self):
        if self._publish_client is not None:
            return self._publish_client
        if self._publish_client_factory is not None:
            return self._publish_client_factory()
        return None

    def _dry_run_enabled(self) -> bool:
        if self._publish_dry_run is not None:
            return bool(self._publish_dry_run)
        from ..config import PUBLISH_DRY_RUN

        return bool(PUBLISH_DRY_RUN)

    def _publish_available(self, draft) -> bool:
        """True, если для черновика есть канал локации и формат не сторис."""
        if draft is None:
            return False
        if publication_service.post_format_of(draft) == STORY_FORMAT_STORY:
            return False
        location_id = str(getattr(draft, "location_id", "") or "")
        channel = publication_service.channel_for(
            location_id, self._publication_channels_map()
        )
        return channel is not None

    def _publication_state(self, session):
        """Утверждённый черновик, отчёт CQG и контакты из ``last_approved``."""
        draft = self._approved_draft(session)
        if draft is None:
            return None, None, None
        info = getattr(session, "last_approved", None)
        info = info if isinstance(info, dict) else {}
        return draft, info.get("report"), info.get("contacts")

    def _handle_publication_callback(
        self, chat_id: int, session, data: str
    ) -> list[OutgoingMessage]:
        if data == "pub:preview":
            return self._publication_preview(chat_id, session)
        if data == "pub:send":
            return self._publish_approved_post(chat_id, session)
        if data == "pub:cancel":
            return [
                OutgoingMessage(
                    chat_id,
                    "Публикация отменена: пост остаётся утверждённым, в канал "
                    "ничего не отправлено.",
                    keyboards.after_reply_menu(),
                )
            ]
        return [
            OutgoingMessage(
                chat_id, "Неизвестное действие публикации.", keyboards.main_menu()
            )
        ]



    def _publication_preview(self, chat_id: int, session) -> list[OutgoingMessage]:
        """Предпросмотр канала: текст и картинка как уйдут, затем подтверждение."""
        draft, report, contacts = self._publication_state(session)
        if draft is None:
            return [
                OutgoingMessage(
                    chat_id,
                    "Нет утверждённого поста для публикации: сначала утвердите пост.",
                    keyboards.after_reply_menu(),
                )
            ]
        channels = self._publication_channels_map()
        try:
            channel = publication_service.check_publishable(
                draft, report, channels, contacts=contacts
            )
        except publication_service.PublicationNotAllowed as exc:
            return [OutgoingMessage(chat_id, str(exc), keyboards.after_reply_menu())]
        existing = self._publication_registry_store().get(draft.publication_id)
        if existing is not None and existing.status == PUBLICATION_STATUS_PUBLISHED:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Пост {draft.publication_id} уже опубликован: повторная "
                    "публикация заблокирована.",
                    keyboards.after_reply_menu(),
                )
            ]
        try:
            photo, photo_warnings = publication_service.prepare_photo(draft)
        except publication_service.PublicationError as exc:
            return [OutgoingMessage(chat_id, str(exc), keyboards.after_reply_menu())]
        steps = publication_service.plan_steps(
            str(getattr(draft, "text", "") or ""), has_photo=photo is not None
        )
        text = publication_service.preview_text(
            draft,
            channel=channel,
            report=report,
            photo=photo,
            steps=steps,
            dry_run=self._dry_run_enabled(),
            existing=existing,
            extra_notes=photo_warnings,
        )
        photo_paths = (str(photo),) if photo is not None else ()
        return [
            OutgoingMessage(
                chat_id,
                text,
                keyboards.publish_confirm_actions(),
                photo_paths=photo_paths,
            )
        ]

    def _publish_approved_post(self, chat_id: int, session) -> list[OutgoingMessage]:
        """Отправка в канал только после «Опубликовать сейчас»."""
        draft, report, contacts = self._publication_state(session)
        if draft is None:
            return [
                OutgoingMessage(
                    chat_id,
                    "Нет утверждённого поста для публикации: сначала утвердите пост.",
                    keyboards.after_reply_menu(),
                )
            ]
        channels = self._publication_channels_map()
        registry = self._publication_registry_store()
        client = self._publish_client_instance()
        try:
            outcome = publication_service.publish_draft(
                draft,
                report=report,
                channels=channels,
                client=client,
                dry_run=self._dry_run_enabled(),
                registry=registry,
                contacts=contacts,
                drafts_dir=self._post_drafts_dir,
                sleep=self._publish_sleep or time.sleep,
            )
        except publication_service.PublicationNotAllowed as exc:
            return [OutgoingMessage(chat_id, str(exc), keyboards.after_reply_menu())]
        except publication_service.PublicationError as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"{exc} Черновик остаётся утверждённым, в канал ничего не "
                    "отправлено.",
                    keyboards.approved_publication_actions(
                        allow_publish=self._publish_available(draft)
                    ),
                )
            ]
        if outcome.status == "partial":
            keyboard = keyboards.publish_retry_actions()
        elif outcome.status == "dry_run":
            keyboard = keyboards.approved_publication_actions(
                allow_publish=self._publish_available(draft)
            )
        else:
            # Пост опубликован: кнопка «Опубликовать» исчезает.
            keyboard = keyboards.after_reply_menu()
        return [OutgoingMessage(chat_id, outcome.text, keyboard)]


    def _reset_plan_history(self, session) -> None:
        """Забывает темы прошлого плана: смена локации или периода."""
        session.previous_plan_topics = ()
        session.previous_plan_key = None
        session.plan_regen_count = 0

    def _cancel_pending_plan(self, chat_id: int, session) -> list[OutgoingMessage]:
        """Отменяет сохранение, но помнит темы и счётчик перегенераций."""
        topics = session.previous_plan_topics
        plan_key = session.previous_plan_key
        regen_count = session.plan_regen_count
        session.reset()
        session.previous_plan_topics = topics
        session.previous_plan_key = plan_key
        session.plan_regen_count = regen_count
        return [
            OutgoingMessage(
                chat_id,
                "Сохранение отменено. В таблицу ничего не записано.",
                keyboards.main_menu(),
            )
        ]

    def _pending_plan_days(self, session) -> int:
        if session.pending_period_start and session.pending_period_end:
            return max(
                1,
                (session.pending_period_end - session.pending_period_start).days + 1,
            )
        return 7

    def _plan_regen_request(self, instruction: str) -> tuple[bool, str]:
        """Фраза просит перегенерировать план? Возвращает флаг и пожелание."""
        normalized = " ".join(
            str(instruction or "").lower().replace("ё", "е").split()
        )
        if not any(
            marker in normalized for marker in PLAN_REGENERATION_MARKERS
        ):
            return False, ""
        if any(marker in normalized for marker in PLAN_SLOT_EDIT_MARKERS):
            return False, ""
        wish = normalized
        for marker in sorted(
            PLAN_REGENERATION_MARKERS, key=len, reverse=True
        ):
            wish = wish.replace(marker, " ")
        wish = re.sub(r"[^0-9a-zа-я]+", " ", wish)
        words = [
            word
            for word in wish.split()
            if word not in PLAN_WISH_NOISE
        ]
        return True, " ".join(words).strip()

    def _run_plan(
        self,
        chat_id: int,
        session,
        days: int,
        *,
        is_regen: bool = False,
        plan_key: tuple | None = None,
        extra_instruction: str = "",
    ) -> list[OutgoingMessage]:
        """Показывает план и предлагает сохранить его в лист 12."""
        start = self._today()
        session.pending_period_start = start
        session.pending_period_end = start + timedelta(days=days - 1)
        current_key = plan_key or (session.location_id, start, days)
        same_request = session.previous_plan_key == current_key
        if (
            is_regen
            and same_request
            and session.plan_regen_count >= MAX_PLAN_REGENERATIONS
        ):
            return [
                OutgoingMessage(
                    chat_id,
                    "Лимит перегенераций исчерпан, измените период или отмените план",
                    keyboards.plan_retry_actions(),
                )
            ]
        previous_topics: tuple[str, ...] = ()
        regen_nonce = 0
        if same_request:
            previous_topics = tuple(session.previous_plan_topics)
            # Перегенерация всегда идёт мимо кеша: nonce 1, 2, 3, ...
            regen_nonce = session.plan_regen_count + 1 if is_regen else 0
        try:
            reply = self.assistant.plan(
                session.location_id,
                start,
                days,
                previous_topics=previous_topics,
                regen_nonce=regen_nonce,
                extra_instruction=extra_instruction,
            )
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"{STATUS_FIX}: не удалось получить план.\n{exc}",
                    keyboards.plan_retry_actions(),
                )
            ]

        fact_issues = [
            issue
            for issue in reply.issues
            if issue.code in {"no_facts", "location_facts_missing"}
        ]
        critical_issues = [issue for issue in reply.issues if issue.critical]
        warning_issues = [issue for issue in reply.issues if issue.severity == "warning"]

        drafts = list(getattr(reply, "plan_drafts", ()) or ())
        parse_error = ""
        if not drafts:
            try:
                drafts = parse_plan_reply(
                    reply.text,
                    location_id=session.location_id,
                    start=start,
                    days=days,
                )
            except Exception as exc:
                parse_error = str(exc)

        session.pending_period_start = start
        session.pending_period_end = start + timedelta(days=days - 1)
        session.pending_plans = tuple(drafts)
        topics = tuple(
            " ".join(str(draft.topic).split())
            for draft in drafts
            if str(draft.topic).strip()
        )[:MAX_PREVIOUS_TOPICS_IN_SESSION]
        session.previous_plan_topics = topics
        session.previous_plan_key = current_key
        session.plan_regen_count = (
            session.plan_regen_count + 1 if same_request else 0
        )

        text = (
            self._format_plan_drafts(drafts)
            if drafts
            else format_reply(reply, include_issues=False)
        )

        if critical_issues:
            text += (
                "\n\nПлан не записан: есть критические замечания. "
                "Исправьте план или перегенерируйте."
            )
            if fact_issues:
                text += (
                    "\nСохранение недоступно: в базе знаний нет профиля локации "
                    "или подтверждённых фактов."
                )
            text += "\n\nКритические замечания:\n" + "\n".join(
                self._issue_line(issue) for issue in critical_issues[:10]
            )
            if warning_issues:
                text += "\n\nПредупреждения:\n" + "\n".join(
                    self._issue_line(issue) for issue in warning_issues[:10]
                )
            session.awaiting_plan_confirmation = False
            session.awaiting_plan_edit = False
            session.pending_conflicts = ()
            session.pending_plan_issues = tuple(critical_issues) + tuple(
                warning_issues
            )
            return [
                OutgoingMessage(
                    chat_id, text, keyboards.plan_retry_actions()
                )
            ]

        if not drafts:
            text += (
                "\n\nПлан не записан: не удалось разобрать план. "
                f"{parse_error}".rstrip()
            )
            session.awaiting_plan_confirmation = False
            session.awaiting_plan_edit = False
            session.pending_conflicts = ()
            session.pending_plan_issues = tuple(warning_issues)
            return [
                OutgoingMessage(
                    chat_id, text, keyboards.plan_retry_actions()
                )
            ]

        session.awaiting_plan_confirmation = True
        session.awaiting_plan_edit = False
        session.pending_conflicts = ()
        session.pending_plan_issues = tuple(warning_issues)
        text += (
            f"\n\nГотово к сохранению: {len(drafts)} строк. "
            "Нажмите «Сохранить план» или напишите «сохрани план»."
        )
        if warning_issues:
            text += "\n\nПредупреждения:\n" + "\n".join(
                self._issue_line(issue) for issue in warning_issues[:10]
            )
        keyboard = keyboards.plan_actions()

        parts = split_message(text)
        messages = [OutgoingMessage(chat_id, part) for part in parts]
        messages[-1] = OutgoingMessage(chat_id, messages[-1].text, keyboard)
        return messages

    def _issue_line(self, issue) -> str:
        fragment = getattr(issue, "fragment", "") or getattr(issue, "evidence", "")
        line = f"- {issue.code}: {issue.message}"
        if fragment:
            line += f" — фраза: «{fragment}»"
        return line

    def _format_plan_drafts(self, drafts) -> str:
        lines = ["Контент-план:"]
        for index, draft in enumerate(drafts, start=1):
            topic = " ".join(str(draft.topic).split()) or "—"
            idea = " ".join(str(draft.idea).split())
            line = (
                f"{index}. {draft.date} · {draft.day_of_week} · "
                f"{draft.format} · {topic}"
            )
            if idea:
                line += f" — {idea}"
            free_slots = " ".join(str(getattr(draft, "free_slots", "")).split())
            if free_slots:
                line += f" (свободные окошки: {free_slots})"
            lines.append(line)
        return "\n".join(lines)

    def _edit_pending_plan(
        self, chat_id: int, session, instruction: str
    ) -> list[OutgoingMessage]:
        if not session.pending_plans:
            return [
                OutgoingMessage(chat_id, "Нет плана для правки.", keyboards.main_menu())
            ]
        is_regen, wish = self._plan_regen_request(instruction)
        if is_regen:
            if not session.mode or not session.location_id:
                return [
                    OutgoingMessage(chat_id, "Выберите режим и локацию заново.")
                ]
            return self._run_plan(
                chat_id,
                session,
                self._pending_plan_days(session),
                is_regen=True,
                extra_instruction=wish,
            )
        llm = (
            self._plan_edit_llm_factory()
            if self._plan_edit_llm_factory is not None
            else None
        )
        start = session.pending_period_start or self._today()
        end = session.pending_period_end or start
        days = max(1, (end - start).days + 1)
        facts = None
        try:
            facts_factory = self._facts_factory or collect_facts
            facts = facts_factory(
                session.location_id or "", platform="Telegram"
            )
        except Exception:
            logger.warning(
                "Факты для правки плана недоступны.", exc_info=True
            )
            facts = None
        try:
            edited = apply_plan_edit(
                session.pending_plans,
                instruction,
                llm=llm,
                facts=facts,
                location_id=session.location_id or "",
            )
        except PlanNoChangeError as exc:
            session.awaiting_plan_edit = False
            keyboard = (
                keyboards.plan_actions()
                if session.awaiting_plan_confirmation
                else keyboards.plan_retry_actions()
            )
            return [OutgoingMessage(chat_id, str(exc), keyboard)]
        except PlanEditError as exc:
            session.awaiting_plan_edit = True
            return [
                OutgoingMessage(
                    chat_id,
                    f"Правка не применена: {exc}",
                    keyboards.plan_retry_actions(),
                )
            ]

        issues = validate_plan_drafts(
            edited,
            location_id=session.location_id or "",
            start=start,
            days=days,
            facts=facts,
            stock_markers=supply_confirmation_markers_for_location(
                session.location_id or ""
            ),
        )
        critical = [issue for issue in issues if issue.critical]
        warnings = [issue for issue in issues if issue.severity == "warning"]
        session.pending_plans = tuple(edited)
        session.pending_plan_issues = tuple(issues)
        session.pending_conflicts = ()
        session.awaiting_plan_edit = False
        session.previous_plan_topics = tuple(
            " ".join(str(draft.topic).split())
            for draft in edited
            if str(draft.topic).strip()
        )[:MAX_PREVIOUS_TOPICS_IN_SESSION]
        text = self._format_plan_drafts(edited)
        if critical:
            session.awaiting_plan_confirmation = False
            text += "\n\nПлан не записан: есть критические замечания.\n"
            text += "\n".join(self._issue_line(issue) for issue in critical[:10])
            if warnings:
                text += "\n\nПредупреждения:\n" + "\n".join(
                    self._issue_line(issue) for issue in warnings[:10]
                )
            return [
                OutgoingMessage(
                    chat_id, text, keyboards.plan_retry_actions()
                )
            ]
        session.awaiting_plan_confirmation = True
        text += "\n\nПравка применена. Готово к сохранению."
        if warnings:
            text += "\n\nПредупреждения:\n" + "\n".join(
                self._issue_line(issue) for issue in warnings[:10]
            )
        return [OutgoingMessage(chat_id, text, keyboards.plan_actions())]

    def _save_pending_plan(
        self, chat_id: int, session
    ) -> list[OutgoingMessage]:
        if not session.pending_plans or not session.awaiting_plan_confirmation:
            return [
                OutgoingMessage(
                    chat_id,
                    "Нет плана для сохранения. Сначала сформируйте контент-план.",
                    keyboards.main_menu(),
                )
            ]
        try:
            writer = self._writer_factory()
            outcome = writer.append_plans(session.pending_plans)
        except PlanDateConflictError as exc:
            session.pending_conflicts = tuple(exc.conflicts)
            dates = ", ".join(
                f"{item.date} / {item.location_id}" for item in exc.conflicts
            )
            return [
                OutgoingMessage(
                    chat_id,
                    "На эти даты уже есть план с другим plan_id:\n"
                    + dates
                    + "\nВыберите: заменить, пропустить или отменить.",
                    keyboards.plan_conflict_actions(),
                )
            ]
        except SheetsError as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось сохранить план: {exc}\n"
                    "План остался в сессии — можно повторить.",
                    keyboards.plan_actions(),
                )
            ]
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось сохранить план: {exc}",
                    keyboards.plan_actions(),
                )
            ]

        session.reset()
        return [
            OutgoingMessage(
                chat_id,
                f"План сохранён в лист 12. Создано: {len(outcome.created)}, "
                f"пропущено дублей: {len(outcome.skipped)}, "
                f"проверено чтением: {'да' if outcome.verified else 'нет'}.",
                keyboards.main_menu(),
            )
        ]

    def _resolve_plan_conflicts(
        self, chat_id: int, session, action: str
    ) -> list[OutgoingMessage]:
        if action == "cancel":
            return self._cancel_pending_plan(chat_id, session)
        if not session.pending_conflicts:
            return self._save_pending_plan(chat_id, session)

        if action == "replace":
            try:
                writer = self._writer_factory()
                writer.delete_plans(
                    [item.existing_plan_id for item in session.pending_conflicts]
                )
            except Exception as exc:
                return [
                    OutgoingMessage(
                        chat_id,
                        f"Не удалось заменить конфликтные даты: {exc}",
                        keyboards.plan_conflict_actions(),
                    )
                ]
            session.pending_conflicts = ()
            return self._save_pending_plan(chat_id, session)

        if action == "skip":
            blocked = {
                (item.location_id, item.date)
                for item in session.pending_conflicts
            }
            drafts = [
                draft
                for draft in session.pending_plans
                if (draft.location_id, draft.date) not in blocked
            ]
            if not drafts:
                session.reset()
                return [
                    OutgoingMessage(
                        chat_id,
                        "Все строки плана конфликтуют с существующими. "
                        "Ничего не записано.",
                        keyboards.main_menu(),
                    )
                ]
            try:
                writer = self._writer_factory()
                outcome = writer.append_plans(drafts)
            except Exception as exc:
                return [
                    OutgoingMessage(
                        chat_id,
                        f"Не удалось сохранить план: {exc}",
                        keyboards.plan_conflict_actions(),
                    )
                ]
            session.reset()
            return [
                OutgoingMessage(
                    chat_id,
                    "Сохранено без конфликтных дат. Создано: "
                    f"{len(outcome.created)}, пропущено: {len(outcome.skipped)}.",
                    keyboards.main_menu(),
                )
            ]

        return [
            OutgoingMessage(
                chat_id,
                "Неизвестное действие.",
                keyboards.main_menu(),
            )
        ]

    def _has_plan(self, location_id: str) -> bool:
        """Проверяет, есть ли сохранённый план для локации в локальном реестре."""
        registry = getattr(self.assistant, "registry", None)
        if registry is None:
            return False
        try:
            return any(
                same_location(plan.get("location_id"), location_id)
                for plan in registry.plans(limit=50)
            )
        except Exception:
            logger.warning("Реестр планов недоступен.", exc_info=True)
            return False

    def _draft_request_needs_clarification(self, text: str, location_id: str) -> bool:
        """Запрос не покрыт базой: уточнение задаём раньше вопроса о визуале."""
        from ..content import facts as facts_module

        original = facts_module.assess_request_coverage
        # Внешние/тестовые ассистенты без коллекции не проверяем глобальным поиском.
        if assess_request_coverage is original and not hasattr(
            self._assistant, "_collection"
        ):
            return False
        try:
            coverage = assess_request_coverage(
                text, location_id, collection=self._collection()
            )
        except Exception:
            logger.warning(
                "Проверка покрытия запроса недоступна.", exc_info=True
            )
            return False
        return not bool(getattr(coverage, "covered", True))

    def _clarification_known_names(self, location_id: str) -> list[str]:
        facts_factory = self._facts_factory or collect_facts
        try:
            facts = facts_factory(location_id, platform="Telegram")
        except Exception:
            logger.warning(
                "Названия позиций для уточнения недоступны.", exc_info=True
            )
            return []
        return list(facts.entity_names())

    def _handle_clarification_callback(
        self, chat_id: int, session, data: str
    ) -> list[OutgoingMessage]:
        if data == "clar:cancel":
            session.reset()
            return [
                OutgoingMessage(
                    chat_id,
                    "Уточнение отменено. Выберите режим и локацию.",
                    keyboards.main_menu(),
                )
            ]
        if not data.startswith("clar:use:"):
            return [
                OutgoingMessage(
                    chat_id, "Неизвестная команда.", keyboards.main_menu()
                )
            ]
        pending = session.pending_clarification
        if not pending:
            return [
                OutgoingMessage(
                    chat_id,
                    "Уточнение уже не активно.",
                    keyboards.main_menu(),
                )
            ]
        matches = list(pending.get("matches") or ())
        try:
            index = int(data.split(":", 2)[2])
        except (IndexError, ValueError):
            index = -1
        if index < 0 or index >= len(matches):
            return [
                OutgoingMessage(
                    chat_id,
                    "Уточнение уже не активно.",
                    keyboards.clarification_actions(matches),
                )
            ]
        chosen = str(matches[index])
        session.pending_clarification = None
        session.awaiting_text = True
        return self._start_clarification_generation(chat_id, session, chosen)

    def _resolve_clarification_text(
        self, chat_id: int, session, text: str
    ) -> list[OutgoingMessage]:
        pending = session.pending_clarification or {}
        matches = list(pending.get("matches") or ())
        normalized = " ".join(
            str(text or "").lower().replace("ё", "е").split()
        )
        if normalized in {"отмена", "отменить", "нет", "не надо", "cancel"}:
            session.reset()
            return [
                OutgoingMessage(
                    chat_id,
                    "Уточнение отменено. Выберите режим и локацию.",
                    keyboards.main_menu(),
                )
            ]
        confirmed = normalized in {
            "да",
            "подтверждаю",
            "подверждаю",
            "верно",
            "ок",
            "хорошо",
        } or normalized.startswith(("подтвержд", "подвержд"))
        chosen = ""
        if confirmed and matches:
            chosen = str(matches[0])
        elif not confirmed:
            answer_norm = normalize_name(text)
            location_id = str(session.location_id or "")
            known = [*matches, *self._clarification_known_names(location_id)]
            candidates = list(
                dict.fromkeys(str(name) for name in known if str(name).strip())
            )
            for candidate in matches:
                if answer_norm and answer_norm == normalize_name(candidate):
                    chosen = str(candidate)
                    break
            if not chosen:
                for candidate in candidates:
                    if names_match(text, candidate):
                        chosen = candidate
                        break
        if not chosen:
            return [
                OutgoingMessage(
                    chat_id,
                    "Уточните запрос: выберите позицию из базы или напишите её название.",
                    keyboards.clarification_actions(matches),
                )
            ]
        session.pending_clarification = None
        session.awaiting_text = True
        return self._start_clarification_generation(chat_id, session, chosen)

    def _start_clarification_generation(
        self, chat_id: int, session, chosen: str
    ) -> list[OutgoingMessage]:
        mode = session.mode
        location_id = session.location_id
        if not mode or not location_id:
            session.reset()
            return [
                OutgoingMessage(
                    chat_id,
                    "Сначала выберите режим и локацию.",
                    keyboards.main_menu(),
                )
            ]
        if mode == "draft":
            if self._visual_gate and not session.visual_mode:
                return self._ask_visual_question(
                    chat_id,
                    session,
                    action="draft",
                    location_id=location_id,
                    text=chosen,
                )
            return self._run(
                chat_id,
                lambda: self.assistant.draft(location_id, chosen, DRAFT_VARIANTS),
                session,
                request_text=chosen,
            )
        if mode == "quick":
            return self._run(
                chat_id,
                lambda: self.assistant.quick(location_id, chosen),
                session,
                request_text=chosen,
            )
        if mode == "post":
            return self._handle_post_request(
                chat_id, session, location_id, chosen
            )
        if mode == "ideas":
            return self._dispatch(chat_id, "ideas", location_id, chosen)
        return self._dispatch(chat_id, mode, location_id, chosen)

    def _dispatch(
        self,
        chat_id: int,
        mode: str,
        location_id: str,
        text: str,
    ) -> list[OutgoingMessage]:
        if mode == "ideas":
            stripped = text.strip()
            if stripped in {"-", "—", ""} and not self._has_plan(location_id):
                return [
                    OutgoingMessage(
                        chat_id, NO_PLAN_TEXT, keyboards.no_plan_menu()
                    )
                ]
            source_plan = None if stripped in {"-", "—", ""} else text
            call = lambda: self.assistant.ideas(location_id, source_plan=source_plan)
        elif mode == "quick":
            call = lambda: self.assistant.quick(location_id, text)
        elif mode == "draft":
            draft_session = self._sessions.get(chat_id)
            # Дата («на завтра», «на 19 декабря») в «Черновике поста» выбирает
            # строку контент-плана на эту дату — как в «Готовом посте».
            if detect_post_request(text, today=self._today()).kind == POST_SOURCE_PLAN:
                return self._handle_post_request(
                    chat_id, draft_session, location_id, text
                )
            if self._visual_gate and not draft_session.visual_mode:
                if self._draft_request_needs_clarification(text, location_id):
                    return self._run(
                        chat_id,
                        lambda: self.assistant.draft(
                            location_id, text, DRAFT_VARIANTS
                        ),
                        draft_session,
                        request_text=text,
                    )
                return self._ask_visual_question(
                    chat_id,
                    draft_session,
                    action="draft",
                    location_id=location_id,
                    text=text,
                )
            call = lambda: self.assistant.draft(location_id, text, DRAFT_VARIANTS)
        elif mode == "check":
            call = lambda: self.assistant.check(location_id, text)
        elif mode == "post":
            return self._handle_post_request(
                chat_id, self._sessions.get(chat_id), location_id, text
            )
        elif mode == "plan":
            call = lambda: self.assistant.plan(location_id, self._today(), 7)
        else:
            return [
                OutgoingMessage(chat_id, "Неизвестный режим.", keyboards.main_menu())
            ]
        return self._run(
            chat_id,
            call,
            self._sessions.get(chat_id),
            request_text=text,
        )

    def _run(
        self,
        chat_id: int,
        call,
        session,
        *,
        request_text: str = "",
    ) -> list[OutgoingMessage]:
        try:
            reply = call()
        except Exception as exc:  # сеть, модель, база знаний
            return [
                OutgoingMessage(
                    chat_id,
                    f"{STATUS_FIX}: не удалось получить ответ.\n{exc}",
                    keyboards.after_reply_menu(),
                )
            ]

        clarification = getattr(reply, "mode", "") == "clarification"
        matches: tuple[str, ...] = ()
        if clarification:
            matches = _clarification_matches(reply)
            session.pending_clarification = {
                "idea": str(request_text or ""),
                "matches": matches,
            }
            session.awaiting_text = True
        else:
            session.reset()
        parts = split_message(format_reply(reply))
        messages = [OutgoingMessage(chat_id, part) for part in parts]
        last_keyboard = (
            keyboards.clarification_actions(matches)
            if clarification
            else keyboards.after_reply_menu()
        )
        messages[-1] = OutgoingMessage(
            chat_id, messages[-1].text, last_keyboard
        )
        return messages


"""Определение источника основы поста: строка плана или идея."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ..config import PROJECT_TIMEZONE
from ..knowledge.locations import plan_location_matches
from .dates import (
    DAY_AFTER_TOMORROW_PHRASES,
    MONTHS_GENITIVE,
    TOMORROW_PHRASES,
    TODAY_PHRASES,
    normalize_date_text,
    project_today,
    resolve_date,
)
from .safety import FREE_SLOTS_FORMAT
from .validators import WEEKDAY_NAMES

POST_SOURCE_PLAN = "plan"
POST_SOURCE_IDEA = "idea"
POST_SOURCE_UNSUPPORTED = "unsupported"
ROW_STATUS_DRAFT = "draft"
ROW_STATUS_APPROVED = "approved"
FREE_SLOTS_TOPIC = "Свободные окна"
# Слова-названия режимов и локаций: не тема поста, а служебный контекст.
MODE_WORDS = frozenset(
    {
        "готовый",
        "готовая",
        "готовое",
        "готовые",
        "готового",
        "готовым",
        "черновик",
        "черновика",
        "черновику",
        "черновике",
        "черновиком",
        "черновики",
        "драфт",
        "набросок",
        "вариант",
        "варианты",
    }
)
# Основы названий локаций («Точка Красоты», «Жидкий хлеб», деревни).
LOCATION_WORD_STEMS = (
    "точк",
    "красот",
    "салон",
    "жидк",
    "хлеб",
    "лукьянов",
    "скрипов",
)
NEXT_PHRASES = {
    "следующий пост",
    "следующий",
    "ближайший пост",
    "пост следующий",
}
# Служебные слова запроса «сделай пост по плану»: если после их удаления
# остаётся только указание дня, запрос трактуется как «пост по плану», а не
# как тема. Это языковые слова, а не бизнес-данные.
SERVICE_WORDS = frozenset(
    {
        "на",
        "по",
        "в",
        "с",
        "к",
        "для",
        "мне",
        "нужен",
        "нужна",
        "нужно",
        "нужны",
        "сделай",
        "сделать",
        "сделаем",
        "сделайте",
        "сформируем",
        "подготовим",
        "давай",
        "давайте",
        "дайте",
        "дай",
        "хочу",
        "хотим",
        "надо",
        "можно",
        "подготовь",
        "подготовить",
        "опубликуй",
        "опубликовать",
        "выложи",
        "выложить",
        "сформируй",
        "сформировать",
        "составь",
        "составить",
        "пожалуйста",
        "план",
        "плана",
        "плану",
        "плане",
        "планом",
        "планы",
        "планов",
        "пост",
        "поста",
        "посту",
        "посте",
        "постом",
        "посты",
        "постов",
        "сегодня",
        "сегодняшний",
        "сегодняшняя",
        "сегодняшнее",
        "сегодняшние",
        "сегодняшнего",
        "завтра",
        "завтрашний",
        "завтрашняя",
        "завтрашнее",
        "завтрашние",
        "завтрашнего",
    }
)
_TODAY_STEM = "сегодня"
_TOMORROW_STEM = "завтра"
_AFTER_TOMORROW_STEM = "послезавтра"
PUB_ID_PATTERN = re.compile(r"^\s*pub[-_]", re.IGNORECASE)


@dataclass(frozen=True)
class PostRequest:
    """Разобранный запрос режима «Готовый пост»."""

    kind: str
    date: date | None = None
    follow_next: bool = False
    idea: str = ""
    raw: str = ""


def _normalize(text: object) -> str:
    return " ".join(str(text or "").lower().replace("ё", "е").split())


def parse_target_date(text: str, *, today: date):
    """Дата из фраз «сегодня», «завтра», «послезавтра», «на 11 декабря», «11.12.2026»."""
    return resolve_date(text, today=today)


def request_date_from_text(
    text: str,
    *,
    today: date,
    next_date: date | None = None,
) -> date:
    """Дата из текста запроса или идеи тем же разбором, что и запрос по плану.

    Понимает «на завтра», «завтра», «послезавтра», «на 11 декабря»,
    «11.12.2026», «следующий пост». Без даты возвращает ``today``.
    """
    normalized = normalize_date_text(text)
    if not normalized:
        return today
    candidates: list[str] = []
    if re.search(r"\bпослезавтра\b", normalized):
        candidates.append("послезавтра")
    if re.search(r"\bзавтра\b", normalized):
        candidates.append("на завтра")
    if re.search(r"\bсегодня\b", normalized):
        candidates.append("сегодня")
    named = re.search(
        r"(?:^|\s)(?:на\s+)?(\d{1,2}\s+[а-я]+(?:\s+\d{4})?)(?:\s|$)",
        normalized,
    )
    if named:
        candidates.append(f"на {named.group(1)}")
    numeric = re.search(
        r"(?<!\d)(\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?)(?!\d)",
        normalized,
    )
    if numeric:
        candidates.append(numeric.group(1))
    for candidate in candidates:
        target = parse_target_date(candidate, today=today)
        if target is not None:
            return target
    if any(phrase in normalized for phrase in NEXT_PHRASES) or "следующий пост" in normalized:
        return next_date or today
    return today


def _plan_date_from_service_words(normalized: str, *, today: date):
    """Дата для запроса «по плану», если содержательной идеи в нём нет.

    «на сегодня по плану», «пост на завтра», «план на сегодня», «сделай пост
    на завтра» → дата. Если остались слова темы («на сегодня про креветки»),
    возвращается ``None``: это идея, а не запрос по плану.
    """
    tokens = re.findall(r"[а-яa-z0-9.]+", normalized)
    if not tokens:
        return None
    offset: int | None = None
    content: list[str] = []
    for token in tokens:
        if token.startswith(_AFTER_TOMORROW_STEM):
            offset = 2
            continue
        if token.startswith(_TODAY_STEM):
            offset = 0
            continue
        if token.startswith(_TOMORROW_STEM):
            offset = 1
            continue
        if token in SERVICE_WORDS or token in MODE_WORDS:
            continue
        if token.startswith(LOCATION_WORD_STEMS):
            continue
        content.append(token)
    if offset is not None and not content:
        return today + timedelta(days=offset)
    if not content:
        return None
    return parse_target_date(" ".join(content), today=today)


def detect_post_request(text: str, *, today: date) -> PostRequest:
    """Определяет: пусто/план/дата, идея или неподдерживаемый pub-…."""
    raw = str(text or "").strip()
    normalized = _normalize(raw)
    if not normalized:
        return PostRequest(kind=POST_SOURCE_PLAN, date=today, raw=raw)
    if PUB_ID_PATTERN.match(normalized):
        return PostRequest(kind=POST_SOURCE_UNSUPPORTED, raw=raw)
    if normalized in NEXT_PHRASES:
        return PostRequest(kind=POST_SOURCE_PLAN, follow_next=True, raw=raw)
    target = parse_target_date(normalized, today=today)
    if target is not None:
        return PostRequest(kind=POST_SOURCE_PLAN, date=target, raw=raw)
    target = _plan_date_from_service_words(normalized, today=today)
    if target is not None:
        return PostRequest(kind=POST_SOURCE_PLAN, date=target, raw=raw)
    return PostRequest(kind=POST_SOURCE_IDEA, idea=raw, raw=raw)


def _row_location_matches(row: dict, location_id: str) -> bool:
    value = str(row.get("location_id", "")).strip()
    if not value:
        return False
    return plan_location_matches(value, location_id)


def rows_for_date(rows, location_id: str, target: date):
    """Строки листа 12 на дату и локацию (только чтение)."""
    iso = target.isoformat()
    return [
        dict(row)
        for row in rows
        if _row_location_matches(row, location_id)
        and str(row.get("date", "")).strip() == iso
    ]


def _row_date(row: dict) -> date | None:
    """Дата строки листа 12 (ISO) или ``None``, если поле некорректно."""
    try:
        return date.fromisoformat(str(row.get("date", "")).strip())
    except ValueError:
        return None


def draft_rows(rows, location_id: str, today: date) -> list[dict]:
    """Draft-строки листа 12 локации с датой не в прошлом.

    Для режима «Черновик поста»: строки в прошлом скрыты и не могут стать
    выбором по умолчанию; порядок — по дате, затем по ``plan_id``.
    """
    candidates = []
    for row in rows:
        if not _row_location_matches(row, location_id):
            continue
        if str(row.get("status", "")).strip().lower() != ROW_STATUS_DRAFT:
            continue
        row_date = _row_date(row)
        if row_date is None or row_date < today:
            continue
        candidates.append((row_date, str(row.get("plan_id", "")), dict(row)))
    candidates.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in candidates]


def next_row(rows, location_id: str, today: date):
    """Ближайшая будущая draft-строка локации; approved пропускается."""
    candidates = []
    for row in rows:
        if not _row_location_matches(row, location_id):
            continue
        status = str(row.get("status", "")).strip().lower()
        if status not in {"", ROW_STATUS_DRAFT}:
            continue
        row_date = _row_date(row)
        if row_date is None or row_date < today:
            continue
        candidates.append((row_date, str(row.get("plan_id", "")), dict(row)))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def build_idea_row(
    location_id: str,
    idea: str,
    *,
    date_value: date,
    format_name: str = "",
) -> dict:
    """Синтетическая строка для идеи: в листы не пишется, plan_id пустой."""
    iso = date_value.isoformat()
    return {
        "plan_id": "",
        "location_id": location_id,
        "period_start": iso,
        "period_end": iso,
        "date": iso,
        "day_of_week": WEEKDAY_NAMES[date_value.weekday()],
        "format": format_name,
        "topic": " ".join(str(idea).split()),
        "idea": "",
        "free_slots": "",
        "status": ROW_STATUS_DRAFT,
        "publication_id": "",
        "notes": "",
    }


def build_free_slots_row(
    location_id: str,
    *,
    date_value: date,
    free_slots_text: str,
    format_name: str = "",
    source_label: str = "",
    source_key: str = "",
) -> dict:
    """Строка-основание для публикации «Свободные окошки» из отчёта по занятости.

    В листы не пишется: ``plan_id`` пустой. ``free_slots`` хранит подтверждённые
    окна — по ним Content Quality Gate сверяет время в тексте публикации.
    ``source_label`` — человекочитаемый источник слотов («YClients» или «файл
    расписания»): он добавляется строкой-основанием, чтобы CQG видел, откуда
    взяты времена. ``source_key`` (``yclients``/``file``) — машинный код для
    сверки подтверждений.
    """
    iso = date_value.isoformat()
    windows = str(free_slots_text or "").strip()
    label = " ".join(str(source_label or "").split())
    row = {
        "plan_id": "",
        "location_id": location_id,
        "period_start": iso,
        "period_end": iso,
        "date": iso,
        "day_of_week": WEEKDAY_NAMES[date_value.weekday()],
        "format": format_name or FREE_SLOTS_FORMAT,
        "topic": FREE_SLOTS_TOPIC,
        "idea": " ".join(windows.split()),
        "free_slots": windows,
        "status": ROW_STATUS_DRAFT,
        "publication_id": "",
        "notes": "",
    }
    if label:
        note = f"Источник слотов: {label}."
        row["idea"] = f"{row['idea']}\n{note}".strip()
    if source_key:
        row["slots_source"] = str(source_key).strip()
    return row

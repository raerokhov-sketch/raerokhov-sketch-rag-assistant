"""Определение источника основы поста: строка плана или идея."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ..config import PROJECT_TIMEZONE
from ..knowledge.locations import parse_locations
from .validators import WEEKDAY_NAMES

POST_SOURCE_PLAN = "plan"
POST_SOURCE_IDEA = "idea"
POST_SOURCE_UNSUPPORTED = "unsupported"
ROW_STATUS_DRAFT = "draft"
ROW_STATUS_APPROVED = "approved"
PAST_DATE_GRACE_DAYS = 0

MONTHS_GENITIVE = {
    1: "января",
    2: "февраля",
    3: "марта",
    4: "апреля",
    5: "мая",
    6: "июня",
    7: "июля",
    8: "августа",
    9: "сентября",
    10: "октября",
    11: "ноября",
    12: "декабря",
}
TODAY_PHRASES = {
    "",
    "по плану",
    "план",
    "на сегодня",
    "сегодня",
    "пост по плану",
    "пост на сегодня",
    "по плану на сегодня",
}
TOMORROW_PHRASES = {
    "на завтра",
    "завтра",
    "пост на завтра",
    "по плану на завтра",
}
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
PUB_ID_PATTERN = re.compile(r"^\s*pub[-_]", re.IGNORECASE)
_NAME_DATE_PATTERNS = (
    re.compile(r"^на\s+(\d{1,2})\s+([а-яё]+)(?:\s+(\d{4}))?$"),
    re.compile(r"^(\d{1,2})\s+([а-яё]+)(?:\s+(\d{4}))?$"),
)
_NUMERIC_DATE_PATTERNS = (
    re.compile(r"^на\s+(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?$"),
    re.compile(r"^(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?$"),
)


@dataclass(frozen=True)
class PostRequest:
    """Разобранный запрос режима «Готовый пост»."""

    kind: str
    date: date | None = None
    follow_next: bool = False
    idea: str = ""
    raw: str = ""


def project_today(now=None) -> date:
    """Сегодняшняя дата в часовом поясе проекта."""
    zone = ZoneInfo(PROJECT_TIMEZONE)
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(zone).date()


def _normalize(text: object) -> str:
    return " ".join(str(text or "").lower().replace("ё", "е").split())


def _month_number(name: str):
    for number, title in MONTHS_GENITIVE.items():
        if title == name:
            return number
    return None


def _make_date(day: int, month: int, year, today: date):
    if day < 1 or day > 31 or month < 1 or month > 12:
        return None
    try:
        candidate = date(year if year else today.year, month, day)
    except ValueError:
        return None
    if year is None and candidate < today - timedelta(days=PAST_DATE_GRACE_DAYS):
        try:
            candidate = date(today.year + 1, month, day)
        except ValueError:
            return None
    return candidate


def parse_target_date(text: str, *, today: date):
    """Дата из фраз «сегодня», «завтра», «на 11 декабря», «11.12.2026»."""
    normalized = _normalize(text)
    if normalized in TODAY_PHRASES:
        return today
    if normalized in TOMORROW_PHRASES:
        return today + timedelta(days=1)
    for pattern in _NAME_DATE_PATTERNS:
        match = pattern.fullmatch(normalized)
        if match is None:
            continue
        day = int(match.group(1))
        month = _month_number(match.group(2))
        if month is None:
            return None
        year = int(match.group(3)) if match.group(3) else None
        return _make_date(day, month, year, today)
    for pattern in _NUMERIC_DATE_PATTERNS:
        match = pattern.fullmatch(normalized)
        if match is None:
            continue
        day = int(match.group(1))
        month = int(match.group(2))
        year = int(match.group(3)) if match.group(3) else None
        return _make_date(day, month, year, today)
    return None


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
        if token.startswith(_TODAY_STEM):
            offset = 0
            continue
        if token.startswith(_TOMORROW_STEM):
            offset = 1
            continue
        if token in SERVICE_WORDS:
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
    if value == location_id:
        return True
    return location_id in parse_locations(value)


def rows_for_date(rows, location_id: str, target: date):
    """Строки листа 12 на дату и локацию (только чтение)."""
    iso = target.isoformat()
    return [
        dict(row)
        for row in rows
        if _row_location_matches(row, location_id)
        and str(row.get("date", "")).strip() == iso
    ]


def next_row(rows, location_id: str, today: date):
    """Ближайшая будущая draft-строка локации; approved пропускается."""
    candidates = []
    for row in rows:
        if not _row_location_matches(row, location_id):
            continue
        status = str(row.get("status", "")).strip().lower()
        if status not in {"", ROW_STATUS_DRAFT}:
            continue
        try:
            row_date = date.fromisoformat(str(row.get("date", "")).strip())
        except ValueError:
            continue
        if row_date < today:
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

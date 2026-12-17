"""Единый разбор дат для бота и контента (часовой пояс Europe/Moscow)."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ..config import PROJECT_TIMEZONE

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
MONTHS_BY_NAME = {title: number for number, title in MONTHS_GENITIVE.items()}
PAST_DATE_GRACE_DAYS = 0

TODAY_PHRASES = frozenset(
    {
        "",
        "сегодня",
        "на сегодня",
        "по плану",
        "план",
        "пост по плану",
        "пост на сегодня",
        "по плану на сегодня",
    }
)
TOMORROW_PHRASES = frozenset(
    {"завтра", "на завтра", "пост на завтра", "по плану на завтра"}
)
DAY_AFTER_TOMORROW_PHRASES = frozenset({"послезавтра", "на послезавтра"})

_NAME_DATE = re.compile(r"^(?:на\s+)?(\d{1,2})\s+([а-я]+)(?:\s+(\d{4}))?$")
_NUMERIC_DATE = re.compile(
    r"^(?:на\s+)?(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2,4}))?$"
)
_PUNCTUATION = re.compile(r"[,.!?;:«»\"']+")


def normalize_date_text(text: object) -> str:
    """Нормализует фразу даты: регистр, ё, пунктуация, пробелы."""
    value = str(text or "").lower().replace("ё", "е").replace("\u00a0", " ")
    value = _PUNCTUATION.sub(" ", value)
    return " ".join(value.split())


def project_today(now=None) -> date:
    """Сегодняшняя дата в часовом поясе проекта (Europe/Moscow)."""
    zone = ZoneInfo(PROJECT_TIMEZONE)
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(zone).date()


def _build_date(day: int, month: int, year: int | None, today: date) -> date | None:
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


def _year_value(raw: str | None) -> int | None:
    if not raw:
        return None
    year = int(raw)
    if len(raw) == 2:
        year += 2000
    return year


def _raw_numeric(text: str) -> str:
    """Числовая дата «11.12.2026» / «11/12/2026» до вырезания пунктуации."""
    value = str(text or "").lower().replace(" ", " ")
    value = re.sub(r"[^0-9a-zа-я./-]+", " ", value)
    return " ".join(value.split())


def resolve_date(text: str, *, today: date) -> date | None:
    """Единый разбор даты: сегодня/завтра/послезавтра/«на 11 декабря»/11.12.2026."""
    numeric = _NUMERIC_DATE.fullmatch(_raw_numeric(text))
    if numeric is not None:
        day_text, month_text, year_text = numeric.groups()
        if len(day_text) < 2 and not year_text:
            return None
        return _build_date(
            int(day_text), int(month_text), _year_value(year_text), today
        )
    normalized = normalize_date_text(text)
    if normalized in TODAY_PHRASES:
        return today
    if normalized in TOMORROW_PHRASES:
        return today + timedelta(days=1)
    if normalized in DAY_AFTER_TOMORROW_PHRASES:
        return today + timedelta(days=2)
    named = _NAME_DATE.fullmatch(normalized)
    if named is not None:
        month = MONTHS_BY_NAME.get(named.group(2))
        if month is None:
            return None
        return _build_date(
            int(named.group(1)), month, _year_value(named.group(3)), today
        )
    return None

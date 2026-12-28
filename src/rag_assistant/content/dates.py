"""Единый разбор дат для бота и контента (часовой пояс Europe/Moscow)."""

from __future__ import annotations

import re
from dataclasses import dataclass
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


# --- диапазоны и перечисления дат (запуск 12Б-4) -----------------------------
# Максимум дат в одном посте «Свободные окошки»; больше — вежливый отказ.
MAX_POST_DATES = 3
_RELATIVE_OFFSETS = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
_RELATIVE_RANGE = re.compile(
    r"\b(сегодня|завтра|послезавтра)\s*[-–—]\s*(сегодня|завтра|послезавтра)\b"
)
_RELATIVE_WORD = re.compile(r"\b(сегодня|завтра|послезавтра)\b")
_NAMED_RANGE = re.compile(
    r"(?<![\d.])(\d{1,2})\s*[-–—]\s*(\d{1,2})\s+([а-я]+)"
    r"(?:\s+(\d{4}))?(?![\dа-я])"
)
_NAMED_LIST = re.compile(
    r"(?<![\d.])(\d{1,2})(?:\s*,\s*|\s+и\s+)(\d{1,2})"
    r"(?:(?:\s*,\s*|\s+и\s+)(\d{1,2}))?\s+([а-я]+)"
    r"(?:\s+(\d{4}))?(?![\dа-я])"
)
_NAMED_SINGLE = re.compile(
    r"(?<![\d.])(\d{1,2})\s+([а-я]+)(?:\s+(\d{4}))?(?![\dа-я])"
)
_NUMERIC_FIND = re.compile(
    r"(?<![\d.])(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?![\d.])"
)
_BARE_RANGE = re.compile(r"(?<![\d.])(\d{1,2})\s*[-–—]\s*(\d{1,2})(?![\d.а-я])")
_BARE_LIST = re.compile(r"(?<![\d.])(\d{1,2})\s+и\s+(\d{1,2})(?![\d.а-я])")
_SPAN_LIMIT_DAYS = 40


@dataclass(frozen=True)
class DatesResult:
    """Итог разбора списка дат: даты по возрастанию и признак «больше лимита»."""

    dates: tuple[date, ...] = ()
    too_many: bool = False

    @property
    def found(self) -> bool:
        return bool(self.dates) or self.too_many


def _bare_day_date(day: int, today: date) -> date | None:
    """День без месяца («на 29 и 30»): ближайшая будущая дата с этим числом."""
    if not 1 <= day <= 31:
        return None
    year, month = today.year, today.month
    for _ in range(2):
        try:
            candidate = date(year, month, day)
        except ValueError:
            candidate = None
        if candidate is not None and candidate >= today:
            return candidate
        month += 1
        if month > 12:
            month, year = 1, year + 1
    return None


def _day_span(first: date, last_day: int) -> tuple[date, ...]:
    """Даты от ``first`` до дня с номером ``last_day`` включительно."""
    span = [first]
    current = first
    for _ in range(_SPAN_LIMIT_DAYS):
        if current.day == last_day:
            return tuple(span)
        current = current + timedelta(days=1)
        span.append(current)
    return ()


def resolve_dates(
    text: str, *, today: date, max_days: int = MAX_POST_DATES
) -> DatesResult:
    """Список дат из фразы: одиночные даты, диапазоны и перечисления.

    Понимает «сегодня/завтра/послезавтра», «завтра-послезавтра»,
    «сегодня и завтра», «на 29 и 30», «29-30 декабря», «29, 30 и 31 декабря»,
    «на 29.12 и 30.12», «на 11 декабря». Результат — упорядоченные даты по
    возрастанию; если дат больше ``max_days`` — ``too_many=True``.
    """
    work = str(text or "").lower().replace("ё", "е").replace("\u00a0", " ")
    if not work.strip():
        return DatesResult()
    found: list[date] = []

    def add(value: date | None) -> None:
        if value is not None and value not in found:
            found.append(value)

    def mask(match: re.Match) -> str:
        return " " * len(match.group(0))

    for match in _RELATIVE_RANGE.finditer(work):
        low, high = sorted(
            (_RELATIVE_OFFSETS[match.group(1)], _RELATIVE_OFFSETS[match.group(2)])
        )
        for offset in range(low, high + 1):
            add(today + timedelta(days=offset))
    work = _RELATIVE_RANGE.sub(mask, work)
    for match in _RELATIVE_WORD.finditer(work):
        add(today + timedelta(days=_RELATIVE_OFFSETS[match.group(1)]))
    work = _RELATIVE_WORD.sub(mask, work)

    def _range_sub(match: re.Match) -> str:
        month = MONTHS_BY_NAME.get(match.group(3))
        if month is None:
            return match.group(0)
        start = _build_date(
            int(match.group(1)), month, _year_value(match.group(4)), today
        )
        if start is None:
            return match.group(0)
        span = _day_span(start, int(match.group(2)))
        if not span:
            return match.group(0)
        for value in span:
            add(value)
        return " " * len(match.group(0))

    work = _NAMED_RANGE.sub(_range_sub, work)

    def _list_sub(match: re.Match) -> str:
        month = MONTHS_BY_NAME.get(match.group(4))
        if month is None:
            return match.group(0)
        year = _year_value(match.group(5))
        for raw_day in (match.group(1), match.group(2), match.group(3)):
            if raw_day:
                add(_build_date(int(raw_day), month, year, today))
        return " " * len(match.group(0))

    work = _NAMED_LIST.sub(_list_sub, work)

    def _single_sub(match: re.Match) -> str:
        month = MONTHS_BY_NAME.get(match.group(2))
        if month is None:
            return match.group(0)
        add(
            _build_date(
                int(match.group(1)), month, _year_value(match.group(3)), today
            )
        )
        return " " * len(match.group(0))

    work = _NAMED_SINGLE.sub(_single_sub, work)

    def _numeric_sub(match: re.Match) -> str:
        day_text, _month_text, year_text = match.groups()
        if len(day_text) < 2 and not year_text:
            return match.group(0)
        value = resolve_date(match.group(0), today=today)
        if value is None:
            return match.group(0)
        add(value)
        return " " * len(match.group(0))

    work = _NUMERIC_FIND.sub(_numeric_sub, work)

    def _bare_range_sub(match: re.Match) -> str:
        start = _bare_day_date(int(match.group(1)), today)
        if start is None:
            return match.group(0)
        span = _day_span(start, int(match.group(2)))
        if not span:
            return match.group(0)
        for value in span:
            add(value)
        return " " * len(match.group(0))

    work = _BARE_RANGE.sub(_bare_range_sub, work)

    def _bare_list_sub(match: re.Match) -> str:
        first = _bare_day_date(int(match.group(1)), today)
        second = _bare_day_date(int(match.group(2)), today)
        if first is None or second is None:
            return match.group(0)
        add(first)
        add(second)
        return " " * len(match.group(0))

    work = _BARE_LIST.sub(_bare_list_sub, work)

    ordered = tuple(sorted(found))
    return DatesResult(dates=ordered, too_many=len(ordered) > max_days)

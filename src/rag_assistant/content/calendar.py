"""Сезон и дата для контент-ассистента: подсказки модели и проверки текста."""

import re
from dataclasses import dataclass
from datetime import date

from .safety import Issue

SEASON_BY_MONTH = {
    12: "зима",
    1: "зима",
    2: "зима",
    3: "весна",
    4: "весна",
    5: "весна",
    6: "лето",
    7: "лето",
    8: "лето",
    9: "осень",
    10: "осень",
    11: "осень",
}
SEASON_MARKERS = {
    "лето": ("лето", "летн", "жарк", "пляж", "жара", "зной", "загар"),
    "зима": ("зима", "зимн", "снег", "мороз", "гололёд", "гололед", "снежн"),
    "весна": ("весна", "весенн", "капель", "первоцвет", "подснежник"),
    "осень": ("осень", "осенн", "листопад", "дождлив"),
}
NEW_YEAR_MARKERS = ("новогод", "новый год", "нового года", "праздничн")
SEASON_RU = {
    "зима": "зима",
    "весна": "весна",
    "лето": "лето",
    "осень": "осень",
}
# Маркеры, которые нельзя применять к чужому сезону.
FORBIDDEN_OUT_OF_SEASON = {
    season: tuple(
        marker
        for other, markers in SEASON_MARKERS.items()
        if other != season
        for marker in markers
    )
    for season in SEASON_MARKERS
}
_IMMEDIATE_MARKERS = ("сегодня", "сейчас", "в этом месяце", "на этой неделе", "в декабре")
_SENTENCE_SEPARATOR = re.compile(r"(?<=[.!?…])\s+")


@dataclass(frozen=True)
class SeasonResult:
    """Результат сезонной проверки текста."""

    text: str
    fixes: tuple[str, ...] = ()
    issues: tuple[Issue, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.fixes)


def season_of(day: date) -> str:
    """Возвращает сезон для даты."""
    return SEASON_BY_MONTH[day.month]


def season_context(day: date) -> str:
    """Строка для промпта: дата и сезон, вычисленные кодом."""
    return (
        f"Дата: {day.strftime('%d.%m.%Y')}, сезон: {SEASON_RU[season_of(day)]}. "
        "Используй только этот сезон и ближайшие праздники; не переноси контент "
        "в другое время года."
    )


def _new_year_allowed(day: date) -> bool:
    return day.month == 12


def check_season(text: str, day: date) -> list[Issue]:
    """Ищет упоминания чужого сезона.

    В декабре новогодний контекст разрешён и не считается сезонным сбоем.
    """
    season = season_of(day)
    lowered = text.lower()
    issues: list[Issue] = []
    for marker in FORBIDDEN_OUT_OF_SEASON[season]:
        if marker not in lowered:
            continue
        if _new_year_allowed(day) and any(
            new_year in lowered for new_year in NEW_YEAR_MARKERS
        ):
            continue
        immediate = any(word in lowered for word in _IMMEDIATE_MARKERS)
        issues.append(
            Issue(
                code="season_mismatch",
                severity="critical" if immediate else "warning",
                message=(
                    f"Упоминание сезона «{marker}» не соответствует текущему "
                    f"сезону ({SEASON_RU[season]})"
                ),
                fragment=marker,
            )
        )
    return issues


def sanitize_season(text: str, day: date) -> SeasonResult:
    """Удаляет предложения с чужим сезоном и объясняет правку."""
    season = season_of(day)
    markers = FORBIDDEN_OUT_OF_SEASON[season]
    new_year_allowed = _new_year_allowed(day)
    kept: list[str] = []
    fixes: list[str] = []
    for sentence in _SENTENCE_SEPARATOR.split(text.strip()):
        lowered = sentence.lower()
        matched = next((marker for marker in markers if marker in lowered), "")
        if not matched:
            kept.append(sentence)
            continue
        if new_year_allowed and any(
            new_year in lowered for new_year in NEW_YEAR_MARKERS
        ):
            kept.append(sentence)
            continue
        fixes.append(
            f"удалено предложение «{sentence.strip()}» (сезон «{matched}» "
            f"не соответствует текущему сезону «{SEASON_RU[season]}»)"
        )
    cleaned = " ".join(kept).strip()
    return SeasonResult(
        text=cleaned,
        fixes=tuple(fixes),
        issues=tuple(check_season(cleaned, day)),
    )

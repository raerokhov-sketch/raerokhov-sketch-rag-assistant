"""Разбор намерений голосовой фразы: режим, локация, дата."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from ..content.dates import normalize_date_text, resolve_date
from ..knowledge.locations import LOCATION_TK, LOCATION_ZH_L, LOCATION_ZH_S

MODE_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("draft", ("черновик", "чернови", "драфт", "набросок")),
    ("post", ("готовый пост", "готовый", "по плану", "сделай пост", "пост на", "пост про", "пост")),
    ("plan", ("контент-план", "контент план", "составь план", "план на", "неделю", "месяц")),
    ("ideas", ("идеи", "идею", "идеи по плану")),
    ("check", ("проверь", "проверка", "проверить текст")),
    ("quick", ("быстрый запрос", "быстрый")),
)
LOCATION_CLUE_MARKERS = (
    "салон",
    "доставк",
    "магазин",
    "мед",
)
ZH_AMBIGUITY_MARKERS = ("жидкий хлеб", "жидкого хлеба", "жидком хлебе", "жидкому хлебу")


@dataclass(frozen=True)
class VoiceIntent:
    """Что удалось понять из голосовой фразы."""

    mode: str | None = None
    location_id: str | None = None
    location_ambiguous: bool = False
    date_value: date | None = None
    text: str = ""


def _normalize(text: object) -> str:
    return " ".join(str(text or "").lower().replace("ё", "е").split())


def detect_mode(text: str) -> str | None:
    """Режим по фразе: черновик, готовый пост, план, идеи, проверка, быстрый."""
    normalized = _normalize(text)
    if not normalized:
        return None
    for mode, markers in MODE_MARKERS:
        if any(marker in normalized for marker in markers):
            return mode
    return None


def detect_location(text: str) -> tuple[str | None, bool]:
    """Локация по фразе; второй элемент — неоднозначность («жидкий хлеб» без деревни)."""
    normalized = _normalize(text)
    if not normalized:
        return None, False
    if "лукьяново" in normalized or "лукьянов" in normalized:
        return LOCATION_ZH_L, False
    if "скрипово" in normalized or "скрипов" in normalized:
        return LOCATION_ZH_S, False
    if any(marker in normalized for marker in ZH_AMBIGUITY_MARKERS):
        return None, True
    if (
        "точк" in normalized and "красот" in normalized
        or "точке красоты" in normalized
        or "точку красоты" in normalized
        or "точки красоты" in normalized
        or "для салона" in normalized
        or ("в салоне" in normalized and "что нового" not in normalized)
        or re.search(r"\btk\b", normalized) is not None
    ):
        return LOCATION_TK, False
    return None, False


def parse_voice_intent(text: str, *, today: date) -> VoiceIntent:
    """Разбирает голосовую фразу: режим, локация, дата."""
    normalized = normalize_date_text(text)
    mode = detect_mode(normalized)
    location_id, ambiguous = detect_location(normalized)
    date_value = None
    for chunk in _date_candidates(normalized):
        date_value = resolve_date(chunk, today=today)
        if date_value is not None:
            break
    return VoiceIntent(
        mode=mode,
        location_id=location_id,
        location_ambiguous=ambiguous,
        date_value=date_value,
        text=" ".join(str(text or "").split()),
    )


def _date_candidates(normalized: str) -> list[str]:
    """Кандидаты даты из фразы: «на завтра», «послезавтра», «на 18 декабря»."""
    candidates: list[str] = []
    if "послезавтра" in normalized:
        candidates.append("послезавтра")
    for marker in ("на завтра", "завтра", "на сегодня", "сегодня"):
        if marker in normalized:
            candidates.append(marker)
    match = re.search(r"на\s+(\d{1,2}\s+[а-я]+(?:\s+\d{4})?)", normalized)
    if match:
        candidates.append("на " + match.group(1))
    match = re.search(r"\b(\d{1,2}\.\d{1,2}(?:\.\d{2,4})?)\b", normalized)
    if match:
        candidates.append(match.group(1))
    return candidates

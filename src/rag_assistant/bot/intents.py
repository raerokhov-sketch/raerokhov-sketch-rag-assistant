"""Разбор намерений голосовой фразы: режим, локация, дата."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from ..content.dates import normalize_date_text, resolve_date
from ..content.story import detect_post_format
from ..knowledge.locations import (
    LOCATION_TK,
    LOCATION_TK_BB,
    LOCATION_TK_BL,
    LOCATION_ZH_L,
    LOCATION_ZH_S,
)
from .actions import is_visual_request

# Порядок важен: «черновик» раньше «пост», «проверь» и «идеи» раньше «пост»,
# «по плану» — маркер «Готового поста», а «идеи по плану» — режим идей.
MODE_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("draft", ("черновик", "чернови", "драфт", "набросок")),
    ("check", ("проверь", "проверка", "проверить")),
    ("ideas", ("идеи", "идею", "идей")),
    ("post", ("готовый пост", "готовый", "по плану", "сделай пост", "сторис", "сториз", "пост на", "пост про", "пост")),
    ("plan", ("контент-план", "контент план", "составь план", "план на", "план", "неделю", "месяц")),
    ("quick", ("быстрый запрос", "быстрый")),
)
LOCATION_CLUE_MARKERS = (
    "салон",
    "доставк",
    "магазин",
    "мед",
)
ZH_AMBIGUITY_MARKERS = ("жидкий хлеб", "жидкого хлеба", "жидком хлебе", "жидкому хлебу")
TK_LOCATION_MARKERS = (
    "точка красоты",
    "точки красоты",
    "точке красоты",
    "точку красоты",
    "точкой красоты",
    "для салона",
    "в салоне",
)
# Филиалы салона: «Беляево» и «Бабушкинская» важнее общего «салон».
TK_BL_LOCATION_MARKERS = ("беляево", "миклухо", "маклая", "юзао")
TK_BB_LOCATION_MARKERS = ("бабушкинск", "менжинск", "свао")


@dataclass(frozen=True)
class VoiceIntent:
    """Что удалось понять из голосовой фразы."""

    mode: str | None = None
    location_id: str | None = None
    location_ambiguous: bool = False
    date_value: date | None = None
    text: str = ""
    post_format: str = "post"


def _normalize(text: object) -> str:
    return " ".join(str(text or "").lower().replace("ё", "е").split())


def detect_mode(text: str) -> str | None:
    """Режим по фразе: черновик, готовый пост, план, идеи, проверка, быстрый."""
    normalized = _normalize(text)
    if not normalized:
        return None
    if is_visual_request(normalized):
        # «Сделай визуал к готовому посту» — это визуал, а не смена режима.
        return None
    for mode, markers in MODE_MARKERS:
        if any(marker in normalized for marker in markers):
            return mode
    return None


def _first_index(normalized: str, markers: tuple[str, ...]) -> int | None:
    """Первая позиция одного из маркеров в тексте (или ``None``)."""
    positions = [normalized.find(marker) for marker in markers]
    found = [position for position in positions if position >= 0]
    return min(found) if found else None


def _location_mentions(normalized: str) -> list[tuple[int, str | None, bool]]:
    """Все упоминания локаций во фразе: (позиция, id локации, неоднозначность)."""
    mentions: list[tuple[int, str | None, bool]] = []
    l_position = _first_index(normalized, ("лукьянов",))
    if l_position is not None:
        mentions.append((l_position, LOCATION_ZH_L, False))
    s_position = _first_index(normalized, ("скрипов",))
    if s_position is not None:
        mentions.append((s_position, LOCATION_ZH_S, False))
    bl_position = _first_index(normalized, TK_BL_LOCATION_MARKERS)
    if bl_position is not None:
        mentions.append((bl_position, LOCATION_TK_BL, False))
    bb_position = _first_index(normalized, TK_BB_LOCATION_MARKERS)
    if bb_position is not None:
        mentions.append((bb_position, LOCATION_TK_BB, False))
    ambiguous_position = _first_index(normalized, ZH_AMBIGUITY_MARKERS)
    if ambiguous_position is not None:
        mentions.append((ambiguous_position, None, True))
    tk_markers = TK_LOCATION_MARKERS
    if "что нового" in normalized:
        # «что нового в салоне» — вопрос о салоне вообще, а не выбор локации.
        tk_markers = tuple(
            marker for marker in TK_LOCATION_MARKERS if marker != "в салоне"
        )
    tk_position = _first_index(normalized, tk_markers)
    if "точк" in normalized and "красот" in normalized:
        candidate = min(normalized.find("точк"), normalized.find("красот"))
        tk_position = candidate if tk_position is None else min(tk_position, candidate)
    if tk_position is not None:
        mentions.append((tk_position, LOCATION_TK, False))
    tk_match = re.search(r"\btk\b", normalized)
    if tk_match is not None:
        mentions.append((tk_match.start(), LOCATION_TK, False))
    return mentions


def detect_location(text: str) -> tuple[str | None, bool]:
    """Локация по фразе; второй элемент — неоднозначность («жидкий хлеб» без деревни).

    При уточнении («точнее», «нет, имею в виду», «а именно») побеждает
    последняя названная локация: «для Лукьянова, точнее Скрипова» → Скрипово.
    """
    normalized = _normalize(text)
    if not normalized:
        return None, False
    mentions = _location_mentions(normalized)
    if not mentions:
        return None, False
    mentions.sort(key=lambda item: item[0])
    _position, location_id, ambiguous = mentions[-1]
    return location_id, ambiguous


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
        post_format=detect_post_format(text),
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

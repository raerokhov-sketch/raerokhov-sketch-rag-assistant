"""Канонические названия мест публикации и замена вариантов в тексте поста.

Каноническое название — единственное, которое допускается в публикации:
для «Точки Красоты» это «Точка Красоты, Менжинского 27», для обеих точек
«Жидкого хлеба» — «Жидкий хлеб». Неканонические варианты названия *своей*
локации заменяются на каноническое; названия чужих локаций не трогаем —
их показывает Content Quality Gate (``foreign_location_mention``).
"""

from __future__ import annotations

import re
from dataclasses import replace

from ..knowledge.locations import (
    LOCATION_TK,
    LOCATION_TK_BB,
    LOCATION_TK_BL,
    LOCATION_TK_SHARED,
    LOCATION_ZH_L,
    LOCATION_ZH_S,
    LOCATION_ZH_SHARED,
    is_salon_location,
)

CANONICAL_LOCATION_NAMES = {
    LOCATION_TK: "Точка Красоты, Менжинского 27",
    LOCATION_TK_BB: "Точка Красоты, Менжинского 27",
    LOCATION_TK_BL: "Точка Красоты, Миклухо-Маклая 18к3",
    LOCATION_TK_SHARED: "Точка Красоты",
    LOCATION_ZH_L: "Жидкий хлеб",
    LOCATION_ZH_S: "Жидкий хлеб",
    LOCATION_ZH_SHARED: "Жидкий хлеб",
}

SALON_BASE_NAME = "Точка Красоты"
# «Точка Красоты» с необязательным уточнением филиала или адресом.
_TK_NAME = re.compile(
    r"точк[а-яё]+\s+красот[а-яё]*"
    r"(?:\s*[—–-]?\s*,?\s*(?:"
    r"бабушкинск[а-яё]*"
    r"|беляево"
    r"|(?:ул\.?\s*)?менжинского\s*,?\s*27"
    r"|(?:ул\.?\s*)?миклухо[-\s]?маклая\s*,?\s*18(?:\s*,?\s*к\.?\s*3)?"
    r"))?",
    re.IGNORECASE,
)
_SALON_ADDRESS_TAILS = {
    LOCATION_TK: re.compile(
        r"^\s*,?\s*(?:ул\.?\s*)?Менжинского\s*,?\s*27", re.IGNORECASE
    ),
    LOCATION_TK_BB: re.compile(
        r"^\s*,?\s*(?:ул\.?\s*)?Менжинского\s*,?\s*27", re.IGNORECASE
    ),
    LOCATION_TK_BL: re.compile(
        r"^\s*,?\s*(?:ул\.?\s*)?Миклухо[-\s]?Маклая\s*,?\s*18", re.IGNORECASE
    ),
}
# Адрес своей точки сразу после названия с предлогом: «на …», «по адресу …»,
# «, …», «— …». Такой хвост поглощается каноническим названием (без дубля).
_ADDRESS_MERGE_PREFIX = (
    r"(?:\s*,?\s*(?:на|по\s+адресу|по)\s+|\s*[—–-]\s*|\s*,\s*)"
)
_SALON_ADDRESS_MERGES = {
    LOCATION_TK: re.compile(
        _ADDRESS_MERGE_PREFIX + r"(?:ул\.?\s*)?Менжинского\s*,?\s*27",
        re.IGNORECASE,
    ),
    LOCATION_TK_BB: re.compile(
        _ADDRESS_MERGE_PREFIX + r"(?:ул\.?\s*)?Менжинского\s*,?\s*27",
        re.IGNORECASE,
    ),
    LOCATION_TK_BL: re.compile(
        _ADDRESS_MERGE_PREFIX
        + r"(?:ул\.?\s*)?Миклухо[-\s]?Маклая\s*,?\s*18(?:\s*,?\s*к\.?\s*3)?",
        re.IGNORECASE,
    ),
}
# Адрес своей точки ДО названия: «на Миклухо-Маклая 18к3 в …».
_SALON_ADDRESS_BEFORE = {
    LOCATION_TK: re.compile(
        r"(?:ул\.?\s*)?Менжинского\s*,?\s*27\s*,?\s*(?:в|во|на)?\s*$", re.IGNORECASE
    ),
    LOCATION_TK_BB: re.compile(
        r"(?:ул\.?\s*)?Менжинского\s*,?\s*27\s*,?\s*(?:в|во|на)?\s*$", re.IGNORECASE
    ),
    LOCATION_TK_BL: re.compile(
        r"(?:ул\.?\s*)?Миклухо[-\s]?Маклая\s*,?\s*18(?:\s*,?\s*к\.?\s*3)?"
        r"\s*,?\s*(?:в|во|на)?\s*$",
        re.IGNORECASE,
    ),
}
_ZH_NAME = re.compile(
    r"(?<![а-яa-z])жидк[а-яё]*\s+хлеб[а-яё]*"
    r"(?:\s*[—–-]\s*|\s+)(лукьянов[а-яё]*|скрипов[а-яё]*|общ[а-яё]*\s+ассортимент)",
    re.IGNORECASE,
)


def canonical_location_name(location_id: str | None) -> str:
    """Каноническое название локации или пустая строка для неизвестной."""
    return CANONICAL_LOCATION_NAMES.get(str(location_id or "").strip(), "")


def canonicalize_place_names(
    text: str, location_id: str | None
) -> tuple[str, tuple[str, ...]]:
    """Заменяет неканонические варианты названия своей локации.

    Возвращает (новый текст, список правок). Если в тексте нет упоминания
    места, текст возвращается без изменений и ничего не добавляется.
    """
    value = str(text or "")
    canonical = canonical_location_name(location_id)
    code = str(location_id or "").strip()
    if not value or not canonical:
        return value, ()
    fixes: list[str] = []

    if is_salon_location(code) or code == LOCATION_TK_SHARED:
        own_tail = _SALON_ADDRESS_TAILS.get(code)
        own_merge = _SALON_ADDRESS_MERGES.get(code)
        own_before = _SALON_ADDRESS_BEFORE.get(code)
        pieces: list[str] = []
        position = 0
        for match in _TK_NAME.finditer(value):
            pieces.append(value[position : match.start()])
            tail = value[match.end() : match.end() + 64]
            merged = own_merge.match(tail) if own_merge else None
            if merged is not None:
                # «Точке Красоты на Миклухо-Маклая 18к3» → адрес поглощается.
                pieces.append(canonical)
                position = match.end() + merged.end()
                fixes.append(
                    f"«{value[match.start():position]}» заменено на «{canonical}»"
                )
                continue
            before = value[max(0, match.start() - 48) : match.start()]
            if own_before is not None and own_before.search(before):
                # Адрес уже стоит перед названием — второй раз не добавляем.
                replacement = SALON_BASE_NAME
            elif own_tail is None or own_tail.match(tail):
                # Брендовый код или адрес своей точки уже в тексте.
                replacement = SALON_BASE_NAME
            else:
                replacement = canonical
            pieces.append(replacement)
            if replacement != match.group(0):
                fixes.append(f"«{match.group(0)}» заменено на «{replacement}»")
            position = match.end()
        pieces.append(value[position:])
        return "".join(pieces), tuple(fixes)

    if code in {LOCATION_ZH_L, LOCATION_ZH_S, LOCATION_ZH_SHARED}:
        own_stems = {
            LOCATION_ZH_L: ("лукьянов",),
            LOCATION_ZH_S: ("скрипов",),
            LOCATION_ZH_SHARED: ("лукьянов", "скрипов"),
        }[code]

        def replace_match(match: re.Match[str]) -> str:
            tail = match.group(1).lower().replace("ё", "е")
            is_shared = tail.startswith("общ")
            if is_shared or any(tail.startswith(stem) for stem in own_stems):
                fixes.append(
                    f"«{match.group(0)}» заменено на «{canonical}»"
                )
                return canonical
            return match.group(0)

        updated = _ZH_NAME.sub(replace_match, value)
        return updated, tuple(fixes)

    if canonical:
        # Неизвестный код, но каноническое имя есть — полную форму не трогаем.
        return value, ()
    return value, ()


def canonicalize_draft_places(draft):
    """Заменяет названия места в title/text/cta черновика (PostDraft)."""
    title, title_fixes = canonicalize_place_names(
        getattr(draft, "title", ""), getattr(draft, "location_id", "")
    )
    text, text_fixes = canonicalize_place_names(
        getattr(draft, "text", ""), getattr(draft, "location_id", "")
    )
    cta, cta_fixes = canonicalize_place_names(
        getattr(draft, "cta", ""), getattr(draft, "location_id", "")
    )
    fixes = (*title_fixes, *text_fixes, *cta_fixes)
    if not fixes:
        return draft, ()
    updated = replace(draft, title=title, text=text, cta=cta)
    return updated, fixes

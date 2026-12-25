"""Локации бизнеса, их названия и правила гео-хештегов.

Коды локаций:

- ``TK_BB`` — «Точка Красоты Бабушкинская» (код из листа профиля);
- ``TK_BL`` — «Точка Красоты Беляево» (вторая точка салона);
- ``TK_SHARED`` — общие материалы салонов («Точка Красоты» без уточнения);
- ``TK`` — исторический код салона: в нём размечены общие темы, CTA, акции и
  примеры, поэтому при чтении он входит в выборку обоих салонов;
- ``ZH_L`` / ``ZH_S`` — магазины «Жидкий хлеб», ``ZH_SHARED`` — их общий
  ассортимент.
"""

from __future__ import annotations

import re

LOCATION_TK = "TK"
LOCATION_TK_BB = "TK_BB"
LOCATION_TK_BL = "TK_BL"
LOCATION_TK_SHARED = "TK_SHARED"
LOCATION_ZH_L = "ZH_L"
LOCATION_ZH_S = "ZH_S"
LOCATION_ZH_SHARED = "ZH_SHARED"
LOCATION_ZH_REGION = "ZH_REGION"

LOCATION_NAMES = {
    LOCATION_TK: "Точка Красоты",
    LOCATION_TK_BB: "Точка Красоты Бабушкинская",
    LOCATION_TK_BL: "Точка Красоты Беляево",
    LOCATION_TK_SHARED: "Точка Красоты (общие материалы)",
    LOCATION_ZH_L: "Жидкий хлеб — Лукьяново",
    LOCATION_ZH_S: "Жидкий хлеб — Скрипово",
    LOCATION_ZH_SHARED: "Жидкий хлеб — общий ассортимент",
}

# Конкретные точки салона: у них есть профиль и общий прайс.
SALON_LOCATIONS = (LOCATION_TK, LOCATION_TK_BB, LOCATION_TK_BL)
SALON_BRAND_LOCATION = LOCATION_TK_SHARED
# Исторический код TK содержит общие материалы салона: читаем его наравне
# с TK_SHARED, пока разметка в базе знаний не разделена по филиалам.
SALON_BRAND_CODES = (LOCATION_TK_SHARED, LOCATION_TK)
# «Свободные окошки» строятся по расписанию: в таблице расписания есть
# филиалы Бабушкинской (183947) и Беляево (99817), поэтому формат доступен
# этим кодам. Единый список локаций формата: ежедневные строки контент-плана,
# пост по расписанию и legacy-отчёт по занятости опираются на него.
FREE_SLOTS_LOCATIONS = (LOCATION_TK, LOCATION_TK_BB, LOCATION_TK_BL)
# Точки бренда салона: у «Точки Красоты» их несколько, поэтому упоминание
# бренда без филиала уточняется, а не превращается молча в общий код TK.
BRAND_LOCATIONS = {
    LOCATION_TK: (LOCATION_TK_BB, LOCATION_TK_BL),
}
# Основы названий точек в любом падеже: «Беляево», «для Беляева», «к Беляеву»,
# «Бабушкинской», «Менжинского», «Миклухо-Маклая». Привязка идёт через
# существующее соответствие кодов, а не по жёсткому списку в вызывающем коде.
LOCATION_PLACE_STEMS = {
    "беляев": LOCATION_TK_BL,
    "миклухо": LOCATION_TK_BL,
    "маклая": LOCATION_TK_BL,
    "бабушкинск": LOCATION_TK_BB,
    "менжинск": LOCATION_TK_BB,
    "лукьянов": LOCATION_ZH_L,
    "скрипов": LOCATION_ZH_S,
}

ZH_LOCATIONS = (LOCATION_ZH_L, LOCATION_ZH_S)
LOCATION_ALIASES = {
    "tk": LOCATION_TK,
    "tk_bb": LOCATION_TK_BB,
    "tk_bl": LOCATION_TK_BL,
    "tk_shared": LOCATION_TK_SHARED,
    "zh_l": LOCATION_ZH_L,
    "zh_s": LOCATION_ZH_S,
    "zh_shared": LOCATION_ZH_SHARED,
}

# Какой филиал стоит за кодом: TK и TK_BB — один салон на Менжинского.
_SALON_BRANCHES = {
    LOCATION_TK: LOCATION_TK_BB,
    LOCATION_TK_BB: LOCATION_TK_BB,
    LOCATION_TK_BL: LOCATION_TK_BL,
}

# Порядок выбора локации в боте и консоли (без брендовых кодов).
SELECTABLE_LOCATIONS = (
    LOCATION_TK_BB,
    LOCATION_TK_BL,
    LOCATION_ZH_L,
    LOCATION_ZH_S,
)


def location_label(location_id: str) -> str:
    """Возвращает человекочитаемое название локации."""
    return LOCATION_NAMES.get(location_id, location_id)


def salon_branch(location_id: str) -> str:
    """Филиал салона для кода локации или пустая строка для не-салонов."""
    return _SALON_BRANCHES.get(str(location_id or "").strip(), "")


def is_salon_location(location_id: str) -> bool:
    """True, если код обозначает конкретную точку салона."""
    return bool(salon_branch(location_id))


def brand_locations(location_id: str | None) -> tuple[str, ...]:
    """Точки бренда: у «Точки Красоты» — Бабушкинская и Беляево."""
    return BRAND_LOCATIONS.get(str(location_id or "").strip(), ())


def brand_needs_branch(location_id: str | None) -> bool:
    """True, если код брендовый и у бренда несколько точек."""
    return len(brand_locations(location_id)) > 1


def normalize_place_text(value: object) -> str:
    """Нормализация фразы для поиска названий точек (регистр, ё, пробелы)."""
    text = str(value or "").lower().replace("ё", "е").replace("\u00a0", " ")
    return " ".join(text.replace("—", "-").replace("–", "-").split())


def place_mentions(text: object) -> list[tuple[int, str]]:
    """Упоминания точек в фразе: ``(позиция, код локации)`` по падежным основам.

    Понимает «Беляево», «для Беляева», «в Беляеве», «к Беляеву»,
    «Бабушкинской», «Бабушкинскую», «Менжинского», «Миклухо-Маклая» и
    «Лукьяново/Скрипово». Основы берутся из :data:`LOCATION_PLACE_STEMS`, коды
    — из существующего соответствия локаций. Позиция — индекс символа в
    нормализованной фразе: по нему выбирается последнее упоминание.
    """
    normalized = normalize_place_text(text)
    if not normalized:
        return []
    found: list[tuple[int, str]] = []
    for stem, code in LOCATION_PLACE_STEMS.items():
        for match in re.finditer(stem, normalized):
            start = match.start()
            if start > 0 and normalized[start - 1].isalnum():
                continue
            found.append((start, code))
    found.sort()
    return found


def selectable_locations() -> tuple[str, ...]:
    """Локации, которые выбираются в интерфейсе (без брендовых кодов)."""
    return SELECTABLE_LOCATIONS


def parse_locations(raw: str) -> list[str]:
    """Разбирает значение колонки location_id в список идентификаторов.

    Поддерживает коды (``TK_BB``, ``TK_BL;TK_BB``, ``ZH_L;ZH_S``) и названия
    из базы знаний: «Точка Красоты Беляево» → ``TK_BL``, «Бабушкинская» →
    ``TK_BB``, «Точка Красоты» без филиала → ``TK_SHARED`` (общие материалы),
    «Обе точки» → ``ZH_SHARED``.
    """
    value = " ".join(str(raw or "").replace("\u00a0", " ").split())
    if not value:
        return []

    parts = [part.strip() for part in value.split(";") if part.strip()]
    result: list[str] = []
    for part in parts:
        result.extend(_parse_single_location(part))
    return list(dict.fromkeys(result))


def _parse_single_location(value: str) -> list[str]:
    normalized = value.lower().replace("ё", "е")
    code = LOCATION_ALIASES.get(normalized.replace(" ", "_"))
    if code:
        return [code]
    # Филиалы салона проверяем раньше общего «Точка Красоты»: названия точек
    # понимаются в любом падеже («Беляева», «Бабушкинской», «Менжинского»).
    branches = [mention[1] for mention in place_mentions(normalized)]
    branch_codes = list(dict.fromkeys(branches))
    if branch_codes:
        return branch_codes
    if "обе точки" in normalized:
        # В базе так помечены общие темы двух магазинов.
        return [LOCATION_ZH_SHARED]
    if "точка красоты" in normalized or "салон" in normalized:
        # «Точка Красоты» без филиала — общие материалы двух салонов.
        return [LOCATION_TK_SHARED]
    return []


def location_matches(value: object, location_id: str) -> bool:
    """True, если значение из базы знаний относится к указанной локации.

    Учитывает общие материалы: ``TK_SHARED`` и исторический ``TK`` видны
    обоим салонам, ``ZH_SHARED`` — обоим магазинам.
    """
    codes = parse_locations(str(value or ""))
    target = str(location_id or "").strip()
    if not codes or not target:
        return False
    if target in codes:
        return True
    branch = salon_branch(target)
    if branch:
        if LOCATION_TK in codes:
            # TK — исторический общий код салона.
            return True
        return any(
            code == LOCATION_TK_SHARED or salon_branch(code) == branch
            for code in codes
        )
    if target in ZH_LOCATIONS:
        return any(code == LOCATION_ZH_SHARED for code in codes)
    return False


def plan_location_matches(value: object, location_id: str) -> bool:
    """Строгий матч для операционных строк (планы, публикации).

    В отличие от :func:`location_matches`, исторический ``TK`` не считается
    брендовым: старые строки планов относятся к Бабушкинской.
    """
    codes = parse_locations(str(value or ""))
    target = str(location_id or "").strip()
    if not codes or not target:
        return False
    return target in codes or any(same_location(code, target) for code in codes)


def same_location(left: object, right: object) -> bool:
    """True, если коды обозначают одну точку (TK и TK_BB равнозначны)."""
    first = str(left or "").strip()
    second = str(right or "").strip()
    if not first or not second:
        return False
    if first == second:
        return True
    first_branch = salon_branch(first)
    return bool(first_branch) and first_branch == salon_branch(second)


def canonical_location_id(location_id: str) -> str:
    """Канонический код точки: исторический TK приводится к TK_BB."""
    value = str(location_id or "").strip()
    return _SALON_BRANCHES.get(value, value)


def profile_locations(location_id: str) -> list[str]:
    """Коды, по которым ищется профиль (TK и TK_BB взаимозаменяемы)."""
    branch = salon_branch(location_id)
    if branch == LOCATION_TK_BB:
        return [LOCATION_TK_BB, LOCATION_TK]
    if branch == LOCATION_TK_BL:
        return [LOCATION_TK_BL]
    value = str(location_id or "").strip()
    return [value] if value else []


def hashtag_geo_hint(hashtag: str) -> str:
    """Определяет гео-привязку хештега по его тексту (вспомогательная эвристика)."""
    normalized = hashtag.lower().replace("_", "").replace("-", "").replace(" ", "")
    if "лукьяново" in normalized:
        return LOCATION_ZH_L
    if "скрипово" in normalized:
        return LOCATION_ZH_S
    if any(marker in normalized for marker in ("беляево", "миклухо", "юзао")):
        return LOCATION_TK_BL
    if any(marker in normalized for marker in ("менжинск", "бабушкинск", "свао")):
        return LOCATION_TK_BB
    if "москва" in normalized:
        # Тег уровня города общий для двух салонов.
        return LOCATION_TK_SHARED
    if any(
        marker in normalized
        for marker in ("серпухов", "заокск", "тульск", "московскаяобласть")
    ):
        return LOCATION_ZH_REGION
    return ""


def hashtag_allowed_for(geo_hint: str, location_id: str) -> bool:
    """Проверяет, допустим ли хештег для конкретной локации.

    Гео-хештеги одной деревни нельзя использовать для другой. Теги уровня
    района (Серпухов, Заокский район, Тульская область) допустимы для обеих
    точек «Жидкого хлеба», но не для салона. Тег уровня Москвы и общие
    материалы салона допустимы для обеих точек салона.
    """
    if not geo_hint:
        return True
    value = str(location_id or "").strip()
    if geo_hint == value:
        return True
    branch = salon_branch(value)
    if branch:
        if geo_hint == LOCATION_TK_SHARED:
            return True
        return geo_hint == branch
    if geo_hint == LOCATION_ZH_REGION:
        return value in ZH_LOCATIONS
    return False


def expand_location_filter(location_id: str | None) -> list[str] | None:
    """Расширяет локацию для поиска общими материалами бренда.

    Салоны видят ``TK_SHARED`` и исторический ``TK`` (в нём размечены общие
    темы, CTA, акции и примеры постов). Магазины видят ``ZH_SHARED``.
    """
    if not location_id:
        return None
    value = str(location_id).strip()
    if not value:
        return None
    if salon_branch(value):
        codes = [value]
        for code in SALON_BRAND_CODES:
            if code not in codes:
                codes.append(code)
        return codes
    if value == LOCATION_TK_SHARED:
        return [LOCATION_TK_SHARED, LOCATION_TK]
    if value in ZH_LOCATIONS:
        return [value, LOCATION_ZH_SHARED]
    return [value]


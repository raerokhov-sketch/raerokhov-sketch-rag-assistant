"""Локации бизнеса, их названия и правила гео-хештегов."""

LOCATION_TK = "TK"
LOCATION_ZH_L = "ZH_L"
LOCATION_ZH_S = "ZH_S"
LOCATION_ZH_SHARED = "ZH_SHARED"
LOCATION_ZH_REGION = "ZH_REGION"

LOCATION_NAMES = {
    LOCATION_TK: "Точка Красоты",
    LOCATION_ZH_L: "Жидкий хлеб — Лукьяново",
    LOCATION_ZH_S: "Жидкий хлеб — Скрипово",
    LOCATION_ZH_SHARED: "Жидкий хлеб — общий ассортимент",
}

ZH_LOCATIONS = (LOCATION_ZH_L, LOCATION_ZH_S)
LOCATION_ALIASES = {
    "tk": LOCATION_TK,
    "zh_l": LOCATION_ZH_L,
    "zh_s": LOCATION_ZH_S,
    "zh_shared": LOCATION_ZH_SHARED,
}


def location_label(location_id: str) -> str:
    """Возвращает человекочитаемое название локации."""
    return LOCATION_NAMES.get(location_id, location_id)


def parse_locations(raw: str) -> list[str]:
    """Разбирает значение колонки location_id в список идентификаторов.

    Поддерживает коды (``TK``, ``ZH_L;ZH_S``) и названия из базы знаний
    (``Точка Красоты``, ``Жидкий хлеб — Лукьяново``, ``Обе точки``).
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
    if "лукьяново" in normalized:
        return [LOCATION_ZH_L]
    if "скрипово" in normalized:
        return [LOCATION_ZH_S]
    if "обе точки" in normalized:
        # В базе так помечены общие темы двух магазинов.
        return [LOCATION_ZH_SHARED]
    if "точка красоты" in normalized or "салон" in normalized:
        return [LOCATION_TK]
    return []


def hashtag_geo_hint(hashtag: str) -> str:
    """Определяет гео-привязку хештега по его тексту (вспомогательная эвристика)."""
    normalized = hashtag.lower().replace("_", "").replace("-", "").replace(" ", "")
    if "лукьяново" in normalized:
        return LOCATION_ZH_L
    if "скрипово" in normalized:
        return LOCATION_ZH_S
    if any(
        marker in normalized
        for marker in ("менжинск", "бабушкинск", "свао", "москва")
    ):
        return LOCATION_TK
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
    точек «Жидкого хлеба», но не для салона.
    """
    if not geo_hint:
        return True
    if geo_hint == location_id:
        return True
    if geo_hint == LOCATION_ZH_REGION:
        return location_id in ZH_LOCATIONS
    return False


def expand_location_filter(location_id: str | None) -> list[str] | None:
    """Расширяет локацию для поиска: общий ассортимент виден обеим точкам."""
    if not location_id:
        return None
    if location_id in ZH_LOCATIONS:
        return [location_id, LOCATION_ZH_SHARED]
    return [location_id]

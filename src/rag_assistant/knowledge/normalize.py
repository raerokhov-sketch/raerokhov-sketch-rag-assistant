"""Нормализация значений из Excel-базы знаний."""

import re

_DATE_IN_STATUS = re.compile(
    r"до\s+(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{4})",
    re.IGNORECASE,
)
# Excel отдаёт дату ячейкой, а clean_text превращает её в «2027-12-31 00:00:00».
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?!\d)")
_SINGLE_QUOTES = ("'",)
_DOUBLE_QUOTES = ('"',)


def balance_quotes(value: str) -> str:
    """Убирает одиночную кавычку, оставшуюся с одного края значения.

    Парные кавычки внутри названий сохраняются: «Маникюр "Всё включено"»
    остаётся как есть, а «Косметология'» превращается в «Косметология».
    """
    text = value
    for quote in _SINGLE_QUOTES + _DOUBLE_QUOTES:
        if text.count(quote) % 2 == 1:
            if text.rstrip().endswith(quote):
                text = text.rstrip()[:-1].rstrip()
            elif text.startswith(quote):
                text = text[1:].lstrip()
    if text.count("«") != text.count("»"):
        if text.rstrip().endswith("»"):
            text = text.rstrip()[:-1].rstrip()
        elif text.rstrip().endswith("«"):
            text = text.rstrip()[:-1].rstrip()
    return text


def normalize_entity_name(value: str) -> tuple[str, str | None]:
    """Возвращает нормализованное название и исходное, если оно изменилось."""
    normalized = balance_quotes(" ".join(value.split()))
    if normalized != value:
        return normalized, value
    return normalized, None


def parse_price(value: object) -> int | float | None:
    """Приводит цену к числу; возвращает None, если распознать нельзя."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else value
    text = str(value).replace("\u00a0", " ").replace(" ", "").replace(",", ".")
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() else number


def parse_valid_until(value: str) -> str | None:
    """Извлекает дату в ISO: «до 31.12.2027», «2027-12-31 00:00:00» → «2027-12-31».

    Ячейка-дата в Excel приходит строкой с временем, поэтому ISO-формат
    тоже приводится к дате без времени: в метаданных всегда хранится ISO.
    """
    text = " ".join(str(value or "").split())
    iso_match = _ISO_DATE.match(text)
    if iso_match is not None:
        year, month, day = iso_match.groups()
        return f"{year}-{month}-{day}"
    match = _DATE_IN_STATUS.search(text)
    if not match:
        return None
    day, month, year = match.groups()
    return f"{year}-{int(month):02d}-{int(day):02d}"


def format_display_date(value: str | None) -> str:
    """ISO-дата → «ДД.ММ.ГГГГ» для текстов; иное значение возвращается как есть."""
    text = " ".join(str(value or "").split())
    iso_match = _ISO_DATE.match(text)
    if iso_match is None:
        return text
    year, month, day = iso_match.groups()
    return f"{day}.{month}.{year}"


def format_price(value: int | float | None) -> str:
    """Форматирует цену для текста чанка."""
    if value is None:
        return ""
    if isinstance(value, float) and not value.is_integer():
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(int(value))


def is_inactive_status(status: str) -> bool:
    """True, если запись помечена как архивная и не годится для контента."""
    return " ".join(str(status or "").split()).lower() in {
        "архив",
        "отклонено",
        "не использовать",
        "удалено",
    }

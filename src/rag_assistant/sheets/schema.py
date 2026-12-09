"""Схема листов Google Sheets и A1-нотация."""

PLAN_COLUMNS = (
    "plan_id",
    "location_id",
    "period_start",
    "period_end",
    "date",
    "day_of_week",
    "format",
    "topic",
    "idea",
    "free_slots",
    "status",
    "publication_id",
    "notes",
)
PUBLICATION_COLUMNS = (
    "publication_id",
    "date",
    "location_id",
    "platform",
    "format",
    "topic",
    "title",
    "text",
    "hashtags",
    "cta",
    "visual_description",
    "status",
    "source_mode",
    "created_at",
    "published_at",
    "content_hash",
    "notes",
)
PLAN_SHEET_DEFAULT = "12_Контент-планы"
PUBLICATION_SHEET_DEFAULT = "11_Реестр публикаций"


def quote_sheet_name(name: str) -> str:
    """Оборачивает имя листа в одинарные кавычки для A1-нотации."""
    return "'" + str(name).replace("'", "''") + "'"


def a1_range(sheet: str, range_a1: str) -> str:
    """Собирает A1-ссылку с экранированным именем листа."""
    return f"{quote_sheet_name(sheet)}!{range_a1}"


def column_letter(index: int) -> str:
    """Преобразует 1-based индекс колонки в букву (1 → A, 27 → AA)."""
    if index < 1:
        raise ValueError("Индекс колонки должен быть положительным.")
    letters: list[str] = []
    value = index
    while value:
        value, remainder = divmod(value - 1, 26)
        letters.append(chr(ord("A") + remainder))
    return "".join(reversed(letters))


def column_index(letter: str) -> int:
    """Преобразует букву колонки в 1-based индекс (A → 1, AA → 27)."""
    value = 0
    for char in letter.strip().upper():
        if not "A" <= char <= "Z":
            raise ValueError(f"Некорректная буква колонки: {letter!r}")
        value = value * 26 + (ord(char) - ord("A") + 1)
    if value < 1:
        raise ValueError("Пустая буква колонки.")
    return value

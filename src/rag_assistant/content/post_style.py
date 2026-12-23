"""Read-only загрузка шаблонов/примеров постов из листов 06 и 08."""

from dataclasses import dataclass, field

from ..knowledge.locations import location_matches
from ..sheets.client import SheetsClient

STYLE_SHEETS = ("06_Шаблоны постов", "08_Примеры постов")
ACTIVE_STATUSES = {"активен", "активна", "active"}
LIMIT = 3
STYLE_CTA_WORDS = ("ПРАЗДНИК", "УХОД", "ПЕРЕМЕНЫ")


@dataclass(frozen=True)
class StyleExamples:
    text: str = ""
    warnings: tuple[str, ...] = field(default_factory=tuple)


def _header_index(headers: list[str], *markers: str) -> int | None:
    for index, title in enumerate(headers):
        lowered = title.strip().lower()
        if any(marker in lowered for marker in markers):
            return index
    return None


def _row_value(row: list[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return str(row[index]).strip()


def _location_matches(value: str, location_id: str) -> bool:
    if not value:
        return True
    return location_matches(value, location_id)


def _clean_example(text: str, allowed_cta: tuple[str, ...]) -> str:
    allowed = {item.lower() for item in allowed_cta}
    for word in STYLE_CTA_WORDS:
        if word.lower() not in allowed:
            text = text.replace(word, "")
    return " ".join(text.split())


def load_post_style(
    client: SheetsClient,
    *,
    location_id: str,
    allowed_cta: tuple[str, ...] = (),
    max_examples: int = LIMIT,
) -> StyleExamples:
    """Читает 06/08 напрямую через Sheets API, без Chroma."""
    try:
        titles = client.list_sheets()
    except Exception as exc:
        return StyleExamples(warnings=(f"06/08 недоступны: {exc}",))

    examples: list[str] = []
    warnings: list[str] = []
    for sheet in STYLE_SHEETS:
        if sheet not in titles:
            warnings.append(f"Лист «{sheet}» не найден.")
            continue
        try:
            rows = client.read_values(sheet, "A1:Z")
        except Exception as exc:
            warnings.append(f"Лист «{sheet}» недоступен: {exc}")
            continue
        if not rows:
            warnings.append(f"Лист «{sheet}» пуст.")
            continue
        headers = [str(value or "") for value in rows[0]]
        status_index = _header_index(headers, "статус", "status")
        location_index = _header_index(headers, "локац", "location")
        for row in rows[1:]:
            if not any(str(value).strip() for value in row):
                continue
            status = _row_value(row, status_index).lower()
            if status_index is not None and status and status not in ACTIVE_STATUSES:
                continue
            location_value = _row_value(row, location_index)
            if location_index is not None and not _location_matches(
                location_value, location_id
            ):
                continue
            text = _clean_example(
                " ".join(
                    str(value).strip()
                    for value in row
                    if str(value).strip()
                ),
                allowed_cta,
            )
            if text:
                examples.append(text)
            if len(examples) >= max_examples:
                break
        if len(examples) >= max_examples:
            break

    if not examples:
        warnings.append("06/08 не дали активных примеров: нейтральный тон.")
    return StyleExamples(
        text="\n---\n".join(examples),
        warnings=tuple(dict.fromkeys(warnings)),
    )

"""Структурированные данные контент-плана и запасной парсер markdown."""

import re
from datetime import date, datetime, timedelta
from pathlib import Path

from .drafts import ContentPlanDraft
from ..sheets.errors import PlanParseError

_DATE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
_CONTENT_ROW = re.compile(r"^\|\s*\d+\s*\|")


def _split_date(value: str) -> date:
    try:
        return datetime.strptime(value.strip(), "%d.%m.%Y").date()
    except ValueError as exc:
        raise PlanParseError(f"Некорректная дата плана: {value!r}") from exc


def _topic_and_idea(value: str) -> tuple[str, str]:
    parts = [part.strip() for part in value.split("·") if part.strip()]
    if not parts:
        return "", ""
    return parts[0], " · ".join(parts[1:])


def drafts_from_slots(
    location_id: str,
    start: date,
    days: int,
    content_slots,
    free_slots,
) -> list[ContentPlanDraft]:
    """Собирает ровно по строке на день контент-плана."""
    period_end = start + timedelta(days=max(1, days) - 1)
    free_by_date = {
        getattr(slot, "date", None): str(getattr(slot, "topic", "")).strip()
        for slot in (free_slots or ())
        if getattr(slot, "date", None) is not None
    }
    drafts: list[ContentPlanDraft] = []
    for slot in content_slots or ():
        topic, idea = _topic_and_idea(str(getattr(slot, "topic", "")))
        slot_date = getattr(slot, "date", None)
        if slot_date is None:
            continue
        drafts.append(
            ContentPlanDraft(
                location_id=location_id,
                period_start=start.isoformat(),
                period_end=period_end.isoformat(),
                date=slot_date.isoformat(),
                day_of_week=str(getattr(slot, "weekday", "")),
                format=str(getattr(slot, "formation", "")),
                topic=topic,
                idea=idea,
                free_slots=free_by_date.get(slot_date, ""),
                notes="",
                status="draft",
            )
        )
    return drafts


def parse_plan_reply(
    text: str,
    *,
    location_id: str,
    start: date,
    days: int,
) -> list[ContentPlanDraft]:
    """Запасной парсер markdown-плана, если структурированных данных нет."""
    content_rows: list[tuple[str, str, str, str]] = []
    free_by_date: dict[date, str] = {}

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 3:
            continue
        if _CONTENT_ROW.match(line):
            if len(cells) < 5:
                continue
            date_value, weekday, formation, topic = (
                cells[1],
                cells[2],
                cells[3],
                cells[4],
            )
            try:
                _split_date(date_value)
            except PlanParseError:
                continue
            content_rows.append((date_value, weekday, formation, topic))
            continue
        if _DATE.match(cells[0]):
            try:
                day = _split_date(cells[0])
            except PlanParseError:
                continue
            free_by_date[day] = cells[2] if len(cells) > 2 else ""

    if not content_rows:
        raise PlanParseError(
            "В ответе ассистента не найдена таблица контент-плана."
        )

    period_end = start + timedelta(days=max(1, days) - 1)
    drafts: list[ContentPlanDraft] = []
    for date_value, weekday, formation, topic_value in content_rows:
        day = _split_date(date_value)
        topic, idea = _topic_and_idea(topic_value)
        drafts.append(
            ContentPlanDraft(
                location_id=location_id,
                period_start=start.isoformat(),
                period_end=period_end.isoformat(),
                date=day.isoformat(),
                day_of_week=weekday,
                format=formation,
                topic=topic,
                idea=idea,
                free_slots=free_by_date.get(day, ""),
                notes="",
                status="draft",
            )
        )
    return drafts


def load_plan_fixture(path: Path) -> str:
    """Читает markdown-фикстуру плана для тестов."""
    return Path(path).read_text(encoding="utf-8")

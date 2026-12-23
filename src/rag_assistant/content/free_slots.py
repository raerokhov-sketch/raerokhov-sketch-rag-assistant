"""Свободные окошки «Точки Красоты»: расчёт окон из отчёта по занятости.

Отчёт по занятости (``OccupancyReport``) — рабочие часы дня, список мастеров
и занятые интервалы. Модуль детерминированно считает свободные окна:

* диапазон: сегодня с 12:00 до закрытия, завтра с открытия до 14:00;
* приоритет: вечер сегодня → день сегодня → утро завтра;
* не больше 3 окон в публикации, слоты короче 30 минут отбрасываются;
* не больше двух интервалов на мастера;
* окно, занимающее весь рассматриваемый диапазон, — «весь день»;
* мастера с загрузкой 0% не называются: «подберём мастера под ваш запрос».

В публикацию не попадают проценты загрузки, занятые интервалы, длительности
(служебные минуты), полный список мастеров и предупреждения.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, time, timedelta
from pathlib import Path

from ..config import PROJECT_ROOT
from ..knowledge.locations import FREE_SLOTS_LOCATIONS, hashtag_allowed_for
from .drafts import POST_SOURCE_MODE_PLAN, PostDraft
from .entities import normalize_name
from .facts import Facts
from .post_source import FREE_SLOTS_TOPIC, MONTHS_GENITIVE, build_free_slots_row
from .safety import FREE_SLOTS_FORMAT, FREE_SLOTS_SAFE_PHRASE

DEFAULT_SCHEDULE_PATH = PROJECT_ROOT / "data" / "free_slots" / "schedule.json"

MIN_SLOT_MINUTES = 30
MAX_WINDOWS = 3
MAX_INTERVALS_PER_MASTER = 2
TODAY_RANGE_START = time(12, 0)
TOMORROW_RANGE_END = time(14, 0)
EVENING_START = time(17, 0)
FULL_DAY_LABEL = "весь день"
GENERIC_MASTER_PHRASE = "подберём мастера под ваш запрос"
MIN_TEXT_CHARS = 200
MAX_HASHTAGS = 4

SECTION_TODAY = "today"
SECTION_TOMORROW = "tomorrow"
SEGMENT_EVENING = "evening"
SEGMENT_DAY = "day"
SEGMENT_MORNING = "morning"
SEGMENT_PRIORITY = {
    SEGMENT_EVENING: 0,
    SEGMENT_DAY: 1,
    SEGMENT_MORNING: 2,
}
SECTION_TITLES = {
    SECTION_TODAY: "Сегодня",
    SECTION_TOMORROW: "Завтра утром",
}

FREE_SLOTS_TITLE = "Свободные окна на сегодня и завтра утром"
FREE_SLOTS_VISUAL = (
    "Карточка с окнами на сегодня и завтра утром: крупный заголовок и "
    "список времени, без фото клиентов и мастеров, без «до/после»."
)
FREE_SLOTS_NOTES = (
    "Окна рассчитаны из отчёта по занятости; служебные данные "
    "(загрузка, занятые интервалы, длительности) в текст не выводятся."
)
PADDING_SENTENCES = (
    "Свободные окна обновляются каждый день.",
    "Запись не обязательна, но рекомендуем заранее уточнить свободное время.",
    "Если удобного времени нет, администратор подскажет ближайшие варианты.",
    "Администратор подскажет удобное время и подберёт мастера под ваш запрос.",
)


class OccupancyReportError(ValueError):
    """Ошибка разбора отчёта по занятости."""


@dataclass(frozen=True)
class BusyInterval:
    """Занятый интервал мастера (служебные данные, в публикацию не выводятся)."""

    master: str
    start: time
    end: time

    def __post_init__(self) -> None:
        if not self.master.strip():
            raise ValueError("У занятого интервала не указан мастер.")
        if _minutes(self.end) <= _minutes(self.start):
            raise ValueError("Конец занятого интервала должен быть позже начала.")


@dataclass(frozen=True)
class OccupancyReport:
    """Отчёт по занятости одного дня."""

    day: date
    open_time: time
    close_time: time
    masters: tuple[str, ...]
    busy: tuple[BusyInterval, ...] = ()

    def __post_init__(self) -> None:
        if _minutes(self.close_time) <= _minutes(self.open_time):
            raise ValueError("Время закрытия должно быть позже открытия.")

    def all_masters(self) -> tuple[str, ...]:
        """Все мастера отчёта: явный список плюс упомянутые в записях."""
        names = [name for name in self.masters if name.strip()]
        for interval in self.busy:
            if interval.master not in names:
                names.append(interval.master)
        return tuple(names)

    def busy_by_master(self) -> dict[str, list[tuple[int, int]]]:
        result: dict[str, list[tuple[int, int]]] = {}
        for interval in self.busy:
            result.setdefault(interval.master, []).append(
                (_minutes(interval.start), _minutes(interval.end))
            )
        return result

    def busy_minutes(self, master: str) -> int:
        """Занятые минуты внутри рабочего дня (для расчёта загрузки)."""
        open_minutes = _minutes(self.open_time)
        close_minutes = _minutes(self.close_time)
        total = 0
        for start, end in self.busy_by_master().get(master, []):
            clipped_start = max(start, open_minutes)
            clipped_end = min(end, close_minutes)
            if clipped_end > clipped_start:
                total += clipped_end - clipped_start
        return total

    def workload_percent(self, master: str) -> float:
        """Загрузка мастера в процентах. Внутреннее значение, не для публикации."""
        working = _minutes(self.close_time) - _minutes(self.open_time)
        if working <= 0:
            return 0.0
        return round(self.busy_minutes(master) * 100.0 / working, 1)

    def zero_load_masters(self) -> tuple[str, ...]:
        """Мастера с загрузкой 0% за день: поимённо не выводятся."""
        return tuple(
            master for master in self.all_masters() if self.busy_minutes(master) == 0
        )


def _minutes(value: time) -> int:
    return value.hour * 60 + value.minute


def _clock(total: int) -> time:
    return time(total // 60, total % 60)


def _clock_text(total: int) -> str:
    return f"{total // 60:02d}:{total % 60:02d}"


def _date_label(day: date) -> str:
    return f"{day.day} {MONTHS_GENITIVE[day.month]}"


@dataclass(frozen=True)
class FreeWindow:
    """Свободное окно мастера."""

    day: date
    master: str
    start: time
    end: time
    section: str
    segment: str
    full_day: bool = False

    @property
    def start_minutes(self) -> int:
        return _minutes(self.start)

    @property
    def end_minutes(self) -> int:
        return _minutes(self.end)

    @property
    def duration_minutes(self) -> int:
        return self.end_minutes - self.start_minutes

    @property
    def label(self) -> str:
        if self.full_day:
            return FULL_DAY_LABEL
        return f"{_clock_text(self.start_minutes)}–{_clock_text(self.end_minutes)}"


@dataclass(frozen=True)
class FreeSlotsSelection:
    """Результат отбора окон для одной публикации."""

    windows: tuple[FreeWindow, ...] = ()
    generic_sections: tuple[str, ...] = ()
    today_day: date | None = None
    tomorrow_day: date | None = None

    @property
    def has_windows(self) -> bool:
        return bool(self.windows) or bool(self.generic_sections)


def _free_intervals(
    busy: list[tuple[int, int]],
    start: int,
    end: int,
) -> list[tuple[int, int]]:
    """Свободные интервалы внутри ``[start, end]`` за вычетом занятых."""
    clipped: list[tuple[int, int]] = []
    for busy_start, busy_end in sorted(busy):
        if busy_end <= start or busy_start >= end:
            continue
        piece = (max(busy_start, start), min(busy_end, end))
        if piece[1] <= piece[0]:
            continue
        if clipped and piece[0] <= clipped[-1][1]:
            clipped[-1] = (clipped[-1][0], max(clipped[-1][1], piece[1]))
        else:
            clipped.append(piece)
    free: list[tuple[int, int]] = []
    cursor = start
    for piece_start, piece_end in clipped:
        if piece_start > cursor:
            free.append((cursor, piece_start))
        cursor = max(cursor, piece_end)
    if cursor < end:
        free.append((cursor, end))
    return free


def _master_windows(
    report: OccupancyReport,
    master: str,
    *,
    range_start: int,
    range_end: int,
    section: str,
) -> list[FreeWindow]:
    """Свободные окна одного мастера в диапазоне (не короче 30 минут)."""
    busy = report.busy_by_master().get(master, [])
    free = _free_intervals(busy, range_start, range_end)
    windows: list[FreeWindow] = []
    for start, end in free:
        if end - start < MIN_SLOT_MINUTES:
            continue
        full_day = start <= range_start and end >= range_end
        if section == SECTION_TODAY:
            segment = (
                SEGMENT_EVENING
                if start >= _minutes(EVENING_START)
                else SEGMENT_DAY
            )
        else:
            segment = SEGMENT_MORNING
        windows.append(
            FreeWindow(
                day=report.day,
                master=master,
                start=_clock(start),
                end=_clock(end),
                section=section,
                segment=segment,
                full_day=full_day,
            )
        )
    if len(windows) > MAX_INTERVALS_PER_MASTER:
        ranked = sorted(
            windows,
            key=lambda item: (-item.duration_minutes, item.start_minutes),
        )
        windows = sorted(
            ranked[:MAX_INTERVALS_PER_MASTER],
            key=lambda item: item.start_minutes,
        )
    return windows


def _section_candidates(
    report: OccupancyReport | None,
    *,
    section: str,
    range_start: int,
    range_end: int,
) -> tuple[list[FreeWindow], bool]:
    """Кандидаты секции: окна названных мастеров и флаг обезличенных."""
    if report is None or range_end - range_start < MIN_SLOT_MINUTES:
        return [], False
    candidates: list[FreeWindow] = []
    for master in report.all_masters():
        if report.busy_minutes(master) <= 0:
            continue  # загрузка 0%: мастер поимённо не выводится
        candidates.extend(
            _master_windows(
                report,
                master,
                range_start=range_start,
                range_end=range_end,
                section=section,
            )
        )
    return candidates, bool(report.zero_load_masters())


def _today_range(report: OccupancyReport) -> tuple[int, int]:
    start = max(_minutes(report.open_time), _minutes(TODAY_RANGE_START))
    return start, _minutes(report.close_time)


def _tomorrow_range(report: OccupancyReport) -> tuple[int, int]:
    start = _minutes(report.open_time)
    return start, min(_minutes(report.close_time), _minutes(TOMORROW_RANGE_END))


def select_free_windows(
    today_report: OccupancyReport | None,
    tomorrow_report: OccupancyReport | None,
    *,
    limit: int = MAX_WINDOWS,
) -> FreeSlotsSelection:
    """Отбирает до ``limit`` окон: вечер сегодня → день сегодня → утро завтра."""
    candidates: list[FreeWindow] = []
    generic_sections: list[str] = []
    today_day: date | None = None
    tomorrow_day: date | None = None

    if today_report is not None:
        range_start, range_end = _today_range(today_report)
        if range_end - range_start >= MIN_SLOT_MINUTES:
            today_day = today_report.day
            found, generic = _section_candidates(
                today_report,
                section=SECTION_TODAY,
                range_start=range_start,
                range_end=range_end,
            )
            candidates.extend(found)
            if generic:
                generic_sections.append(SECTION_TODAY)
    if tomorrow_report is not None:
        range_start, range_end = _tomorrow_range(tomorrow_report)
        if range_end - range_start >= MIN_SLOT_MINUTES:
            tomorrow_day = tomorrow_report.day
            found, generic = _section_candidates(
                tomorrow_report,
                section=SECTION_TOMORROW,
                range_start=range_start,
                range_end=range_end,
            )
            candidates.extend(found)
            if generic:
                generic_sections.append(SECTION_TOMORROW)

    candidates.sort(
        key=lambda item: (
            SEGMENT_PRIORITY[item.segment],
            item.start_minutes,
            item.master,
            item.day,
        )
    )
    selected: list[FreeWindow] = []
    per_master: dict[str, int] = {}
    for window in candidates:
        if len(selected) >= max(0, limit):
            break
        used = per_master.get(window.master, 0)
        if used >= MAX_INTERVALS_PER_MASTER:
            continue
        per_master[window.master] = used + 1
        selected.append(window)
    return FreeSlotsSelection(
        windows=tuple(selected),
        generic_sections=tuple(generic_sections),
        today_day=today_day,
        tomorrow_day=tomorrow_day,
    )


def windows_block(selection: FreeSlotsSelection) -> str:
    """Блок подтверждённых окон: заголовки секций и строки «мастер — время»."""
    lines: list[str] = []
    for section in (SECTION_TODAY, SECTION_TOMORROW):
        section_windows = [
            window for window in selection.windows if window.section == section
        ]
        generic = section in selection.generic_sections
        if not section_windows and not generic:
            continue
        day = selection.today_day if section == SECTION_TODAY else selection.tomorrow_day
        header = SECTION_TITLES[section]
        lines.append(f"{header}, {_date_label(day)}:" if day else f"{header}:")
        for window in section_windows:
            lines.append(f"• {window.master} — {window.label}")
        if generic:
            lines.append(f"• {GENERIC_MASTER_PHRASE}")
    return "\n".join(lines)


def _profile_lines(facts: Facts | None) -> list[str]:
    if facts is None:
        return []
    profile = facts.profile or {}
    lines: list[str] = []
    address = str(profile.get("address", "")).strip()
    if address:
        lines.append(f"Адрес: {address}.")
    parts: list[str] = []
    phone = str(profile.get("phone", "")).strip()
    if phone:
        parts.append(f"по телефону {phone}")
    telegram = str(profile.get("telegram", "")).strip()
    if telegram:
        parts.append(f"в Telegram {telegram}")
    booking = str(profile.get("booking_url", "")).strip()
    if booking:
        parts.append(f"через онлайн-запись {booking}")
    if parts:
        lines.append("Записаться можно " + ", ".join(parts) + ".")
    return lines


def build_free_slots_text(
    selection: FreeSlotsSelection,
    *,
    facts: Facts | None = None,
    min_chars: int = MIN_TEXT_CHARS,
) -> str:
    """Собирает текст публикации из отобранных окон без служебных данных."""
    blocks = [f"{FREE_SLOTS_TITLE}."]
    block = windows_block(selection)
    if block:
        blocks.append(block)
    tail = [*_profile_lines(facts), f"{FREE_SLOTS_SAFE_PHRASE}."]
    blocks.append("\n".join(tail))
    text = "\n\n".join(blocks)
    for sentence in PADDING_SENTENCES:
        if len(text) >= min_chars:
            break
        text = f"{text}\n{sentence}"
    return text


def _hashtags_for(facts: Facts | None, location_id: str) -> str:
    if facts is None:
        return ""
    tags: list[str] = []
    for tag, geo in facts.hashtags:
        if not hashtag_allowed_for(geo, location_id):
            continue
        if tag not in tags:
            tags.append(tag)
        if len(tags) >= MAX_HASHTAGS:
            break
    return " ".join(tags)


def build_free_slots_draft(
    location_id: str,
    *,
    today: date,
    today_report: OccupancyReport | None = None,
    tomorrow_report: OccupancyReport | None = None,
    facts: Facts | None = None,
    platform: str = "Telegram",
    min_chars: int = MIN_TEXT_CHARS,
) -> PostDraft | None:
    """Собирает черновик «Свободные окошки»; без окон возвращает ``None``."""
    if location_id not in FREE_SLOTS_LOCATIONS:
        raise ValueError(
            "Свободные окошки формируются только для локации Бабушкинской."
        )
    selection = select_free_windows(today_report, tomorrow_report)
    if not selection.has_windows:
        return None
    text = build_free_slots_text(selection, facts=facts, min_chars=min_chars)
    return PostDraft(
        plan_id="",
        date=today.isoformat(),
        location_id=location_id,
        platform=platform,
        format=FREE_SLOTS_FORMAT,
        topic=FREE_SLOTS_TOPIC,
        title=FREE_SLOTS_TITLE,
        text=text,
        hashtags=_hashtags_for(facts, location_id),
        cta=f"{FREE_SLOTS_SAFE_PHRASE}.",
        visual_description=FREE_SLOTS_VISUAL,
        notes=FREE_SLOTS_NOTES,
        source_mode=POST_SOURCE_MODE_PLAN,
    )


def build_free_slots_plan_row(
    location_id: str,
    *,
    today: date,
    today_report: OccupancyReport | None = None,
    tomorrow_report: OccupancyReport | None = None,
) -> dict | None:
    """Строка-основание для CQG: окна из отчёта; без окон — ``None``."""
    selection = select_free_windows(today_report, tomorrow_report)
    if not selection.has_windows:
        return None
    return build_free_slots_row(
        location_id,
        date_value=today,
        free_slots_text=windows_block(selection),
    )


def load_occupancy_reports(
    path: Path | str | None = None,
) -> dict[date, OccupancyReport]:
    """Читает отчёты по занятости из JSON-файла расписания."""
    schedule_path = Path(path) if path is not None else DEFAULT_SCHEDULE_PATH
    if not schedule_path.is_file():
        raise FileNotFoundError(f"Файл отчёта по занятости не найден: {schedule_path}")
    try:
        payload = json.loads(schedule_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OccupancyReportError(f"Не удалось прочитать расписание: {exc}") from exc
    rows = payload.get("schedule") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise OccupancyReportError("Ожидался список «schedule» с отчётами по дням.")
    reports: dict[date, OccupancyReport] = {}
    for index, row in enumerate(rows, start=1):
        report = _parse_report(row, index)
        reports[report.day] = report
    return reports


def _parse_time(value: object, label: str, row_number: int) -> time:
    text = str(value or "").strip()
    try:
        return time.fromisoformat(text)
    except ValueError as exc:
        raise OccupancyReportError(
            f"Строка {row_number}: некорректное время «{label}»: {text!r}."
        ) from exc


def _parse_report(row: object, row_number: int) -> OccupancyReport:
    if not isinstance(row, dict):
        raise OccupancyReportError(f"Строка {row_number}: ожидался объект дня.")
    raw_day = str(row.get("date", "")).strip()
    try:
        day = date.fromisoformat(raw_day)
    except ValueError as exc:
        raise OccupancyReportError(
            f"Строка {row_number}: некорректная дата {raw_day!r}."
        ) from exc
    open_time = _parse_time(row.get("open"), "open", row_number)
    close_time = _parse_time(row.get("close"), "close", row_number)
    raw_masters = row.get("masters") or []
    if not isinstance(raw_masters, list):
        raise OccupancyReportError(
            f"Строка {row_number}: «masters» должен быть списком имён."
        )
    masters = tuple(
        " ".join(str(name).split()) for name in raw_masters if str(name).strip()
    )
    busy: list[BusyInterval] = []
    for item in row.get("busy") or []:
        if not isinstance(item, dict):
            raise OccupancyReportError(
                f"Строка {row_number}: занятой интервал должен быть объектом."
            )
        try:
            busy.append(
                BusyInterval(
                    master=" ".join(str(item.get("master", "")).split()),
                    start=_parse_time(item.get("start"), "busy.start", row_number),
                    end=_parse_time(item.get("end"), "busy.end", row_number),
                )
            )
        except ValueError as exc:
            raise OccupancyReportError(f"Строка {row_number}: {exc}") from exc
    try:
        return OccupancyReport(
            day=day,
            open_time=open_time,
            close_time=close_time,
            masters=masters,
            busy=tuple(busy),
        )
    except ValueError as exc:
        raise OccupancyReportError(f"Строка {row_number}: {exc}") from exc


def load_schedule_for_day(
    target_day: date,
    path: Path | str | None = None,
) -> tuple[OccupancyReport | None, OccupancyReport | None]:
    """Отчёты на дату публикации и на следующий день (утро завтра)."""
    reports = load_occupancy_reports(path)
    return reports.get(target_day), reports.get(target_day + timedelta(days=1))

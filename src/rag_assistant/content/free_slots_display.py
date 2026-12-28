"""Показ свободных окон: времена НАЧАЛА записи, должности и мастера.

Пост и картинка «Свободных окошек» показывают только время начала записи:

* из каждого свободного интервала берётся его начало (14:20);
* следующие варианты — через ``STEP_MINUTES`` от предыдущего
  (14:20 → 17:20 → 20:20), пока вариант не превысит последнее допустимое
  начало = конец интервала минус ``MIN_SERVICE_MINUTES``;
* запись не заканчивается позже конца рабочего времени: для интервала до
  22:00 последнее начало 21:00, само 22:00 не выводится;
* интервал короче ``MIN_SERVICE_MINUTES`` вариантов не даёт, короткие
  (60–90 минут) — одно время начала.

Длительности («60 мин»), конец интервала и конец рабочего дня в публикацию не
попадают. Слоты группируются по должности из столбца «Должность» таблицы
расписания (YClients), внутри группы — строки по мастерам::

    Мастер маникюра и педикюра
    Карина: 10:00, 13:00, 15:30, 20:20
    Людмила: 10:00, 12:30
    Мастер парикмахер
    Ляля: 10:00, 16:00

Порядок групп — по первому появлению должности в таблице за выбранный день,
мастера внутри группы — в порядке таблицы, имя — как записано в таблице (только
имя, без фамилии). Строки без должности собираются в общий блок без заголовка.
Лимиты: ``MAX_WINDOWS`` вариантов на мастера и ``MAX_WINDOWS_TOTAL`` на пост;
при превышении сначала сокращаются слоты у мастеров (но не ниже
``MIN_MASTER_WINDOWS``), затем по кругу между группами сокращается число
мастеров. «и ещё N» не пишется.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date

from ..config import (
    SLOTS_MAX_WINDOWS,
    SLOTS_MAX_WINDOWS_TOTAL,
    SLOTS_MIN_SERVICE_MINUTES,
    SLOTS_STEP_MINUTES,
)
from .post_source import MONTHS_GENITIVE
from .validators import WEEKDAY_NAMES

STEP_MINUTES = SLOTS_STEP_MINUTES
MIN_SERVICE_MINUTES = SLOTS_MIN_SERVICE_MINUTES
MAX_WINDOWS = SLOTS_MAX_WINDOWS
MAX_WINDOWS_TOTAL = SLOTS_MAX_WINDOWS_TOTAL
# Ниже двух слотов на мастера не сокращаем: сначала уменьшается число мастеров.
MIN_MASTER_WINDOWS = 2

SECTION_TODAY = "today"
SECTION_TOMORROW = "tomorrow"
SECTION_TITLES = {
    SECTION_TODAY: "Сегодня",
    SECTION_TOMORROW: "Завтра утром",
}
# День без свободных окон остаётся в публикации отдельной секцией с этим текстом.
EMPTY_DAY_TEXT = "Свободных окон нет."
REL_LABELS = {0: "Сегодня", 1: "Завтра", 2: "Послезавтра"}
WEEKDAYS_LOWER = tuple(name.lower() for name in WEEKDAY_NAMES)
# Завтрашнее утро: окна обрезаются по 12:00; начало ровно в 12:00 не выводится,
# потому что запись должна закончиться не позже границы (12:00 + услуга).
MORNING_END_MINUTES = 12 * 60
GROUP_SEPARATOR = ": "
TIME_SEPARATOR = ", "
NO_POSITION_TITLE = ""

Window = tuple[int, int]


def clock_text(minutes: int) -> str:
    """Минуты от начала суток → «ЧЧ:ММ»."""
    value = max(0, int(minutes))
    return f"{value // 60:02d}:{value % 60:02d}"


def parse_hours_close_minutes(hours: object) -> int | None:
    """Часы работы «10:00–22:00» → 1320 (минуты закрытия); не распознано — None.

    Берётся последнее время из строки профиля локации: правило закрытия —
    последнее показываемое начало не позже (закрытие − ``MIN_SERVICE_MINUTES``).
    """
    times = re.findall(r"(\d{1,2})[:.](\d{2})", str(hours or ""))
    parsed: list[int] = []
    for raw_hour, raw_minute in times:
        hour, minute = int(raw_hour), int(raw_minute)
        if 0 <= hour <= 24 and 0 <= minute < 60:
            parsed.append(hour * 60 + minute)
    if len(parsed) < 2:
        return None
    closing = parsed[-1]
    return closing if closing > 0 else None


def day_section_label(day: date, today: date | None) -> str:
    """Метка секции даты: «Сегодня, 28 декабря», «Завтра, 29 декабря»,
    «Послезавтра, 30 декабря», иначе «31 декабря, четверг»."""
    month = MONTHS_GENITIVE[day.month]
    if today is not None:
        delta = (day - today).days
        relative = REL_LABELS.get(delta)
        if relative:
            return f"{relative}, {day.day} {month}"
    return f"{day.day} {month}, {WEEKDAYS_LOWER[day.weekday()]}"


def position_title(value: object) -> str:
    """Должность как записана в таблице: только лишние пробелы убираются."""
    return " ".join(str(value or "").split())


def start_variants(start_minute: int, end_minute: int) -> tuple[int, ...]:
    """Времена начала записи внутри свободного интервала.

    Первый вариант — начало интервала, следующие — через ``STEP_MINUTES``,
    пока вариант не превышает ``end_minute - MIN_SERVICE_MINUTES``.
    """
    start = int(start_minute)
    end = int(end_minute)
    if end - start < MIN_SERVICE_MINUTES or STEP_MINUTES <= 0:
        return ()
    last_allowed = end - MIN_SERVICE_MINUTES
    variants: list[int] = []
    current = start
    while current <= last_allowed:
        variants.append(current)
        current += STEP_MINUTES
    return tuple(variants)


def clip_morning(window: Window) -> Window | None:
    """Окно в границах завтрашнего утра (до 12:00); ``None`` — утро уже прошло."""
    start, end = window
    if start >= MORNING_END_MINUTES:
        return None
    clipped_end = min(int(end), MORNING_END_MINUTES)
    if clipped_end - int(start) < MIN_SERVICE_MINUTES:
        return None
    return (int(start), clipped_end)


@dataclass(frozen=True)
class MasterSlots:
    """Строка мастера: имя как в таблице и времена начала по возрастанию."""

    name: str = ""
    starts: tuple[int, ...] = ()

    @property
    def has_name(self) -> bool:
        return bool(self.name)

    def text(self) -> str:
        """«Карина: 10:00, 13:00» или «10:00, 13:00» без имени."""
        times = TIME_SEPARATOR.join(clock_text(value) for value in self.starts)
        if not times:
            return ""
        return f"{self.name}{GROUP_SEPARATOR}{times}" if self.has_name else times


@dataclass(frozen=True)
class SlotGroup:
    """Группа одной должности: заголовок и строки мастеров в порядке таблицы."""

    title: str = NO_POSITION_TITLE
    masters: tuple[MasterSlots, ...] = ()

    @property
    def has_title(self) -> bool:
        return bool(self.title)

    @property
    def has_names(self) -> bool:
        return any(master.has_name for master in self.masters)

    @property
    def starts(self) -> tuple[int, ...]:
        """Все времена начала группы (объединение по мастерам, по возрастанию)."""
        return tuple(
            sorted({value for master in self.masters for value in master.starts})
        )

    def text(self) -> str:
        """Однострочный вид группы: «Мастер маникюра: 10:00, 11:30»."""
        times = TIME_SEPARATOR.join(clock_text(value) for value in self.starts)
        if not times:
            return ""
        return f"{self.title}{GROUP_SEPARATOR}{times}" if self.has_title else times

    def lines(self) -> list[str]:
        """Строки группы: заголовок должности и по строке на мастера."""
        lines: list[str] = []
        if self.has_title:
            lines.append(self.title)
        for master in self.masters:
            text = master.text()
            if text:
                lines.append(text)
        return lines


@dataclass(frozen=True)
class SlotsSection:
    """Секция публикации: «Сегодня» или «Завтра утром» с группами должностей."""

    key: str = SECTION_TODAY
    day: date | None = None
    groups: tuple[SlotGroup, ...] = ()
    # Готовая метка даты («Сегодня, 28 декабря», «31 декабря, четверг»);
    # пусто — прежний заголовок по key («Сегодня» / «Завтра утром»).
    label: str = ""
    # Текст дня без свободных окон: секция остаётся в публикации.
    empty_note: str = ""

    @property
    def starts(self) -> tuple[int, ...]:
        return tuple(
            sorted({value for group in self.groups for value in group.starts})
        )

    @property
    def has_windows(self) -> bool:
        return bool(self.starts)

    @property
    def has_empty_note(self) -> bool:
        """День без окон: секция показывается с текстом «Свободных окон нет.»."""
        return not self.has_windows and bool(self.empty_note)

    @property
    def shown(self) -> bool:
        """Секция попадает в публикацию (окна или текст пустого дня)."""
        return self.has_windows or self.has_empty_note

    def header(self) -> str:
        """«Сегодня, 24 декабря:» / «Завтра утром, 25 декабря:» / «Сегодня:»."""
        if self.label:
            return f"{self.label}:"
        title = SECTION_TITLES.get(self.key, "")
        if self.day is None:
            return f"{title}:"
        month = MONTHS_GENITIVE[self.day.month]
        return f"{title}, {self.day.day} {month}:"

    def date_line(self) -> str:
        """Строка даты без двоеточия: «Сегодня, 24 декабря»."""
        return self.header().rstrip(":")

    def lines(self) -> list[str]:
        lines = [self.header()]
        if not self.groups and self.empty_note:
            lines.append(self.empty_note)
            return lines
        for group in self.groups:
            lines.extend(group.lines())
        return lines


def _spread(values: Sequence[int], limit: int) -> tuple[int, ...]:
    """Не больше ``limit`` значений, равномерно разнесённых по дню.

    Сохраняются самое раннее и самое позднее из допустимых времён (после
    правила закрытия), промежуточные берутся ближайшими к равномерным
    позициям: варианты остаются «утро / день / вечер», порядок — по
    возрастанию. Крайние значения — только допустимые, а не «крайние ради
    крайних».
    """
    ordered = tuple(sorted(values))
    if limit <= 0:
        return ()
    if len(ordered) <= limit:
        return ordered
    if limit == 1:
        return (ordered[0],)
    picked: list[int] = []
    total = len(ordered) - 1
    for index in range(limit):
        position = round(index * total / (limit - 1))
        while position in picked and position + 1 < len(ordered):
            position += 1
        while position in picked:
            position -= 1
        picked.append(position)
    return tuple(ordered[index] for index in sorted(picked))


def _limit_masters(group: SlotGroup, limit: int) -> SlotGroup:
    """Не больше ``limit`` времён у каждого мастера (равномерно по дню)."""
    return replace(
        group,
        masters=tuple(
            replace(master, starts=_spread(master.starts, limit))
            for master in group.masters
        ),
    )


def _limit_groups(groups: Sequence[SlotGroup], limit: int) -> tuple[SlotGroup, ...]:
    """Лимит вариантов на мастера (по умолчанию ``MAX_WINDOWS``)."""
    return tuple(_limit_masters(group, limit) for group in groups)


def _apply_total_limit(
    groups: Sequence[SlotGroup], limit: int
) -> tuple[SlotGroup, ...]:
    """Лимит вариантов на весь пост без «и ещё N».

    Сначала сокращаются слоты у мастеров, у которых их больше
    ``MIN_MASTER_WINDOWS`` (равномерно по дню), затем по кругу между группами
    уменьшается число мастеров — у группы удаляется последний по порядку
    таблицы мастер. Если у мастеров уже по одному слоту, убираются целые
    группы (последние по порядку); группа без мастеров исчезает из публикации.
    """
    if limit <= 0:
        return ()

    def total() -> int:
        return sum(len(master.starts) for group in work for master in group)

    work: list[list[MasterSlots]] = [
        [replace(master, starts=tuple(master.starts)) for master in group.masters]
        for group in groups
    ]
    if total() <= limit:
        return tuple(groups)
    # 1. Сокращаем слоты у мастеров, но не ниже MIN_MASTER_WINDOWS.
    while total() > limit:
        candidates = [
            (len(master.starts), group_index, master_index)
            for group_index, group in enumerate(work)
            for master_index, master in enumerate(group)
            if len(master.starts) > MIN_MASTER_WINDOWS
        ]
        if not candidates:
            break
        candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
        _count, group_index, master_index = candidates[0]
        master = work[group_index][master_index]
        work[group_index][master_index] = replace(
            master, starts=_spread(master.starts, len(master.starts) - 1)
        )
    # 2. Сокращаем число мастеров по кругу между группами.
    while total() > limit:
        changed = False
        for group in work:
            if total() <= limit:
                break
            if len(group) <= 1:
                continue
            group.pop()
            changed = True
        if changed:
            continue
        # Осталось по одному слоту у мастеров: убираем целую группу, чтобы
        # лимит соблюдался и на карточке с двумя днями (секции сокращаются
        # равномерно, внутри секции может остаться меньше должностей).
        candidates = [
            (len(master.starts), group_index, master_index)
            for group_index, group in enumerate(work)
            for master_index, master in enumerate(group)
            if len(master.starts) > 1
        ]
        if not candidates:
            for index in range(len(work) - 1, -1, -1):
                if not work[index]:
                    continue
                work[index] = []
                break
            else:
                break
            continue
        candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
        _count, group_index, master_index = candidates[0]
        master = work[group_index][master_index]
        work[group_index][master_index] = replace(
            master, starts=_spread(master.starts, len(master.starts) - 1)
        )
    result: list[SlotGroup] = []
    for group, masters in zip(groups, work):
        kept = tuple(master for master in masters if master.starts)
        if kept:
            result.append(replace(group, masters=kept))
    return tuple(result)


def _row_parts(row) -> tuple[str, str, Iterable[Window]]:
    """Строка расписания: ``(должность, имя мастера, окна)``.

    Поддерживается и старый вид ``(должность, окна)`` — тогда имя пустое.
    """
    items = tuple(row)
    if len(items) >= 3:
        title, name, windows = items[0], items[1], items[2]
    elif len(items) == 2:
        title, name, windows = items[0], "", items[1]
    else:
        raise ValueError("Строка расписания должна быть (должность, окна).")
    return (
        position_title(title),
        " ".join(str(name or "").split()),
        windows or (),
    )


def build_section(
    key: str,
    day: date | None,
    rows: Iterable[tuple],
    *,
    limit_windows: int | None = None,
    limit_total: int | None = None,
    exact_starts: bool = False,
    close_minutes: int | None = None,
    label: str = "",
) -> SlotsSection:
    """Секция из строк расписания: ``(должность, мастер, [(начало, конец), ...])``.

    Порядок групп — по первому появлению должности в таблице, мастера внутри
    группы — в порядке таблицы. Строки без должности собираются в общий блок
    без заголовка в конце. Времена мастера уникальны и идут по возрастанию.

    ``exact_starts=True`` — окна уже являются готовыми временами начала записи
    (YClients): из окна берётся только начало, ``STEP_MINUTES`` и
    ``MIN_SERVICE_MINUTES`` не применяются. Для файла расписания флаг не нужен.

    ``close_minutes`` — минуты закрытия из часов работы локации (запуск 12Б-4):
    последнее показываемое начало не позже ``close_minutes -
    MIN_SERVICE_MINUTES``; правило применяется к обоим источникам ДО лимитов.
    ``label`` — готовая метка даты секции («Сегодня, 28 декабря» и т.п.).
    """
    titles: list[str] = []
    grouped: dict[str, list[list]] = {}
    untitled: list[list] = []
    last_allowed = (
        close_minutes - MIN_SERVICE_MINUTES if close_minutes is not None else None
    )
    for row in rows:
        title, name, windows = _row_parts(row)
        starts: set[int] = set()
        for window in windows:
            start, end = window
            if exact_starts:
                starts.add(int(start))
            else:
                starts.update(start_variants(start, end))
        if last_allowed is not None:
            starts = {value for value in starts if value <= last_allowed}
        if not starts:
            continue
        if not title:
            bucket = untitled
        else:
            if title not in grouped:
                grouped[title] = []
                titles.append(title)
            bucket = grouped[title]
        for entry in bucket:
            if entry[0] == name:
                entry[1].update(starts)
                break
        else:
            bucket.append([name, set(starts)])
    groups: list[SlotGroup] = []

    def make_group(title: str, bucket: list[list]) -> SlotGroup:
        return SlotGroup(
            title=title,
            masters=tuple(
                MasterSlots(name=name, starts=tuple(sorted(values)))
                for name, values in bucket
            ),
        )

    for title in titles:
        groups.append(make_group(title, grouped[title]))
    if untitled:
        groups.append(make_group(NO_POSITION_TITLE, untitled))
    limited = _limit_groups(
        groups, MAX_WINDOWS if limit_windows is None else limit_windows
    )
    limited = _apply_total_limit(
        limited, MAX_WINDOWS_TOTAL if limit_total is None else limit_total
    )
    return SlotsSection(key=key, day=day, groups=limited, label=label)


def limit_total_slots(
    groups: Sequence[SlotGroup], limit: int
) -> tuple[SlotGroup, ...]:
    """Публичная обёртка лимита на пост (слоты, затем число мастеров)."""
    return _apply_total_limit(groups, limit)


def format_section(section: SlotsSection) -> str:
    """Текст секции: заголовок дня, должности и строки мастеров."""
    return "\n".join(section.lines())


def format_sections(sections: Iterable[SlotsSection]) -> str:
    """Текст всех секций публикации (пустые секции пропускаются).

    Секция дня без окон показывается с текстом «Свободных окон нет.»
    (``empty_note``) и не пропускается молча.
    """
    return "\n".join(
        format_section(section) for section in sections if section.shown
    )


def has_positions(sections: Iterable[SlotsSection]) -> bool:
    """True, если хотя бы одна группа подписана должностью из таблицы."""
    return any(group.has_title for section in sections for group in section.groups)


def has_master_names(sections: Iterable[SlotsSection]) -> bool:
    """True, если хотя бы где-то выведены имена мастеров."""
    return any(
        group.has_names for section in sections for group in section.groups
    )

"""Показ свободных окон: времена НАЧАЛА записи, должности и мастера.

Пост и картинка «Свободных окошек» показывают только время начала записи:

* из каждого свободного интервала берётся его начало (14:20);
* следующие варианты — через ``STEP_MINUTES`` от предыдущего
  (14:20 → 17:20 → 20:20), пока вариант не превысит последнее допустимое
  начало = конец интервала минус ``MIN_GAP_MINUTES`` (30 минут: стрижка —
  норма, запуск 12Б-6);
* запись не заканчивается позже конца рабочего времени: для интервала до
  22:00 последнее начало 21:00 (закрытие минус ``MIN_SERVICE_MINUTES``),
  само 22:00 не выводится;
* интервал короче ``MIN_GAP_MINUTES`` вариантов не даёт, короткие
  (30–90 минут) — одно время начала;
* для сегодняшней даты начала показываются не раньше «сейчас по МСК +
  ``LEAD_MINUTES``» (60 минут, запуск 12Б-6); для других дат отступ не
  применяется;
* «завтра утром» — это «начало ≤ 12:00»: окно после 12:00 может продолжаться.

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
Лимиты: ``MAX_WINDOWS`` вариантов на мастера, ``MAX_TEXT_WINDOWS_TOTAL`` на
секцию текста поста и ``MAX_WINDOWS_TOTAL`` на секцию карточки (карточка
показывает подмножество времён текста). При превышении сначала сокращается
число времён у мастеров (но не ниже ``MIN_MASTER_WINDOWS``), затем по кругу
между группами — число мастеров; «и ещё N» не пишется.

Выбор времён мастера при сокращении (запуск 12Б-5, якоря 12Б-6) — по частям
дня: утро до 12:00, день 12:00–17:00, вечер с 17:00. Берётся по одному времени
из каждой непустой части: ближайшее к 11:00 утреннее, ближайшее к 14:30
дневное и ближайшее к 18:30 вечернее (самое раннее время больше не сохраняется
автоматически), остаток до лимита добирается равномерно по дню с шагом не
меньше 90 минут (если иначе не набрать — 60). Затем времена разводятся между
мастерами одной должности: пока у мастера есть альтернативы, его время не
повторяет время другого мастера группы (при малом выборе повторы допустимы).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from ..config import (
    PROJECT_TIMEZONE,
    SLOTS_LEAD_MINUTES,
    SLOTS_MAX_WINDOWS,
    SLOTS_MAX_WINDOWS_TOTAL,
    SLOTS_MIN_GAP_MINUTES,
    SLOTS_MIN_SERVICE_MINUTES,
    SLOTS_STEP_MINUTES,
    SLOTS_TEXT_MAX_WINDOWS_TOTAL,
)
from .post_source import MONTHS_GENITIVE
from .validators import WEEKDAY_NAMES

STEP_MINUTES = SLOTS_STEP_MINUTES
MIN_SERVICE_MINUTES = SLOTS_MIN_SERVICE_MINUTES
# Запуск 12Б-6: минимальное свободное окно после начала записи (30 минут —
# стрижка считается нормой) и отступ от текущего времени для сегодняшней даты.
MIN_GAP_MINUTES = SLOTS_MIN_GAP_MINUTES
LEAD_MINUTES = SLOTS_LEAD_MINUTES
MAX_WINDOWS = SLOTS_MAX_WINDOWS
# Лимит времён на секцию для карточки (и её подмножества на панели).
MAX_WINDOWS_TOTAL = SLOTS_MAX_WINDOWS_TOTAL
# Лимит времён на секцию для ТЕКСТА поста: карточка показывает подмножество.
MAX_TEXT_WINDOWS_TOTAL = SLOTS_TEXT_MAX_WINDOWS_TOTAL
# Ниже двух слотов на мастера не сокращаем: сначала уменьшается число мастеров.
MIN_MASTER_WINDOWS = 2
# Части дня для выбора времён мастера (запуск 12Б-5): утро — до 12:00, день —
# с 12:00 до 17:00, вечер — с 17:00 до последнего допустимого начала.
DAY_END_MINUTES = 17 * 60
# Якоря частей дня (запуск 12Б-6): утро — ближайшее к 11:00, день — к 14:30,
# вечер — к 18:30. Самое раннее время больше не сохраняется автоматически.
MORNING_MIDDLE_MINUTES = 11 * 60
DAY_MIDDLE_MINUTES = 14 * 60 + 30
EVENING_MIDDLE_MINUTES = 18 * 60 + 30
# Соседние показанные времена стараемся разносить не меньше чем на 90 минут;
# если иначе лимит не набрать — смягчаем до 60 минут.
PICK_GAP_MINUTES = 90
PICK_GAP_RELAXED_MINUTES = 60
# Меньше двух времён у мастера не показываем, если свободных времён два и больше.
MIN_SHOWN_WINDOWS = 2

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
    пока вариант не превышает ``end_minute - MIN_GAP_MINUTES``: после начала
    должно остаться свободно не меньше 30 минут (запуск 12Б-6, стрижка —
    норма). Правило закрытия салона (закрытие минус
    ``SLOTS_MIN_SERVICE_MINUTES``) применяется отдельно в ``build_section``.
    """
    start = int(start_minute)
    end = int(end_minute)
    if end - start < MIN_GAP_MINUTES or STEP_MINUTES <= 0:
        return ()
    last_allowed = end - MIN_GAP_MINUTES
    variants: list[int] = []
    current = start
    while current <= last_allowed:
        variants.append(current)
        current += STEP_MINUTES
    return tuple(variants)


def clip_morning(window: Window) -> Window | None:
    """Окно в границах завтрашнего утра (начало не позже 12:00).

    ``MORNING_END_MINUTES`` — это «начало ≤ 12:00» (запуск 12Б-6): окно после
    12:00 может продолжаться, поэтому конец не обрезается; минимальное окно
    после начала проверяется обычным правилом ``MIN_GAP_MINUTES``.
    ``None`` — начало окна позже 12:00 или окно короче минимума.
    """
    start, end = window
    if int(start) > MORNING_END_MINUTES:
        return None
    if int(end) - int(start) < MIN_GAP_MINUTES:
        return None
    return (int(start), int(end))


def _local_now(now: datetime | None) -> datetime:
    """Момент времени по Москве (единая точка времени проекта)."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo(PROJECT_TIMEZONE))


def lead_floor_minutes(day: date | None, now: datetime | None) -> int | None:
    """Первое допустимое начало для сегодняшней даты: «сейчас + LEAD_MINUTES».

    Запуск 12Б-6: отступ ``SLOTS_LEAD_MINUTES`` (60 минут) заменяет прежнее
    правило «время ≤ сейчас» для сегодняшней даты; для других дат не
    применяется (``None``). Момент ``now=None`` — правило не применяется.
    """
    if day is None or now is None:
        return None
    local = _local_now(now)
    if day != local.date():
        return None
    return local.hour * 60 + local.minute + LEAD_MINUTES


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


def _nearest_clock(values: Sequence[int], center: float, *, later: bool = False) -> int:
    """Ближайшее к ``center`` время; при равенстве — раннее (или позднее)."""
    return min(
        values,
        key=lambda value: (abs(value - center), -value if later else value),
    )


def _even_targets(first: int, last: int, count: int) -> list[int]:
    """``count`` равномерных целевых времён на отрезке ``[first, last]``."""
    if count <= 1:
        return [int(first)]
    span = int(last) - int(first)
    return [int(first) + span * index // (count - 1) for index in range(count)]


def _fill_dayparts(
    ordered: Sequence[int], picked: Sequence[int], limit: int, gap: int
) -> list[int]:
    """Добор времён до ``limit`` равномерно по дню с шагом не меньше ``gap``.

    Сначала сохраняется самое позднее допустимое время, затем берутся
    ближайшие к равномерным целевым временам из оставшихся: цель, уже
    покрытая показанным временем, пропускается; время, которое стоит ближе
    ``gap`` к показанному, не добавляется.
    """
    chosen = sorted(set(picked))
    if len(chosen) >= limit:
        return chosen
    latest = int(ordered[-1])
    if latest not in chosen and all(abs(latest - value) >= gap for value in chosen):
        chosen = sorted([*chosen, latest])
    for target in _even_targets(ordered[0], ordered[-1], limit):
        if len(chosen) >= limit:
            break
        if any(abs(target - value) < gap for value in chosen):
            continue
        free = [
            value
            for value in ordered
            if value not in chosen
            and all(abs(value - other) >= gap for other in chosen)
        ]
        if not free:
            continue
        chosen = sorted([*chosen, _nearest_clock(free, target, later=True)])
    return chosen


def _spread(values: Sequence[int], limit: int) -> tuple[int, ...]:
    """Не больше ``limit`` времён мастера: по одному из каждой части дня.

    Запуск 12Б-6: самое раннее время больше не сохраняется автоматически —
    берётся ближайшее к якорю части дня: к 11:00 в утреннюю часть (до 12:00),
    к 14:30 в дневную (12:00–17:00), к 18:30 в вечернюю (с 17:00), если оно
    допустимо. Остаток до ``limit`` добирается равномерно по дню, соседние
    показанные времена стараемся разносить не меньше чем на 90 минут (если
    иначе лимит не набрать — на 60). Если времён у мастера не больше
    ``limit``, показываются все; меньше двух не бывает, когда свободных времён
    два и больше. Порядок результата — по возрастанию.
    """
    ordered = tuple(sorted(values))
    if limit <= 0:
        return ()
    if len(ordered) <= limit:
        return ordered
    if limit == 1:
        return (_nearest_clock(ordered, DAY_MIDDLE_MINUTES),)
    morning = [value for value in ordered if value < MORNING_END_MINUTES]
    day = [
        value for value in ordered if MORNING_END_MINUTES <= value < DAY_END_MINUTES
    ]
    evening = [value for value in ordered if value >= DAY_END_MINUTES]
    picked: list[int] = []
    if morning:
        picked.append(_nearest_clock(morning, MORNING_MIDDLE_MINUTES))
    if day:
        picked.append(_nearest_clock(day, DAY_MIDDLE_MINUTES))
    if evening:
        picked.append(_nearest_clock(evening, EVENING_MIDDLE_MINUTES))
    picked = sorted(set(picked))
    if len(picked) > limit:
        # Частей дня больше лимита: остаются самые разнесённые — первое и
        # последнее (утро и вечер), середину добрать уже нечем.
        picked = [picked[0], picked[-1]]
    picked = _fill_dayparts(ordered, picked, limit, PICK_GAP_MINUTES)
    picked = _fill_dayparts(ordered, picked, limit, PICK_GAP_RELAXED_MINUTES)
    # Последний добор: равномерные цели уже покрыты показанными временами, но
    # лимит не выбран — берём самое удалённое от показанных время с шагом не
    # меньше 60 минут (близкие времена по-прежнему не дублируются).
    while len(picked) < limit:
        free = [
            value
            for value in ordered
            if value not in picked
            and all(
                abs(value - other) >= PICK_GAP_RELAXED_MINUTES for other in picked
            )
        ]
        if not free:
            break
        far = max(
            free,
            key=lambda value: (min(abs(value - other) for other in picked), value),
        )
        picked = sorted([*picked, far])
    if len(picked) < min(MIN_SHOWN_WINDOWS, len(ordered)):
        free = [value for value in ordered if value not in picked]
        if free:
            far = max(
                free,
                key=lambda value: (min(abs(value - other) for other in picked), value),
            )
            picked = sorted([*picked, far])
    return tuple(sorted(picked))


def _limit_masters(group: SlotGroup, limit: int) -> SlotGroup:
    """Не больше ``limit`` времён у каждого мастера (по частям дня)."""
    return replace(
        group,
        masters=tuple(
            replace(master, starts=_spread(master.starts, limit))
            for master in group.masters
        ),
    )


def _diversify_group(
    group: SlotGroup, pools: Sequence[Sequence[int]]
) -> SlotGroup:
    """Разведение времён между мастерами одной должности (запуск 12Б-6).

    Старается не повторять одно и то же время у разных мастеров, пока есть
    альтернативы: время, уже занятое другим мастером группы, заменяется
    ближайшим свободным временем из полного набора мастера (``pools``).
    Число времён у мастера не меняется; при малом выборе повторы допустимы.
    """
    used: set[int] = set()
    masters: list[MasterSlots] = []
    for master, pool in zip(group.masters, pools):
        chosen = list(master.starts)
        repeats = [value for value in chosen if value in used]
        if repeats:
            kept = [value for value in chosen if value not in used]
            extras = [
                value
                for value in pool
                if value not in used and value not in kept
            ]
            for value in repeats:
                if not extras:
                    kept.append(value)  # альтернатив нет — повтор допустим
                    continue
                best = min(extras, key=lambda item: (abs(item - value), item))
                extras.remove(best)
                kept.append(best)
            chosen = kept
        starts = tuple(sorted(set(chosen)))
        used.update(starts)
        masters.append(replace(master, starts=starts))
    return replace(group, masters=tuple(masters))


def _limit_groups(groups: Sequence[SlotGroup], limit: int) -> tuple[SlotGroup, ...]:
    """Лимит вариантов на мастера (по умолчанию ``MAX_WINDOWS``).

    После выбора времён по частям дня выполняется разведение между мастерами
    одной должности: пока у мастера есть альтернативы, его время не повторяет
    время другого мастера группы (запуск 12Б-6). Разведение детерминировано и
    не зависит от общего лимита поста, поэтому карточка (меньший лимит)
    остаётся подмножеством текста поста.
    """
    result: list[SlotGroup] = []
    for group in groups:
        pools = [master.starts for master in group.masters]
        limited = _limit_masters(group, limit)
        result.append(_diversify_group(limited, pools))
    return tuple(result)


def _apply_total_limit(
    groups: Sequence[SlotGroup], limit: int
) -> tuple[SlotGroup, ...]:
    """Лимит вариантов на весь пост без «и ещё N».

    Сначала сокращаются слоты у мастеров, у которых их больше
    ``MIN_MASTER_WINDOWS`` (выбор по частям дня: 4 → 3 → 2), затем по кругу
    между группами уменьшается число мастеров — у группы удаляется последний по
    порядку таблицы мастер. Если у мастеров уже по одному слоту, убираются
    целые группы (последние по порядку); группа без мастеров исчезает из
    публикации.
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
    now: datetime | None = None,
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

    ``now`` — момент формирования публикации (запуск 12Б-6): для сегодняшней
    даты начала показываются не раньше «сейчас по МСК + ``LEAD_MINUTES``»
    (60 минут); для других дат отступ не применяется. Секция «Завтра утром»
    (``key == SECTION_TOMORROW``) дополнительно ограничивает начала границей
    ``MORNING_END_MINUTES`` (12:00 включительно).
    """
    titles: list[str] = []
    grouped: dict[str, list[list]] = {}
    untitled: list[list] = []
    last_allowed = (
        close_minutes - MIN_SERVICE_MINUTES if close_minutes is not None else None
    )
    first_allowed = lead_floor_minutes(day, now)
    morning_limit = MORNING_END_MINUTES if key == SECTION_TOMORROW else None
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
        if first_allowed is not None:
            starts = {value for value in starts if value >= first_allowed}
        if morning_limit is not None:
            starts = {value for value in starts if value <= morning_limit}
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

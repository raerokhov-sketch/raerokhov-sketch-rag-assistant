"""Пост «Свободные окошки» из таблицы расписания Google Sheets (запуск 8).

Источник — те же данные, что и ответы бота о свободных окнах
(``rag_assistant.schedule``): строки «мастер-день» филиала локации
(``branch_for_location``) и свободные интервалы из таблицы. Правила окон
берутся из ``schedule.get_free_windows``: прошедшие окна скрываются, начало
идущего окна округляется до 5 минут, окна короче 30 минут не показываются,
фильтр по филиалу локации.

Публикация детерминированная: заголовок «Свободные окошки на ДД.ММ», строки
мастеров (не больше 5 окон на мастера, остальные «и другие») или общий список
времён начала без имён (``SLOTS_POST_SHOW_MASTERS=false``), «по данным на
ЧЧ:ММ» (время получения расписания) и стандартный CTA локации. Имена мастеров
— только первое слово имени. Текст проходит ``sanitize_text`` и канонизацию
места; гарантий и обещаний в тексте нет. Сторис получает поля title/offer/cta
из тех же окон с общими лимитами ``story.STORY_LIMITS``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Sequence
from zoneinfo import ZoneInfo

from .. import schedule
from ..config import PROJECT_TIMEZONE, SLOTS_POST_SHOW_MASTERS
from ..knowledge.locations import (
    FREE_SLOTS_LOCATIONS,
    LOCATION_TK_BB,
    hashtag_allowed_for,
)
from . import free_slots_display as display
from .contacts import Contacts, profile_lines
from .drafts import POST_SOURCE_MODE_PLAN, PostDraft
from .facts import Facts
from .free_slots import PADDING_SENTENCES
from .place_names import canonicalize_place_names
from .post_source import (
    FREE_SLOTS_TOPIC,
    MONTHS_GENITIVE,
    build_free_slots_row,
    project_today,
)
from .safety import FREE_SLOTS_FORMAT, FREE_SLOTS_SAFE_PHRASE, sanitize_text
from .story import (
    STORY_CAPTION_LIMIT,
    STORY_CTA_LIMIT,
    STORY_OFFER_LIMIT,
    STORY_TITLE_LIMIT,
    StoryText,
    attach_story_contacts,
    shorten_to_limit,
)

MIN_TEXT_CHARS = 200
MAX_HASHTAGS = 4
# Общий список времён без имён (SLOTS_POST_SHOW_MASTERS=false): не больше 10.
MAX_START_TIMES = 10
# Источник окон: файл расписания (прежний путь) или YClients API (запуск 12Б).
SOURCE_FILE = "file"
SOURCE_YCLIENTS = "yclients"
SOURCE_TITLES = {
    SOURCE_YCLIENTS: "YClients",
    SOURCE_FILE: "файл расписания",
}
SLOTS_POST_TITLE = "Свободные окошки"
SLOTS_STORY_CTA = "Запись у администратора"
DATA_NOTE_TEMPLATE = "По данным на {time}."
START_TIMES_PREFIX = "Свободные окна: "
HOUSE_HOURS_PREFIX = "Часы работы: "
SLOTS_POST_VISUAL = (
    "Спокойный фон: светлый интерьер салона красоты без людей или нейтральная "
    "текстура и предметы на столе, мягкий свет, приглушённые тона; свободное "
    "место по центру и в правом верхнем углу для панели и логотипа."
)
SLOTS_POST_NOTES = (
    "Окна взяты из таблицы расписания; служебные данные (загрузка, занятые "
    "интервалы, длительности) в текст не выводятся."
)


@dataclass(frozen=True)
class ScheduleSlots:
    """Свободные окна филиала локации на дату из таблицы расписания."""

    day: date
    masters: tuple[schedule.MasterWindows, ...] = ()
    fetched_at: datetime | None = None
    from_cache: bool = False
    # Источник окон: SOURCE_FILE (таблица расписания) или SOURCE_YCLIENTS.
    # Для YClients времена — готовые начала записи (STEP/MIN_SERVICE не нужны).
    source: str = ""

    @property
    def has_rows(self) -> bool:
        """В таблице есть строки филиала на эту дату."""
        return bool(self.masters)

    @property
    def visible(self) -> tuple[schedule.MasterWindows, ...]:
        """Мастера, у которых есть хотя бы одно окно не короче 30 минут."""
        return tuple(item for item in self.masters if item.windows)

    @property
    def has_windows(self) -> bool:
        return bool(self.visible)


def collect_schedule_slots(
    location_id: str,
    day: date,
    *,
    now: datetime | None = None,
) -> ScheduleSlots | None:
    """Окна филиала локации на дату; ``None`` — таблица или филиал не заданы.

    ``None`` возвращается, когда ``SCHEDULE_SHEET_ID`` не задан или у локации
    нет филиала (``branch_for_location``): для Бабушкинской (TK/TK_BB) бот
    тогда использует прежний отчёт ``data/free_slots/schedule.json``, а для
    Беляево окон нет. Ошибки получения расписания не скрываются: обработчик
    показывает их как ответ о расписании.
    """
    if not schedule.is_configured():
        return None
    branch = schedule.branch_for_location(location_id)
    if not branch:
        return None
    data = schedule.load_schedule()
    masters = schedule.get_free_windows(
        day,
        branch,
        min_minutes=schedule.MIN_VISIBLE_WINDOW_MINUTES,
        now=now,
        data=data,
    )
    fetched_at = data.fetched_at or now or datetime.now(timezone.utc)
    return ScheduleSlots(
        day=day,
        masters=masters,
        fetched_at=fetched_at,
        from_cache=data.from_cache,
        source=SOURCE_FILE,
    )


def _ordered_visible(slots: ScheduleSlots) -> tuple[schedule.MasterWindows, ...]:
    """Мастера с окнами по времени первого окна (стабильный порядок)."""
    return tuple(
        sorted(
            slots.visible,
            key=lambda item: (
                item.windows[0].start_minute if item.windows else 24 * 60,
                item.master,
            ),
        )
    )


def _first_name(master: str) -> str:
    """Только имя без фамилии: «Ляля Ахметханова» → «Ляля»."""
    parts = str(master or "").split()
    return parts[0] if parts else ""


def _unique_starts(slots: ScheduleSlots) -> list[str]:
    """Времена начала окон (по возрастанию, без повторов)."""
    starts: list[str] = []
    for item in _ordered_visible(slots):
        for window in sorted(item.windows, key=lambda value: value.start_minute):
            if window.start not in starts:
                starts.append(window.start)
    return starts


def _group_title(item: schedule.MasterWindows) -> str:
    """Заголовок группы: должность из таблицы, иначе пусто.

    Должность из столбца «Должность» подписывает группу. Если столбца нет, имя
    мастера становится заголовком строки (см. :func:`_master_name`).
    """
    return display.position_title(getattr(item, "position", ""))


def _master_name(item: schedule.MasterWindows) -> str:
    """Имя мастера для строки: только имя без фамилии при ``SLOTS_POST_SHOW_MASTERS``."""
    if not SLOTS_POST_SHOW_MASTERS:
        return ""
    return _first_name(item.master)


def _master_rows(
    slots: ScheduleSlots,
) -> list[tuple[str, str, list[tuple[int, int]]]]:
    """Строки видимых мастеров: ``(должность, имя, окна)`` в порядке таблицы.

    Порядок групп — по первому появлению должности строки, мастера внутри
    группы — в порядке таблицы (``schedule.get_free_windows`` сохраняет его).
    """
    rows: list[tuple[str, str, list[tuple[int, int]]]] = []
    for item in slots.visible:
        windows = [
            (window.start_minute, window.end_minute)
            for window in sorted(item.windows, key=lambda value: value.start_minute)
        ]
        if windows:
            rows.append((_group_title(item), _master_name(item), windows))
    return rows


def _morning_rows(
    tomorrow_slots: ScheduleSlots | None,
) -> list[tuple[str, str, list[tuple[int, int]]]]:
    """Завтрашние окна до 12:00 в том же виде ``(должность, имя, окна)``."""
    if tomorrow_slots is None:
        return []
    rows: list[tuple[str, str, list[tuple[int, int]]]] = []
    for item in tomorrow_slots.visible:
        windows: list[tuple[int, int]] = []
        for window in sorted(item.windows, key=lambda value: value.start_minute):
            clipped = display.clip_morning((window.start_minute, window.end_minute))
            if clipped is not None:
                windows.append(clipped)
        if windows:
            rows.append((_group_title(item), _master_name(item), windows))
    return rows


def _is_today_post(
    slots: ScheduleSlots,
    tomorrow_slots: ScheduleSlots | None,
    today: date | None,
) -> bool:
    """Завтрашнее утро добавляется только к посту на сегодняшнюю дату."""
    if today is None or tomorrow_slots is None or slots.day != today:
        return False
    return tomorrow_slots.day == slots.day + timedelta(days=1)


def slots_sections(
    slots: ScheduleSlots,
    *,
    tomorrow_slots: ScheduleSlots | None = None,
    today: date | None = None,
    limit_windows: int | None = None,
    limit_total: int | None = None,
) -> tuple[display.SlotsSection, ...]:
    """Секции публикации: «Сегодня» и (для поста на сегодня) «Завтра утром».

    Окна завтрашнего утра обрезаются по 12:00: последнее допустимое начало —
    11:00 при минимальной услуге 60 минут, само 12:00 не выводится.
    ``limit_windows``/``limit_total`` переопределяют лимиты вариантов (для
    общего списка без имён они выше).
    """
    sections: list[display.SlotsSection] = []
    exact_starts = str(getattr(slots, "source", "") or "") == SOURCE_YCLIENTS
    current = display.build_section(
        display.SECTION_TODAY,
        slots.day,
        _master_rows(slots),
        limit_windows=limit_windows,
        limit_total=limit_total,
        exact_starts=exact_starts,
    )
    if current.has_windows:
        sections.append(current)
    if _is_today_post(slots, tomorrow_slots, today):
        morning = display.build_section(
            display.SECTION_TOMORROW,
            tomorrow_slots.day,
            _morning_rows(tomorrow_slots),
            limit_windows=limit_windows,
            limit_total=limit_total,
            exact_starts=exact_starts,
        )
        if morning.has_windows:
            sections.append(morning)
    return tuple(sections)


def windows_block(
    slots: ScheduleSlots,
    *,
    tomorrow_slots: ScheduleSlots | None = None,
    today: date | None = None,
) -> str:
    """Блок окон публикации: только времена НАЧАЛА записи.

    Группы — по должности из таблицы, внутри группы строки мастеров
    («Мастер маникюра и педикюра», затем «Карина: 10:00, 11:30»); если столбца
    «Должность» нет или он пуст — сразу строки мастеров («Карина: 10:00»).
    Интервалы, длительности и конец рабочего дня не выводятся никогда. Без имён
    (``SLOTS_POST_SHOW_MASTERS=false``) — общий список времён с префиксом
    «Свободные окна: ».
    """
    sections = slots_sections(slots, tomorrow_slots=tomorrow_slots, today=today)
    if not sections:
        return ""
    if any(group.has_title for section in sections for group in section.groups) or (
        display.has_master_names(sections)
    ):
        return display.format_sections(sections)
    # Общий список времён без имён: лимит группы не применяется (иначе часть
    # времён теряется), но список ограничен MAX_START_TIMES.
    untitled = slots_sections(
        slots,
        tomorrow_slots=tomorrow_slots,
        today=today,
        limit_windows=MAX_START_TIMES,
        limit_total=MAX_START_TIMES,
    )
    lines: list[str] = []
    for section in untitled:
        lines.append(section.header())
        lines.append(
            START_TIMES_PREFIX
            + ", ".join(display.clock_text(value) for value in section.starts)
        )
    return "\n".join(lines)


def start_times_answer(
    day: date,
    location_title: str,
    masters: Sequence[schedule.MasterWindows],
) -> list[str]:
    """Справочный ответ бота временами начала, с должностями и мастерами.

    Используется, когда локация названа прямо в вопросе: интервалы не
    выводятся, показываются только времена начала и имена мастеров.
    """
    visible = tuple(item for item in masters if item.windows)
    if not visible:
        return [schedule.SCHEDULE_NO_WINDOWS_TEXT]
    rows = [
        (
            _group_title(item),
            _master_name(item),
            [
                (window.start_minute, window.end_minute)
                for window in sorted(item.windows, key=lambda value: value.start_minute)
            ],
        )
        for item in visible
    ]
    section = display.build_section(display.SECTION_TODAY, day, rows)
    if not section.has_windows:
        return [schedule.SCHEDULE_NO_WINDOWS_TEXT]
    lines = [f"{SLOTS_POST_TITLE} на {day:%d.%m} ({location_title}):"]
    for group in section.groups:
        lines.extend(group.lines())
    return ["\n".join(lines)]


def has_display_windows(
    slots: ScheduleSlots | None,
    *,
    tomorrow_slots: ScheduleSlots | None = None,
    today: date | None = None,
) -> bool:
    """True, если в публикации есть что показать (сегодня или завтра утром)."""
    if slots is None:
        return False
    return bool(
        windows_block(slots, tomorrow_slots=tomorrow_slots, today=today)
    )


def moscow_clock(moment: datetime | None) -> str:
    """«ЧЧ:ММ» по Москве из момента времени проекта (пусто — время неизвестно).

    Единая точка времени: этим же значением пользуется строка «По данным на
    ЧЧ:ММ» в тексте поста и строка «Свободные окна сформированы на ЧЧ:ММ МСК»
    на карточке окошек (запуск 14), поэтому время на картинке и в тексте не
    может разойтись.
    """
    if moment is None:
        return ""
    value = moment
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(ZoneInfo(PROJECT_TIMEZONE)).strftime("%H:%M")


def _data_note(slots: ScheduleSlots) -> str:
    """«По данным на ЧЧ:ММ» — время получения расписания (Europe/Moscow)."""
    clock = moscow_clock(slots.fetched_at)
    if not clock:
        return ""
    return DATA_NOTE_TEMPLATE.format(time=clock)


def cta_for(facts: Facts | None) -> str:
    """Стандартный CTA локации; без фактов — безопасная формулировка."""
    if facts is not None:
        cta = " ".join(str(getattr(facts, "neutral_cta", "") or "").split())
        if cta:
            return cta if cta.endswith((".", "!", "?")) else f"{cta}."
    return f"{FREE_SLOTS_SAFE_PHRASE}."


def _profile_lines(facts: Facts | None) -> list[str]:
    """Адрес и способы записи из профиля (общий код в ``content.contacts``)."""
    return profile_lines(facts)


def _hours_line(facts: Facts | None) -> str:
    """«Часы работы: 10:00–22:00.» — подтверждённый факт профиля (не слоты)."""
    if facts is None:
        return ""
    hours = " ".join(
        str(getattr(facts, "profile", {}).get("hours", "") or "").split()
    )
    return f"{HOUSE_HOURS_PREFIX}{hours}." if hours else ""


def build_schedule_slots_text(
    slots: ScheduleSlots,
    *,
    location_id: str = LOCATION_TK_BB,
    facts: Facts | None = None,
    min_chars: int = MIN_TEXT_CHARS,
    tomorrow_slots: ScheduleSlots | None = None,
    today: date | None = None,
) -> str:
    """Текст публикации из окон расписания: без гарантий и служебных данных."""
    header = f"{SLOTS_POST_TITLE} на {slots.day:%d.%m}"
    blocks = [f"{header}."]
    block = windows_block(slots, tomorrow_slots=tomorrow_slots, today=today)
    if block:
        blocks.append(block)
    tail = [
        *_profile_lines(facts),
        _hours_line(facts),
        _data_note(slots),
        cta_for(facts),
    ]
    blocks.append("\n".join(part for part in tail if part))
    text = "\n\n".join(blocks)
    for sentence in PADDING_SENTENCES:
        if len(text) >= min_chars:
            break
        text = f"{text}\n{sentence}"
    sanitized = sanitize_text(text, location_id=location_id)
    text = sanitized.text
    text, _place_fixes = canonicalize_place_names(text, location_id)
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


def build_schedule_slots_draft(
    location_id: str,
    *,
    today: date,
    slots: ScheduleSlots,
    facts: Facts | None = None,
    platform: str = "Telegram",
    min_chars: int = MIN_TEXT_CHARS,
    tomorrow_slots: ScheduleSlots | None = None,
) -> PostDraft:
    """Черновик «Свободные окошки» из окон расписания.

    ``tomorrow_slots`` передаётся только для поста на сегодняшнюю дату: тогда в
    публикацию попадает и завтрашнее утро до 12:00.
    """
    if location_id not in FREE_SLOTS_LOCATIONS:
        raise ValueError(
            "Свободные окошки формируются только для локаций «Точка Красоты»."
        )
    text = build_schedule_slots_text(
        slots,
        location_id=location_id,
        facts=facts,
        min_chars=min_chars,
        tomorrow_slots=tomorrow_slots,
        today=today,
    )
    return PostDraft(
        plan_id="",
        date=today.isoformat(),
        location_id=location_id,
        platform=platform,
        format=FREE_SLOTS_FORMAT,
        topic=FREE_SLOTS_TOPIC,
        title=SLOTS_POST_TITLE,
        text=text,
        hashtags=_hashtags_for(facts, location_id),
        cta=cta_for(facts),
        visual_description=SLOTS_POST_VISUAL,
        notes=SLOTS_POST_NOTES,
        source_mode=POST_SOURCE_MODE_PLAN,
    )


def build_schedule_slots_plan_row(
    location_id: str,
    *,
    today: date,
    slots: ScheduleSlots,
    tomorrow_slots: ScheduleSlots | None = None,
    source_label: str = "",
) -> dict:
    """Строка-основание для CQG: окна из таблицы расписания.

    ``source_label`` — источник слотов («YClients» или «файл расписания»).
    Если не задан, берётся из ``slots.source``: CQG подтверждает времена из
    YClients так же, как из файла, и видит, откуда они взяты.
    """
    source_key = str(getattr(slots, "source", "") or "").strip()
    label = source_label or SOURCE_TITLES.get(source_key, "")
    return build_free_slots_row(
        location_id,
        date_value=today,
        free_slots_text=windows_block(
            slots, tomorrow_slots=tomorrow_slots, today=today
        ),
        source_label=label,
        source_key=source_key if source_key in SOURCE_TITLES else "",
    )


def build_schedule_slots_story(
    slots: ScheduleSlots,
    *,
    today: date | None = None,
    caption: str = "",
    contacts: Contacts | None = None,
) -> StoryText:
    """Поля сторис из окон: заголовок, оффер с ближайшими окнами и CTA.

    Лимиты берутся из ``story.STORY_LIMITS`` (40/60/34), текст сокращается
    общим ``shorten_to_limit`` — отдельной логики лимитов нет. Контакты
    добавляются в подпись (на картинку они не попадают).
    """
    starts = _unique_starts(slots)[:3]
    day_prefix = ""
    if today is not None:
        delta = (slots.day - today).days
        if delta == 0:
            day_prefix = "Сегодня"
        elif delta == 1:
            day_prefix = "Завтра"
    if starts:
        offer_text = (
            f"{day_prefix}: ближайшие окна — {', '.join(starts)}"
            if day_prefix
            else f"Ближайшие окна — {', '.join(starts)}"
        )
    else:
        offer_text = (
            f"{day_prefix}: ближайшие окна" if day_prefix else "Ближайшие окна"
        )
    caption_value = caption or f"{SLOTS_POST_TITLE} на {slots.day:%d.%m}"
    story = StoryText(
        title=shorten_to_limit(SLOTS_POST_TITLE, STORY_TITLE_LIMIT),
        offer=shorten_to_limit(offer_text, STORY_OFFER_LIMIT),
        cta=shorten_to_limit(SLOTS_STORY_CTA, STORY_CTA_LIMIT),
        caption=shorten_to_limit(caption_value, STORY_CAPTION_LIMIT),
    )
    return attach_story_contacts(story, contacts, context=caption_value)


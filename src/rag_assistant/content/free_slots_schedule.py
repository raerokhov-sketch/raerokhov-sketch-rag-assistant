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
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from .. import schedule
from ..config import PROJECT_TIMEZONE, SLOTS_POST_SHOW_MASTERS
from ..knowledge.locations import (
    FREE_SLOTS_LOCATIONS,
    LOCATION_TK_BB,
    hashtag_allowed_for,
)
from .drafts import POST_SOURCE_MODE_PLAN, PostDraft
from .facts import Facts
from .free_slots import PADDING_SENTENCES
from .place_names import canonicalize_place_names
from .post_source import FREE_SLOTS_TOPIC, build_free_slots_row
from .safety import FREE_SLOTS_FORMAT, FREE_SLOTS_SAFE_PHRASE, sanitize_text
from .story import (
    STORY_CAPTION_LIMIT,
    STORY_CTA_LIMIT,
    STORY_OFFER_LIMIT,
    STORY_TITLE_LIMIT,
    StoryText,
    shorten_to_limit,
)

MIN_TEXT_CHARS = 200
MAX_HASHTAGS = 4
MAX_WINDOWS_PER_MASTER = 5
MAX_START_TIMES = 10
MORE_WINDOWS_LABEL = "и другие"
SLOTS_POST_TITLE = "Свободные окошки"
SLOTS_STORY_CTA = "Запись у администратора"
DATA_NOTE_TEMPLATE = "По данным на {time}."
START_TIMES_PREFIX = "Свободные окна: "
SLOTS_POST_VISUAL = (
    "Карточка со свободными окнами на выбранную дату: крупный заголовок и "
    "список времени, без фото клиентов и мастеров, без «до/после»."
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
    нет филиала (``branch_for_location``): тогда бот использует прежний отчёт
    ``data/free_slots/schedule.json``. Ошибки получения расписания не
    скрываются: обработчик показывает их как ответ о расписании.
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


def _window_labels(
    windows: tuple[schedule.FreeWindow, ...],
) -> tuple[list[str], bool]:
    """Метки окон мастера (не больше 5) и флаг «остальные: и другие»."""
    ordered = sorted(windows, key=lambda item: (item.start_minute, item.end_minute))
    labels = [window.label() for window in ordered[:MAX_WINDOWS_PER_MASTER]]
    return labels, len(ordered) > MAX_WINDOWS_PER_MASTER


def _unique_starts(slots: ScheduleSlots) -> list[str]:
    """Времена начала окон без имён мастеров (по возрастанию, без повторов)."""
    starts: list[str] = []
    for item in _ordered_visible(slots):
        for window in sorted(item.windows, key=lambda value: value.start_minute):
            if window.start not in starts:
                starts.append(window.start)
    return starts


def windows_block(slots: ScheduleSlots) -> str:
    """Блок окон: «Карина: 10:00–11:00, 12:00–22:00» или общий список времён."""
    visible = _ordered_visible(slots)
    if not visible:
        return ""
    if not SLOTS_POST_SHOW_MASTERS:
        starts = _unique_starts(slots)
        if not starts:
            return ""
        line = START_TIMES_PREFIX + ", ".join(starts[:MAX_START_TIMES])
        if len(starts) > MAX_START_TIMES:
            line += f", {MORE_WINDOWS_LABEL}"
        return line
    lines: list[str] = []
    for item in visible:
        labels, more = _window_labels(item.windows)
        if not labels:
            continue
        line = f"{_first_name(item.master)}: " + ", ".join(labels)
        if more:
            line += f", {MORE_WINDOWS_LABEL}"
        lines.append(line)
    return "\n".join(lines)


def _data_note(slots: ScheduleSlots) -> str:
    """«По данным на ЧЧ:ММ» — время получения расписания (Europe/Moscow)."""
    if slots.fetched_at is None:
        return ""
    moment = slots.fetched_at
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(ZoneInfo(PROJECT_TIMEZONE))
    return DATA_NOTE_TEMPLATE.format(time=local.strftime("%H:%M"))


def cta_for(facts: Facts | None) -> str:
    """Стандартный CTA локации; без фактов — безопасная формулировка."""
    if facts is not None:
        cta = " ".join(str(getattr(facts, "neutral_cta", "") or "").split())
        if cta:
            return cta if cta.endswith((".", "!", "?")) else f"{cta}."
    return f"{FREE_SLOTS_SAFE_PHRASE}."


def _profile_lines(facts: Facts | None) -> list[str]:
    """Адрес и способы записи из подтверждённого профиля локации."""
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


def build_schedule_slots_text(
    slots: ScheduleSlots,
    *,
    location_id: str = LOCATION_TK_BB,
    facts: Facts | None = None,
    min_chars: int = MIN_TEXT_CHARS,
) -> str:
    """Текст публикации из окон расписания: без гарантий и служебных данных."""
    header = f"{SLOTS_POST_TITLE} на {slots.day:%d.%m}"
    blocks = [f"{header}."]
    block = windows_block(slots)
    if block:
        blocks.append(block)
    tail = [*_profile_lines(facts), _data_note(slots), cta_for(facts)]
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
) -> PostDraft:
    """Черновик «Свободные окошки» из окон расписания."""
    if location_id not in FREE_SLOTS_LOCATIONS:
        raise ValueError(
            "Свободные окошки формируются только для локации Бабушкинской."
        )
    text = build_schedule_slots_text(
        slots,
        location_id=location_id,
        facts=facts,
        min_chars=min_chars,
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
) -> dict:
    """Строка-основание для CQG: окна из таблицы расписания."""
    return build_free_slots_row(
        location_id,
        date_value=today,
        free_slots_text=windows_block(slots),
    )


def build_schedule_slots_story(
    slots: ScheduleSlots,
    *,
    today: date | None = None,
    caption: str = "",
) -> StoryText:
    """Поля сторис из окон: заголовок, оффер с ближайшими окнами и CTA.

    Лимиты берутся из ``story.STORY_LIMITS`` (40/60/25), текст сокращается
    общим ``shorten_to_limit`` — отдельной логики лимитов нет.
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
    return StoryText(
        title=shorten_to_limit(SLOTS_POST_TITLE, STORY_TITLE_LIMIT),
        offer=shorten_to_limit(offer_text, STORY_OFFER_LIMIT),
        cta=shorten_to_limit(SLOTS_STORY_CTA, STORY_CTA_LIMIT),
        caption=shorten_to_limit(caption_value, STORY_CAPTION_LIMIT),
    )


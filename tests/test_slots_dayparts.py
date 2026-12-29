"""Выбор времён по частям дня и лимиты текста/карточки (запуск 12Б-5).

Проверяется, что при сокращении времён мастера показываются времена из разных
частей дня (утро / день / вечер), а не только первое и последнее; что шаг между
показанными временами — не меньше 90 минут и смягчается до 60, когда иначе
лимит не набрать; что правило закрытия и прошедшее время применяются до выбора;
что текст поста (лимит 16 на секцию) и карточка (лимит 8) согласованы —
карточка показывает подмножество времён текста, проверка цифр CQG и проверка
AI-карточки проходят; что общий лимит текста сокращает времена у мастеров
(4 → 3 → 2) и только потом убирает мастеров, а дни не пропадают. HTTP и время
подменены: реальных запросов и обращений к модели нет.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from quality_fixtures import facts_tk

from rag_assistant import config
from rag_assistant import schedule as schedule_module
from rag_assistant.bot import handlers as handlers_module
from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content import free_slots_display as display
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content import slots_card, visual_text_check, yclients_slots
from rag_assistant.content.facts import Facts
from rag_assistant.content.quality_gate import validate_post_draft
from rag_assistant.content.story import STORY_OFFER_LIMIT, STORY_TITLE_LIMIT
from rag_assistant.knowledge.locations import LOCATION_TK_BB

ENV_EXAMPLE = Path(__file__).resolve().parents[1] / ".env.example"
# 28.12.2026, 09:00 МСК — «сегодня» бота и время получения данных.
TODAY = date(2026, 12, 28)
TOMORROW = date(2026, 12, 29)
DAY_AFTER = date(2026, 12, 30)
NOW = datetime(2026, 12, 28, 9, 0, tzinfo=timezone(timedelta(hours=3)))
CHAT_ID = 911
USER_ID = 912
# Рабочий день 10:00–22:00: последнее допустимое начало — 21:00.
CLOSE_MINUTES = 22 * 60
POSITION = "Мастер маникюра"


@pytest.fixture(autouse=True)
def dayparts_limits(monkeypatch):
    """Явные значения лимитов: тест не зависит от локального .env."""
    monkeypatch.setattr(display, "MAX_WINDOWS", 4)
    monkeypatch.setattr(display, "MAX_WINDOWS_TOTAL", 8)
    monkeypatch.setattr(display, "MAX_TEXT_WINDOWS_TOTAL", 16)
    monkeypatch.setattr(display, "MIN_SERVICE_MINUTES", 60)
    monkeypatch.setattr(display, "STEP_MINUTES", 180)
    monkeypatch.setattr(slots_post, "SLOTS_POST_SHOW_MASTERS", True)


def _clock(value: int) -> str:
    return f"{value // 60:02d}:{value % 60:02d}"


def _times(*clocks: str) -> tuple[int, ...]:
    """«10:00», «13:30» → минуты от начала суток."""
    result: list[int] = []
    for item in clocks:
        hour, minute = item.split(":")
        result.append(int(hour) * 60 + int(minute))
    return tuple(result)


def _spread(*clocks: str, limit: int = 4) -> tuple[int, ...]:
    """Выбор времён мастера тем же путём, что и в посте (build_section)."""
    starts = _times(*clocks)
    section = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        [(POSITION, "Карина", [(value, value + 60) for value in starts])],
        limit_windows=limit,
        limit_total=100,
        exact_starts=True,
        close_minutes=CLOSE_MINUTES,
    )
    return section.groups[0].masters[0].starts


def _slots(day: date, masters=(), *, source: str = "yclients", fetched_at=NOW):
    """Окна на дату: ``(имя, должность, [начало, ...])`` (окно — 60 минут)."""
    return slots_post.ScheduleSlots(
        day=day,
        masters=tuple(
            schedule_module.MasterWindows(
                master=name,
                position=position,
                windows=tuple(
                    schedule_module.FreeWindow(value, value + 60) for value in starts
                ),
            )
            for name, position, starts in masters
        ),
        fetched_at=fetched_at,
        source=source,
    )


class _Writer:
    client = None

    def read_plans(self):
        return []

    def read_publications(self):
        return []

    def find_plan_row(self, *args, **kwargs):
        return None

    def update_plan_link(self, *args, **kwargs):
        return True


def _bot(monkeypatch, *, days_slots, facts=None) -> TelegramBot:
    """Бот с подменёнными расписанием/часами/CQG: без сети и записи."""
    monkeypatch.setattr(handlers_module, "project_today", lambda now=None: TODAY)
    monkeypatch.setattr(handlers_module.TelegramBot, "_slots_now", lambda self: NOW)
    monkeypatch.setattr(
        handlers_module,
        "collect_schedule_slots",
        lambda location_id, day: days_slots.get(day),
    )
    monkeypatch.setattr(
        handlers_module,
        "validate_post_draft",
        lambda *args, **kwargs: SimpleNamespace(
            decision="approve", score=95.0, issues=[]
        ),
    )
    monkeypatch.setattr(
        handlers_module, "save_validation_report", lambda *args, **kwargs: "report.json"
    )
    monkeypatch.setattr(
        handlers_module, "save_post_draft", lambda *args, **kwargs: None
    )
    return TelegramBot(
        writer_factory=lambda: _Writer(),
        facts_factory=lambda location_id, platform="Telegram": facts or _facts(),
        visual_gate=False,
        allowed_user_ids=(USER_ID,),
    )


def _msg(text: str) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "text": text,
        }
    }


def _cb(data: str) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _enter(bot: TelegramBot, location_id: str = LOCATION_TK_BB) -> None:
    bot.handle(_cb("mode:post"))
    bot.handle(_cb(f"loc:{location_id}"))



def _session(bot: TelegramBot):
    return bot._sessions.get(CHAT_ID)


def _clocks(values) -> list[str]:
    return [_clock(value) for value in values]


def _text_times(block: str) -> set[str]:
    """Все времена «ЧЧ:ММ» из текста поста."""
    return set(re.findall(r"\b\d{2}:\d{2}\b", block))


def _facts(hours="10:00–22:00") -> Facts:
    profile = {
        "address": "Москва, ул. Менжинского, 27",
        "phone": "+7 (985) 333-08-69",
        "telegram": "@tochkamenzhinskogo",
        "booking_url": "https://n1411846.yclients.ru",
    }
    if hours is not None:
        profile["hours"] = hours
    return Facts(
        location_id=LOCATION_TK_BB,
        profile=profile,
        cta=("Запишитесь в Telegram",),
        hashtags=(("#Москва", "TK_SHARED"),),
        season_note="Дата: 28.12.2026, сезон: зима.",
    )


def _clocks_of(values) -> list[str]:
    return [_clock(value) for value in values]


def test_master_with_long_day_gets_times_from_all_dayparts():
    """10:00…21:00 шагом 30 минут → 4 времени из утра, дня и вечера.

    Запуск 12Б-6: самое раннее время больше не сохраняется автоматически —
    утреннее время ближайшее к 11:00, дневное к 14:30, вечернее к 18:30.
    """
    day = _clocks_of(range(10 * 60, 21 * 60 + 1, 30))

    picked = _spread(*day)

    assert _clocks(picked) == ["11:00", "14:30", "18:30", "21:00"]
    assert len(picked) == 4
    assert list(picked) == sorted(picked)
    assert any(value < 12 * 60 for value in picked), "утро"
    assert any(12 * 60 <= value < 17 * 60 for value in picked), "день"
    assert any(value >= 17 * 60 for value in picked), "вечер"
    assert max(picked) <= CLOSE_MINUTES - display.MIN_SERVICE_MINUTES


def test_master_with_few_times_shows_all():
    """Три времени и меньше показываются как есть."""
    assert _clocks(_spread("10:00", "14:00", "19:00")) == ["10:00", "14:00", "19:00"]
    assert _clocks(_spread("10:00", "19:00")) == ["10:00", "19:00"]
    assert _clocks(_spread("17:30")) == ["17:30"]


def test_dense_morning_master_keeps_three_times():
    """Плотное утро 10:00–12:00 шагом 30 минут → 3 времени с шагом 60 минут."""
    morning = _clocks_of(range(10 * 60, 12 * 60 + 1, 30))

    picked = _spread(*morning)

    assert _clocks(picked) == ["10:00", "11:00", "12:00"]
    assert min(right - left for left, right in zip(picked, picked[1:])) == 60


def test_evening_only_master_has_no_close_duplicates():
    """Только вечер: якорь вечера 18:30, затем 20:00 — без времён ближе 60 минут.

    Запуск 12Б-6: раньше показывались 18:00, 19:00, 20:00; теперь вечернее
    время выбирается ближайшим к 18:30, а остальные — с шагом не меньше 60.
    """
    evening = _clocks_of(range(18 * 60, 20 * 60 + 1, 30))

    picked = _spread(*evening)

    assert _clocks(picked) == ["18:30", "20:00"]
    gaps = [right - left for left, right in zip(picked, picked[1:])]
    assert min(gaps) >= display.PICK_GAP_RELAXED_MINUTES
    assert all(value >= display.DAY_END_MINUTES for value in picked)


def test_gap_ninety_minutes_then_relaxed_to_sixty():
    """Соседние времена — не меньше 90 минут; иначе шаг смягчается до 60."""
    wide = _clocks_of(range(10 * 60, 16 * 60 + 1, 30))

    spread = _spread(*wide)

    gaps = [right - left for left, right in zip(spread, spread[1:])]
    # Запуск 12Б-6: якоря 11:00 и 14:30 дают пару с шагом 60 минут — до 90
    # минут не хватает, поэтому шаг смягчён до PICK_GAP_RELAXED_MINUTES.
    assert _clocks(spread) == ["10:00", "11:00", "14:30", "16:00"]
    assert min(gaps) == display.PICK_GAP_RELAXED_MINUTES

    # Короткий день: 4 времени с шагом 90 минут не набрать — смягчение до 60.
    narrow = _clocks_of(range(10 * 60, 13 * 60 + 1, 30))

    dense = _spread(*narrow)

    assert len(dense) == 4
    assert min(right - left for left, right in zip(dense, dense[1:])) == 60


def test_close_and_past_are_applied_before_pick():
    """Правило закрытия и прошедшее время отсекаются до выбора времён."""
    day = _clocks_of(range(10 * 60, 22 * 60 + 1, 30))

    picked = _spread(*day)

    assert max(picked) <= CLOSE_MINUTES - display.MIN_SERVICE_MINUTES
    assert _clocks(picked) == ["11:00", "14:30", "18:30", "21:00"]
    assert "21:30" not in _clocks(picked) and "22:00" not in _clocks(picked)

    # Прошедшее: в 13:10 доступно только время с 13:30.
    now = datetime(2026, 12, 29, 13, 10, tzinfo=timezone(timedelta(hours=3)))
    windows = yclients_slots._windows_from_times(
        _times(*day), day=TOMORROW, now=now
    )
    section = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        [
            (
                POSITION,
                "Карина",
                [(window.start_minute, window.end_minute) for window in windows],
            )
        ],
        limit_windows=4,
        limit_total=100,
        exact_starts=True,
        close_minutes=CLOSE_MINUTES,
    )

    starts = section.groups[0].masters[0].starts
    assert _clocks(starts) == ["14:30", "16:00", "18:30", "21:00"]
    assert starts[0] > now.hour * 60 + now.minute


FOUR_TIMES = ("10:00", "13:00", "19:00", "21:00")
NAMES = (
    "Карина",
    "Людмила",
    "Марина",
    "Ольга",
    "Вера",
    "Светлана",
    "Ирина",
    "Наталья",
    "Анна",
    "Елена",
)
EIGHT_TIMES = (
    "10:00",
    "11:00",
    "12:00",
    "13:00",
    "15:00",
    "17:00",
    "19:00",
    "21:00",
)


def test_text_and_card_are_consistent_card_is_subset_of_text():
    """Текст поста (лимит 16) и карточка (лимит 8) согласованы: карточка ⊆ текст."""
    starts = _times(*EIGHT_TIMES)
    masters = [(name, POSITION, starts) for name in ("Карина", "Людмила", "Марина")]
    days = [_slots(TOMORROW, masters), _slots(DAY_AFTER, masters)]

    text_sections = slots_post.date_sections(
        days,
        today=TODAY,
        limit_total=display.MAX_TEXT_WINDOWS_TOTAL,
        close_minutes=CLOSE_MINUTES,
    )
    card_sections = slots_post.date_sections(
        days, today=TODAY, close_minutes=CLOSE_MINUTES
    )

    assert [_total(section) for section in text_sections] == [12, 12]
    assert [_total(section) for section in card_sections] == [8, 8]

    for text_section, card_section in zip(text_sections, card_sections):
        text_by_master = {
            master.name: master.starts
            for group in text_section.groups
            for master in group.masters
        }
        for group in card_section.groups:
            for master in group.masters:
                assert set(master.starts) <= set(text_by_master[master.name])
        assert _total(card_section) <= _total(text_section)

    block = slots_post.windows_block(
        days_slots=days,
        today=TODAY,
        close_minutes=CLOSE_MINUTES,
        limit_total=display.MAX_TEXT_WINDOWS_TOTAL,
    )
    lines = slots_card.card_lines(card_sections)
    card_block = "\n".join(lines)
    assert _text_times(card_block) <= _text_times(block), (
        "на карточке нет цифр, которых нет в тексте поста"
    )
    assert len(_text_times(block)) > len(_text_times(card_block))
    assert "Завтра, 29 декабря:" in block and "Послезавтра, 30 декабря:" in block
    assert "Завтра, 29 декабря" in lines and "Послезавтра, 30 декабря" in lines

    # Проверка цифр AI-карточки: прочитанное с картинки совпадает с ожидаемым
    # (ожидание строится по секциям карточки, а не по более широкому тексту).
    expectation = slots_card.slots_expectation(card_sections)
    read = {
        "names": list(expectation.names),
        "times": list(expectation.times),
        "positions": [],
    }
    assert visual_text_check.verify_slots_read(read, expectation) is True

    # CQG: текст поста и основание строятся с одним лимитом — цифры подтверждены.
    facts = facts_tk()
    draft = slots_post.build_schedule_slots_draft(
        "TK",
        today=TOMORROW,
        facts=facts,
        days_slots=days,
        reference_today=TODAY,
    )
    row = slots_post.build_schedule_slots_plan_row(
        "TK",
        today=TOMORROW,
        facts=facts,
        days_slots=days,
        reference_today=TODAY,
    )
    report = validate_post_draft(
        draft, plan_row=row, facts=facts, today=TOMORROW, with_judge=False
    )
    assert report.decision == "approve", [
        f"{issue.code}: {issue.message}" for issue in report.issues
    ]
    assert "Свободные окошки на 29–30.12." in draft.text


def test_text_limit_defaults_are_documented():
    """Умолчания: 4 на мастера, 8 на карточку, 16 на секцию текста."""
    example = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "SLOTS_TEXT_MAX_WINDOWS_TOTAL=16" in example
    assert "SLOTS_MAX_WINDOWS=4" in example
    assert "SLOTS_MAX_WINDOWS_TOTAL=8" in example
    assert display.MAX_TEXT_WINDOWS_TOTAL == config.SLOTS_TEXT_MAX_WINDOWS_TOTAL
    if not os.getenv("SLOTS_TEXT_MAX_WINDOWS_TOTAL"):
        assert display.MAX_TEXT_WINDOWS_TOTAL == 16
    if not os.getenv("SLOTS_MAX_WINDOWS_TOTAL"):
        assert display.MAX_WINDOWS_TOTAL == 8
    if not os.getenv("SLOTS_MAX_WINDOWS"):
        assert display.MAX_WINDOWS == 4


def _counts(section) -> dict[str, int]:
    """Сколько времён показано у каждого мастера секции."""
    return {
        master.name: len(master.starts)
        for group in section.groups
        for master in group.masters
    }


def _total(section) -> int:
    return sum(
        len(master.starts) for group in section.groups for master in group.masters
    )


def test_text_limit_sixteen_reduces_times_three_then_two_and_keeps_days():
    """Общий лимит текста 16: сначала 4 → 3, затем 3 → 2, потом мастера; дни целы."""
    starts = _times(*FOUR_TIMES)

    five = list(NAMES[:5])
    days = [
        _slots(day, [(name, POSITION, starts) for name in five])
        for day in (TOMORROW, DAY_AFTER)
    ]
    sections = slots_post.date_sections(
        days,
        today=TODAY,
        limit_total=display.MAX_TEXT_WINDOWS_TOTAL,
        close_minutes=CLOSE_MINUTES,
    )

    assert len(sections) == 2, "два дня остаются секциями"
    for section in sections:
        counts = _counts(section)
        assert len(counts) == 5, "мастера не убираются, пока можно сократить времена"
        assert sorted(counts.values()) == [3, 3, 3, 3, 4], counts
        assert _total(section) == 16

    six = list(NAMES[:6])
    crowded = _slots(TOMORROW, [(name, POSITION, starts) for name in six])
    dense = slots_post.date_sections(
        [crowded],
        today=TODAY,
        limit_total=display.MAX_TEXT_WINDOWS_TOTAL,
        close_minutes=CLOSE_MINUTES,
    )[0]

    counts = _counts(dense)
    assert _total(dense) == 16
    assert sorted(counts.values()) == [2, 2, 3, 3, 3, 3]
    assert sorted(counts.values(), reverse=True)[0] == 3, "сначала до 3, затем до 2"

    # Времён уже по два: только теперь убираются мастера, день остаётся.
    many = _slots(
        TOMORROW,
        [(name, POSITION, _times("10:00", "19:00")) for name in NAMES],
    )
    trimmed = slots_post.date_sections(
        [many],
        today=TODAY,
        limit_total=display.MAX_TEXT_WINDOWS_TOTAL,
        close_minutes=CLOSE_MINUTES,
    )[0]

    assert _total(trimmed) == 16
    assert len(_counts(trimmed)) == 8, "убраны мастера, а не времена ниже двух"
    assert min(_counts(trimmed).values()) == 2
    assert trimmed.has_windows, "день не пропадает"


def test_bot_text_is_wider_than_card_and_both_days_stay(monkeypatch):
    """Путь бота: текст (16 на секцию) шире карточки (8), карточка ⊆ текст."""
    starts = tuple(range(10 * 60, 21 * 60 + 1, 30))
    masters = [(name, POSITION, starts) for name in NAMES[:5]]
    days = {
        TOMORROW: _slots(TOMORROW, masters, source=slots_post.SOURCE_FILE),
        DAY_AFTER: _slots(DAY_AFTER, masters, source=slots_post.SOURCE_FILE),
    }
    bot = _bot(monkeypatch, days_slots=days)
    _enter(bot)

    bot.handle(_msg("Сделай свободные окошки на завтра-послезавтра"))

    session = _session(bot)
    text = session.pending_post.text
    assert "Свободные окошки на 29–30.12." in text
    for header in ("Завтра, 29 декабря:", "Послезавтра, 30 декабря:"):
        assert header in text

    card_sections = bot._slots_sections(session)
    assert [_total(section) for section in card_sections] == [8, 8]

    card_block = "\n".join(slots_card.card_lines(card_sections))
    card_times = _text_times(card_block)
    assert card_times <= _text_times(text), "карточка показывает подмножество текста"
    assert len(_text_times(text)) > len(card_times)
    assert "Завтра, 29 декабря" in card_block
    assert "Послезавтра, 30 декабря" in card_block

    # В тексте у мастеров по 3–4 времени, а не только «первое и последнее».
    for master in ("Карина", "Людмила", "Марина", "Ольга", "Вера"):
        line = next(
            (row for row in text.splitlines() if row.startswith(f"{master}: ")), ""
        )
        times = re.findall(r"\d{2}:\d{2}", line)
        assert 3 <= len(times) <= 4, (master, line)


def test_story_and_card_expectation_survive_dayparts():
    """Сторис и ожидание карточки не ломаются: ближайший день, те же времена."""
    starts = _times(*EIGHT_TIMES)
    masters = [(name, POSITION, starts) for name in ("Карина", "Людмила", "Марина")]
    days = [_slots(TOMORROW, masters), _slots(DAY_AFTER, masters)]

    story = slots_post.build_schedule_slots_story(
        days[0], today=TODAY, caption="Текст", close_minutes=CLOSE_MINUTES
    )

    assert story.title == "Свободные окошки"
    assert story.offer.startswith("Завтра: ближайшие окна")
    assert len(story.title) <= STORY_TITLE_LIMIT
    assert len(story.offer) <= STORY_OFFER_LIMIT

    card_sections = slots_post.date_sections(
        days, today=TODAY, close_minutes=CLOSE_MINUTES
    )
    expectation = slots_card.slots_expectation(card_sections)
    assert expectation.names == ("Карина", "Людмила", "Марина")
    # Запуск 12Б-6: якоря 11:00 / 14:30 / 18:30 и разведение мастеров одной
    # должности дают в карточке времена 10:00, 11:00, 13:00, 15:00, 17:00, 19:00.
    assert set(expectation.times) == {
        "10:00",
        "11:00",
        "13:00",
        "15:00",
        "17:00",
        "19:00",
    }
    assert "10:00" in expectation.times and "19:00" in expectation.times
    assert all(line for line in expectation.lines)


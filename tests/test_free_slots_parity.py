"""Паритет «Свободных окошек»: Беляево и Бабушкинская (запуск 11).

Одинаковые входные данные (расписание через monkeypatch, одинаковые настройки)
дают одинаковую структуру поста и плана; различаются только данные филиала,
название, адрес, контакты и хештеги. «Жидкий хлеб» и другие локации формат
по-прежнему не получают.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from rag_assistant import schedule as schedule_module
from rag_assistant.bot import handlers as handlers_module
from rag_assistant.bot.handlers import FREE_SLOTS_TK_ONLY_TEXT, TelegramBot
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content.contacts import contacts_from_profile
from rag_assistant.content.facts import Facts
from rag_assistant.content.free_slots import build_free_slots_draft
from rag_assistant.content.quality_gate import validate_post_draft
from rag_assistant.content.validators import (
    build_free_slots,
    build_schedule,
    validate_free_slots_plan,
)
from rag_assistant.knowledge.locations import (
    FREE_SLOTS_LOCATIONS,
    LOCATION_TK,
    LOCATION_TK_BB,
    LOCATION_TK_BL,
    LOCATION_TK_SHARED,
    LOCATION_ZH_L,
    LOCATION_ZH_S,
)

DAY = date(2030, 1, 15)
START = date(2030, 1, 14)
NOW = datetime(2030, 1, 10, 9, 0, tzinfo=timezone.utc)
CHAT_ID = 701
USER_ID = 702
BRANCHES = {
    LOCATION_TK: "183947",
    LOCATION_TK_BB: "183947",
    LOCATION_TK_BL: "99817",
}
BB_PROFILE = {
    "location_id": "TK_BB",
    "entity_name": "Точка Красоты Бабушкинская",
    "address": "Москва, ул. Менжинского, д.27",
    "hours": "10:00–22:00",
    "phone": 9853330869.0,
    "telegram": "@Tochka_babushkinskaya",
    "booking_url": "https://n111111.yclients.ru",
}
BL_PROFILE = {
    "location_id": "TK_BL",
    "entity_name": "Точка Красоты Беляево",
    "address": "Москва, ул. Миклухо-Маклая, д.18 к.3",
    "hours": "10:00–22:00",
    "phone": 9167912509.0,
    "telegram": "@Tochka_belyevo",
    "booking_url": "https://n121174.yclients.ru",
}


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Изоляция от .env: настройки задаём только через monkeypatch."""
    monkeypatch.setenv("ALCOHOL_POLICY", "")
    monkeypatch.delenv("VALIDATION_REPORTS_DIR", raising=False)
    monkeypatch.delenv("JUDGE_MODEL", raising=False)


def facts_for(location_id: str) -> Facts:
    if location_id == LOCATION_TK_BL:
        profile = dict(BL_PROFILE)
        own = LOCATION_TK_BL
    else:
        profile = dict(BB_PROFILE)
        own = LOCATION_TK_BB
    return Facts(
        location_id=own,
        profile=profile,
        cta=("Запишитесь в Telegram",),
        hashtags=(
            ("#БьютиМенжинского", LOCATION_TK_BB),
            ("#БьютиБеляево", LOCATION_TK_BL),
            ("#Москва", LOCATION_TK_SHARED),
        ),
        season_note="Дата: 15.01.2030, сезон: зима.",
    )


def _row(branch: str, master: str, windows):
    return schedule_module.MasterDay(
        branch=branch,
        date=DAY,
        master=master,
        free_windows=tuple(
            schedule_module.FreeWindow(start, end) for start, end in windows
        ),
    )


def _patch_schedule(monkeypatch):
    """Одинаковые строки для обоих филиалов: 183947 (Бабушкинская) и 99817."""
    rows = []
    for branch in ("183947", "99817"):
        rows.append(_row(branch, "Карина", ((600, 660),)))
        rows.append(_row(branch, "Ляля Ахметханова", ((700, 760),)))
    data = schedule_module.ScheduleData(
        sheet_title="Лист1", rows=tuple(rows), fetched_at=NOW
    )
    monkeypatch.setattr(schedule_module, "is_configured", lambda: True)
    monkeypatch.setattr(schedule_module, "load_schedule", lambda: data)
    monkeypatch.setattr(
        schedule_module,
        "branch_for_location",
        lambda location_id, path=None: BRANCHES.get(
            str(location_id or "").strip()
        ),
    )
    return data


def _text_signature(text: str, profile: dict, location_id: str) -> str:
    """Текст с обезличенными контактами филиала: структура должна совпасть."""
    contacts = contacts_from_profile(location_id, profile)
    for token, value in (
        ("<ADDRESS>", contacts.address),
        ("<PHONE>", contacts.phone),
        ("<TELEGRAM>", contacts.telegram),
        ("<BOOKING>", contacts.booking_url),
    ):
        if value:
            text = text.replace(value, token)
    return text


def test_schedule_post_structure_matches_for_both_branches(monkeypatch):
    _patch_schedule(monkeypatch)
    drafts = {}
    for location_id in (LOCATION_TK_BB, LOCATION_TK_BL):
        slots = slots_post.collect_schedule_slots(location_id, DAY, now=NOW)
        assert slots is not None
        assert [item.master for item in slots.visible] == [
            "Карина",
            "Ляля Ахметханова",
        ]
        drafts[location_id] = slots_post.build_schedule_slots_draft(
            location_id, today=DAY, slots=slots, facts=facts_for(location_id)
        )

    bb = drafts[LOCATION_TK_BB]
    bl = drafts[LOCATION_TK_BL]
    for field in (
        "date",
        "platform",
        "format",
        "topic",
        "title",
        "cta",
        "visual_description",
        "notes",
        "source_mode",
        "status",
        "post_format",
    ):
        assert getattr(bb, field) == getattr(bl, field)
    assert bb.location_id != bl.location_id
    assert bb.hashtags.split() == ["#БьютиМенжинского", "#Москва"]
    assert bl.hashtags.split() == ["#БьютиБеляево", "#Москва"]
    assert _text_signature(
        bb.text, BB_PROFILE, LOCATION_TK_BB
    ) == _text_signature(bl.text, BL_PROFILE, LOCATION_TK_BL)
    assert "Менжинского" in bb.text and "Менжинского" not in bl.text
    assert "Миклухо" in bl.text and "Миклухо" not in bb.text
    assert "Карина" in bb.text and "Карина" in bl.text
    assert "Ляля: 11:40" in bb.text
    assert "Ляля: 11:40" in bl.text


def test_daily_free_slots_plan_matches_for_both_branches():
    bb = build_free_slots(LOCATION_TK_BB, START, 30)
    bl = build_free_slots(LOCATION_TK_BL, START, 30)

    assert len(bb) == len(bl) == 30

    def signature(slots):
        return [
            (slot.date, slot.weekday, slot.formation, slot.kind, slot.topic)
            for slot in slots
        ]

    assert signature(bb) == signature(bl)
    assert {slot.location_id for slot in bl} == {LOCATION_TK_BL}
    assert len(build_free_slots(LOCATION_TK_BL, START, 7)) == 7
    with pytest.raises(ValueError):
        build_free_slots(LOCATION_TK_BL, START, 0)
    assert validate_free_slots_plan(bb, LOCATION_TK_BB, 30) == []
    assert validate_free_slots_plan(bl, LOCATION_TK_BL, 30) == []

    bb_issues = validate_free_slots_plan(
        build_schedule(LOCATION_TK_BB, START, 7), LOCATION_TK_BB, 7
    )
    bl_issues = validate_free_slots_plan(
        build_schedule(LOCATION_TK_BL, START, 7), LOCATION_TK_BL, 7
    )
    assert [issue.code for issue in bb_issues] == ["free_slots_missing"]
    assert [issue.code for issue in bl_issues] == ["free_slots_missing"]


def test_cqg_rules_match_for_both_branches(monkeypatch):
    _patch_schedule(monkeypatch)
    reports = {}
    for location_id in (LOCATION_TK_BB, LOCATION_TK_BL):
        facts = facts_for(location_id)
        slots = slots_post.collect_schedule_slots(location_id, DAY, now=NOW)
        assert slots is not None
        draft = slots_post.build_schedule_slots_draft(
            location_id, today=DAY, slots=slots, facts=facts
        )
        plan_row = slots_post.build_schedule_slots_plan_row(
            location_id, today=DAY, slots=slots
        )
        reports[location_id] = validate_post_draft(
            draft,
            plan_row=plan_row,
            facts=facts,
            today=DAY,
            with_judge=False,
            check_contacts=True,
        )

    bb = reports[LOCATION_TK_BB]
    bl = reports[LOCATION_TK_BL]
    assert bb.decision == bl.decision
    assert [issue.code for issue in bb.issues] == [
        issue.code for issue in bl.issues
    ]
    codes = {issue.code for issue in bb.issues}
    assert "missing_contacts" not in codes
    assert "foreign_contact" not in codes
    assert [
        (claim.claim_type, claim.confirmed) for claim in bb.claim_checks
    ] == [
        (claim.claim_type, claim.confirmed) for claim in bl.claim_checks
    ]


@pytest.mark.parametrize(
    "location_id",
    [LOCATION_ZH_L, LOCATION_ZH_S, LOCATION_TK_SHARED, "UNKNOWN", ""],
)
def test_other_locations_do_not_get_free_slots(location_id, monkeypatch):
    _patch_schedule(monkeypatch)
    assert build_free_slots(location_id, START, 3) == []
    assert validate_free_slots_plan([], location_id, 3) == []
    assert slots_post.collect_schedule_slots(location_id, DAY, now=NOW) is None
    with pytest.raises(ValueError):
        slots_post.build_schedule_slots_draft(
            location_id, today=DAY, slots=None, facts=None
        )
    with pytest.raises(ValueError):
        build_free_slots_draft(
            location_id,
            today=DAY,
            today_report=None,
            tomorrow_report=None,
            facts=None,
        )


def test_free_slots_text_lists_all_format_locations():
    assert set(FREE_SLOTS_LOCATIONS) == {
        LOCATION_TK,
        LOCATION_TK_BB,
        LOCATION_TK_BL,
    }
    assert "только для локации" in FREE_SLOTS_TK_ONLY_TEXT
    assert "«Точка Красоты Бабушкинская»" in FREE_SLOTS_TK_ONLY_TEXT
    assert "«Точка Красоты Беляево»" in FREE_SLOTS_TK_ONLY_TEXT


def _callback(data: str) -> dict:
    return {
        "callback_query": {
            "id": "cb-1",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _message(text: str) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "text": text,
        }
    }


class _Writer:
    client = None

    def read_plans(self):
        return []

    def read_publications(self):
        return []

    def find_plan_row(self, *args, **kwargs):
        return None


def test_bot_schedule_path_gives_same_draft_for_both_branches(monkeypatch):
    _patch_schedule(monkeypatch)
    monkeypatch.setattr(
        handlers_module,
        "collect_schedule_slots",
        lambda location_id, day: slots_post.collect_schedule_slots(
            location_id, DAY, now=NOW
        ),
    )
    monkeypatch.setattr(
        handlers_module,
        "validate_post_draft",
        lambda *args, **kwargs: SimpleNamespace(
            decision="approve", score=95.0, issues=[]
        ),
    )
    monkeypatch.setattr(
        handlers_module,
        "save_validation_report",
        lambda *args, **kwargs: "report.json",
    )
    monkeypatch.setattr(
        handlers_module, "save_post_draft", lambda *args, **kwargs: None
    )

    drafts = {}
    for location_id in (LOCATION_TK_BB, LOCATION_TK_BL):
        bot = TelegramBot(
            writer_factory=lambda: _Writer(),
            facts_factory=lambda loc, platform="Telegram": facts_for(loc),
            allowed_user_ids=(USER_ID,),
        )
        bot.handle(_callback("mode:post"))
        bot.handle(_callback(f"loc:{location_id}"))
        messages = bot.handle(_message("Свободные окна на сегодня"))
        assert "Черновик поста" in messages[0].text
        session = bot._sessions.get(CHAT_ID)
        assert session.pending_post is not None
        drafts[location_id] = session.pending_post

    bb = drafts[LOCATION_TK_BB]
    bl = drafts[LOCATION_TK_BL]
    assert bb.location_id == LOCATION_TK_BB
    assert bl.location_id == LOCATION_TK_BL
    for field in (
        "date",
        "platform",
        "format",
        "topic",
        "title",
        "cta",
        "visual_description",
        "notes",
        "source_mode",
        "status",
        "post_format",
    ):
        assert getattr(bb, field) == getattr(bl, field)
    assert _text_signature(bb.text, BB_PROFILE, LOCATION_TK_BB) == (
        _text_signature(bl.text, BL_PROFILE, LOCATION_TK_BL)
    )


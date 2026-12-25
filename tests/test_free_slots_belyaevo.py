"""Тесты запуска 10б: «Свободные окошки» для Беляево (расписание и пост)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from rag_assistant import schedule as schedule_module
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content.branding import brand_for_location, brand_key_for_location
from rag_assistant.content.contacts import (
    append_contact_block,
    contact_block,
    contacts_from_profile,
)
from rag_assistant.content.facts import Facts
from rag_assistant.content.quality_gate import validate_post_draft
from rag_assistant.knowledge.locations import (
    FREE_SLOTS_LOCATIONS,
    LOCATION_TK,
    LOCATION_TK_BB,
    LOCATION_TK_BL,
    LOCATION_ZH_L,
    hashtag_allowed_for,
    hashtag_geo_hint,
)

BL_PROFILE = {
    "location_id": "TK_BL",
    "entity_name": "Точка Красоты Беляево",
    "address": "Москва, ул. Миклухо-Маклая, д.18 к.3",
    "hours": "10:00–22:00",
    "phone": 9167912509.0,
    "telegram": "@Tochka_belyevo",
    "booking_url": "https://n121174.yclients.ru",
}
BRANCHES = {
    LOCATION_TK: "183947",
    LOCATION_TK_BB: "183947",
    LOCATION_TK_BL: "99817",
}
DAY = date(2030, 1, 15)
NOW = datetime(2030, 1, 10, 9, 0, tzinfo=timezone.utc)
CHAT_ID = 501
USER_ID = 502
_NO_SLOTS = object()


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Изоляция от .env: настройки задаём только через monkeypatch."""
    monkeypatch.setenv("ALCOHOL_POLICY", "")
    monkeypatch.delenv("VALIDATION_REPORTS_DIR", raising=False)
    monkeypatch.delenv("JUDGE_MODEL", raising=False)


def facts_bl() -> Facts:
    return Facts(
        location_id=LOCATION_TK_BL,
        profile=dict(BL_PROFILE),
        cta=("Запишитесь в Telegram",),
        hashtags=(
            ("#БьютиБеляево", "TK_BL"),
            ("#Москва", "TK_SHARED"),
            ("#БьютиМенжинского", "TK_BB"),
        ),
        season_note="Дата: 15.01.2030, сезон: зима.",
    )


def _row(branch: str, master: str, windows: tuple[tuple[int, int], ...]):
    return schedule_module.MasterDay(
        branch=branch,
        date=DAY,
        master=master,
        free_windows=tuple(
            schedule_module.FreeWindow(start, end) for start, end in windows
        ),
    )


def _patch_schedule(monkeypatch) -> schedule_module.ScheduleData:
    """Тестовое расписание: строки Бабушкинской (183947) и Беляево (99817)."""
    data = schedule_module.ScheduleData(
        sheet_title="Лист1",
        rows=(
            _row("183947", "Карина", ((600, 660),)),
            _row("183947", "Ляля Ахметханова", ((700, 1300),)),
            _row("99817", "Тина", ((690, 1050),)),
            _row("99817", "Майя", ((1080, 1320),)),
        ),
        fetched_at=NOW,
    )
    monkeypatch.setattr(schedule_module, "is_configured", lambda: True)
    monkeypatch.setattr(schedule_module, "load_schedule", lambda: data)
    monkeypatch.setattr(
        schedule_module,
        "branch_for_location",
        lambda location_id, path=None: BRANCHES.get(str(location_id or "").strip()),
    )
    return data


def _slots(location_id: str):
    return slots_post.collect_schedule_slots(location_id, DAY, now=NOW)


def test_belyaevo_enabled_for_free_slots():
    assert LOCATION_TK_BL in FREE_SLOTS_LOCATIONS
    assert LOCATION_TK_BB in FREE_SLOTS_LOCATIONS
    assert LOCATION_TK in FREE_SLOTS_LOCATIONS
    assert LOCATION_ZH_L not in FREE_SLOTS_LOCATIONS


def test_belyaevo_slots_use_only_own_branch(monkeypatch):
    _patch_schedule(monkeypatch)
    slots = _slots(LOCATION_TK_BL)
    assert slots is not None
    assert {item.master for item in slots.masters} == {"Тина", "Майя"}
    assert "Карина" not in {item.master for item in slots.masters}


def test_babushkinskaya_slots_unchanged(monkeypatch):
    _patch_schedule(monkeypatch)
    for location_id in (LOCATION_TK_BB, LOCATION_TK):
        slots = _slots(location_id)
        assert slots is not None
        assert {item.master for item in slots.masters} == {
            "Карина",
            "Ляля Ахметханова",
        }


def test_other_locations_have_no_schedule_slots(monkeypatch):
    _patch_schedule(monkeypatch)
    for location_id in (LOCATION_ZH_L, "ZH_S", "UNKNOWN"):
        assert _slots(location_id) is None


def test_belyaevo_post_has_canonical_contacts_without_duplicate(monkeypatch):
    _patch_schedule(monkeypatch)
    slots = _slots(LOCATION_TK_BL)
    facts = facts_bl()

    draft = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BL, today=DAY, slots=slots, facts=facts
    )

    assert draft.location_id == LOCATION_TK_BL
    assert "Свободные окошки на 15.01" in draft.text
    assert "Тина" in draft.text
    assert "Карина" not in draft.text
    assert "Записаться можно по телефону +7 (916) 791-25-09" in draft.text
    assert "в Telegram @Tochka_belyevo" in draft.text
    assert "https://n121174.yclients.ru" in draft.text
    assert draft.text.count("791-25-09") == 1

    contacts = contacts_from_profile(LOCATION_TK_BL, facts.profile)
    assert contacts.phone == "+7 (916) 791-25-09"
    block = contact_block(contacts)
    assert "📍 Точка Красоты, Миклухо-Маклая 18к3" in block
    updated, added = append_contact_block(draft.text, contacts)
    assert added is False
    assert updated == draft.text


def test_belyaevo_post_passes_check_contacts(monkeypatch):
    _patch_schedule(monkeypatch)
    slots = _slots(LOCATION_TK_BL)
    facts = facts_bl()
    draft = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BL, today=DAY, slots=slots, facts=facts
    )
    plan_row = slots_post.build_schedule_slots_plan_row(
        LOCATION_TK_BL, today=DAY, slots=slots
    )

    report = validate_post_draft(
        draft,
        plan_row=plan_row,
        facts=facts,
        today=DAY,
        with_judge=False,
        check_contacts=True,
    )

    codes = {issue.code for issue in report.issues}
    assert "missing_contacts" not in codes
    assert "foreign_contact" not in codes


def test_belyaevo_brand_and_hashtags(monkeypatch):
    _patch_schedule(monkeypatch)
    slots = _slots(LOCATION_TK_BL)
    draft = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BL, today=DAY, slots=slots, facts=facts_bl()
    )

    assert brand_key_for_location(LOCATION_TK_BL) == "tk"
    brand = brand_for_location(LOCATION_TK_BL)
    assert brand is not None
    assert brand.logo is not None
    assert Path(brand.logo).name == "TK.png"

    assert hashtag_allowed_for(hashtag_geo_hint("#БьютиБеляево"), LOCATION_TK_BL)
    assert hashtag_allowed_for(hashtag_geo_hint("#Москва"), LOCATION_TK_BL)
    assert not hashtag_allowed_for(
        hashtag_geo_hint("#БьютиМенжинского"), LOCATION_TK_BL
    )
    assert not hashtag_allowed_for(hashtag_geo_hint("#БьютиБеляево"), LOCATION_TK_BB)
    assert "#БьютиБеляево" in draft.hashtags
    assert "#БьютиМенжинского" not in draft.hashtags


def test_shop_keeps_no_free_slots_draft(monkeypatch):
    _patch_schedule(monkeypatch)
    with pytest.raises(ValueError):
        slots_post.build_schedule_slots_draft(
            LOCATION_ZH_L, today=DAY, slots=None, facts=None
        )


def _callback(data: str) -> dict:
    return {
        "callback_query": {
            "id": "cb-1",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _bot_for(
    monkeypatch,
    *,
    loader=None,
    collect_result: object = _NO_SLOTS,
    facts: Facts | None = None,
):
    """Бот с подменённым расписанием: настройки задаются только monkeypatch."""
    from rag_assistant.bot import handlers as handlers_module
    from rag_assistant.bot.handlers import TelegramBot

    _patch_schedule(monkeypatch)
    if collect_result is _NO_SLOTS:
        monkeypatch.setattr(
            handlers_module,
            "collect_schedule_slots",
            lambda location_id, day: slots_post.collect_schedule_slots(
                location_id, DAY, now=NOW
            ),
        )
    else:
        monkeypatch.setattr(
            handlers_module,
            "collect_schedule_slots",
            lambda location_id, day: collect_result,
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
    return TelegramBot(
        writer_factory=lambda: _Writer(),
        facts_factory=lambda location_id, platform="Telegram": facts or facts_bl(),
        schedule_loader_factory=loader,
        allowed_user_ids=(USER_ID,),
    )


def test_free_slots_only_text_lists_all_format_locations():
    from rag_assistant.bot.handlers import FREE_SLOTS_TK_ONLY_TEXT

    assert "только для локации" in FREE_SLOTS_TK_ONLY_TEXT
    assert "«Точка Красоты Бабушкинская»" in FREE_SLOTS_TK_ONLY_TEXT
    assert "«Точка Красоты Беляево»" in FREE_SLOTS_TK_ONLY_TEXT


def test_belyaevo_never_uses_legacy_occupancy_report(monkeypatch):
    def legacy_loader(day):
        raise AssertionError(
            "data/free_slots/schedule.json не должен читаться для Беляево"
        )

    bot = _bot_for(monkeypatch, loader=legacy_loader)
    bot.handle(_callback("mode:post"))
    bot.handle(_callback("loc:TK_BL"))

    messages = bot.handle(_message("Свободные окна на сегодня"))

    assert "Черновик поста" in messages[0].text
    session = bot._sessions.get(CHAT_ID)
    assert session.pending_post is not None
    assert session.pending_post.location_id == LOCATION_TK_BL
    assert "Тина" in session.pending_post.text
    assert "Карина" not in session.pending_post.text


def test_belyaevo_without_schedule_does_not_read_legacy_report(monkeypatch):
    def legacy_loader(day):
        raise AssertionError(
            "data/free_slots/schedule.json не должен читаться для Беляево"
        )

    bot = _bot_for(monkeypatch, loader=legacy_loader, collect_result=None)
    bot.handle(_callback("mode:post"))
    bot.handle(_callback("loc:TK_BL"))

    messages = bot.handle(_message("Свободные окна на сегодня"))

    assert messages[0].text == schedule_module.SCHEDULE_NO_BRANCH_TEXT
    assert bot._sessions.get(CHAT_ID).pending_post is None


def test_cli_belyaevo_uses_schedule_branch(monkeypatch):
    from rag_assistant import cli
    from rag_assistant.content import facts as facts_module
    from rag_assistant.content import free_slots as free_slots_module
    from rag_assistant.content import quality_gate as quality_gate_module
    from rag_assistant.content import quality_reports as quality_reports_module

    _patch_schedule(monkeypatch)
    monkeypatch.setattr(
        facts_module,
        "collect_facts",
        lambda location_id, platform="Telegram": facts_bl(),
    )

    def fail_legacy(*args, **kwargs):
        raise AssertionError(
            "data/free_slots/schedule.json не должен читаться для Беляево"
        )

    monkeypatch.setattr(free_slots_module, "load_schedule_for_day", fail_legacy)
    monkeypatch.setattr(
        quality_gate_module,
        "validate_post_draft",
        lambda *args, **kwargs: SimpleNamespace(
            decision="approve", score=95.0, issues=[]
        ),
    )
    monkeypatch.setattr(
        quality_reports_module,
        "save_validation_report",
        lambda *args, **kwargs: "report.json",
    )

    draft = cli.run_generate_free_slots_post(
        "2030-01-15", platform="Telegram", location_id="TK_BL"
    )

    assert draft is not None
    assert draft.location_id == LOCATION_TK_BL
    assert "Тина" in draft.text
    assert "Карина" not in draft.text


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


class TestBotFreeSlotsBelyaevo:
    def _bot(self, monkeypatch):
        from rag_assistant.bot import handlers as handlers_module
        from rag_assistant.bot.handlers import TelegramBot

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
        return TelegramBot(
            writer_factory=lambda: _Writer(),
            facts_factory=lambda location_id, platform="Telegram": facts_bl(),
            allowed_user_ids=(USER_ID,),
        )

    def test_belyaevo_free_slots_creates_draft(self, monkeypatch):
        bot = self._bot(monkeypatch)
        bot.handle(_callback("mode:post"))
        bot.handle(_callback("loc:TK_BL"))

        messages = bot.handle(_message("Свободные окна на сегодня"))

        assert "Черновик поста" in messages[0].text
        session = bot._sessions.get(CHAT_ID)
        assert session.pending_post is not None
        assert session.pending_post.location_id == LOCATION_TK_BL
        assert "Тина" in session.pending_post.text
        assert "Карина" not in session.pending_post.text
        assert "791-25-09" in session.pending_post.text

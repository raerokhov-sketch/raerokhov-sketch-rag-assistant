"""Вторая точка салона: профиль, прайс, частота, меню и тексты."""

from dataclasses import replace
from datetime import date
from unittest.mock import patch

from rag_assistant.bot import keyboards
from rag_assistant.bot.intents import detect_location
from rag_assistant.content.facts import collect_facts
from rag_assistant.content.place_names import canonicalize_place_names
from rag_assistant.content.validators import (
    build_free_slots,
    build_schedule,
    validate_locations,
    weekly_target,
)
from rag_assistant.knowledge.locations import (
    LOCATION_TK,
    LOCATION_TK_BB,
    LOCATION_TK_BL,
    LOCATION_TK_SHARED,
    LOCATION_ZH_L,
)
from rag_assistant.knowledge.search import KnowledgeHit


def _hit(sheet_key: str, **metadata) -> KnowledgeHit:
    return KnowledgeHit(
        text="Тестовая строка базы знаний.",
        distance=0.0,
        metadata={"sheet_key": sheet_key, **metadata},
    )


def _facts_factory(profile_location: str):
    def fake_find_by_metadata(**kwargs):
        sheet = kwargs.get("sheet_key")
        if sheet == "profile":
            return [
                _hit(
                    "profile",
                    location_id=profile_location,
                    entity_name="Точка Красоты Беляево",
                    address="Москва, ул. Миклухо-Маклая, 18 к.3",
                )
            ]
        if sheet == "price":
            return [
                _hit(
                    "price",
                    location_id=LOCATION_TK_SHARED,
                    entity_name="Женская стрижка (длина до 25 см)",
                    price_value=950,
                    price_senior=1050,
                    is_active=True,
                )
            ]
        if sheet == "topics":
            return [
                _hit(
                    "topics",
                    location_id=LOCATION_TK_SHARED,
                    entity_name="Первый визит",
                    entity_id="TK-01",
                )
            ]
        if sheet == "cta":
            return [_hit("cta", location_id=LOCATION_TK, entity_name="Запишитесь в Telegram")]
        return []

    return fake_find_by_metadata


def test_belyaevo_gets_profile_services_and_brand_materials():
    with patch(
        "rag_assistant.content.facts.find_by_metadata",
        side_effect=_facts_factory(LOCATION_TK_BL),
    ):
        facts = collect_facts(LOCATION_TK_BL, platform="Telegram")

    assert facts.profile["location_id"] == LOCATION_TK_BL
    assert facts.label == "Точка Красоты Беляево"
    assert [row["entity_name"] for row in facts.services] == [
        "Женская стрижка (длина до 25 см)"
    ]
    assert [row["entity_name"] for row in facts.topics] == ["Первый визит"]
    assert facts.cta == ("Запишитесь в Telegram",)
    assert facts.neutral_cta == "Свободные окна уточняйте у администратора."


def test_legacy_tk_finds_babushkinskaya_profile():
    with patch(
        "rag_assistant.content.facts.find_by_metadata",
        side_effect=_facts_factory(LOCATION_TK_BB),
    ):
        facts = collect_facts(LOCATION_TK, platform="Telegram")

    # Профиль хранится под кодом TK_BB, а TK — исторический код того же филиала.
    assert facts.profile["location_id"] == LOCATION_TK_BB
    assert facts.profile["address"].startswith("Москва")


def test_both_salon_branches_use_salon_cadence():
    monday = date(2026, 12, 21)
    assert weekly_target(LOCATION_TK_BL) == weekly_target(LOCATION_TK_BB)
    assert len(build_schedule(LOCATION_TK_BL, monday, 7)) == len(
        build_schedule(LOCATION_TK_BB, monday, 7)
    )
    assert len(build_schedule(LOCATION_TK_BL, monday, 7)) == 7


def test_free_slots_for_babushkinskaya_and_belyaevo():
    monday = date(2026, 12, 21)
    babushkinskaya = build_free_slots(LOCATION_TK_BB, monday, 3)
    belyaevo = build_free_slots(LOCATION_TK_BL, monday, 3)
    assert len(babushkinskaya) == 3
    assert belyaevo == [
        replace(slot, location_id=LOCATION_TK_BL) for slot in babushkinskaya
    ]
    # Формат недоступен Жидкому хлебу и другим локациям.
    assert build_free_slots(LOCATION_ZH_L, monday, 3) == []
    assert build_free_slots("UNKNOWN", monday, 3) == []


def test_branches_do_not_mix_in_one_post():
    assert validate_locations("Ждём вас в Беляево", LOCATION_TK_BB)
    assert not validate_locations("Ждём вас на Менжинского, 27", LOCATION_TK_BB)
    assert validate_locations("Приходите на Менжинского, 27", LOCATION_TK_BL)


def test_both_salon_branches_are_in_location_menu():
    menu = keyboards.locations_menu()["inline_keyboard"]
    callbacks = {button["callback_data"] for row in menu for button in row}
    assert "loc:TK_BB" in callbacks
    assert "loc:TK_BL" in callbacks


def test_voice_phrase_detects_salon_branch():
    assert detect_location("Пост для Беляево на завтра") == (LOCATION_TK_BL, False)
    assert detect_location("Черновик для Бабушкинской") == (
        LOCATION_TK_BB,
        False,
    )
    # Общее «для салона» остаётся за Бабушкинской (исторический код TK).
    assert detect_location("Пост для салона") == (LOCATION_TK, False)


def test_canonical_address_per_branch():
    text, _fixes = canonicalize_place_names("Точка Красоты ждёт гостей", LOCATION_TK_BL)
    assert text == "Точка Красоты, Миклухо-Маклая 18к3 ждёт гостей"

    text, _fixes = canonicalize_place_names("Точка красоты ждёт гостей", LOCATION_TK_BB)
    assert text == "Точка Красоты, Менжинского 27 ждёт гостей"

    # Адрес другого филиала заменяется на адрес своей точки.
    text, _fixes = canonicalize_place_names(
        "Точка Красоты, Менжинского 27 ждёт гостей", LOCATION_TK_BL
    )
    assert text == "Точка Красоты, Миклухо-Маклая 18к3 ждёт гостей"

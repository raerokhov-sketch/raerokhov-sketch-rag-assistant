"""Политика «реклама алкоголя в публичных текстах» (ALCOHOL_POLICY).

Все тесты включают политику через monkeypatch и не зависят от .env.
"""

import json
from datetime import date
from types import SimpleNamespace

import pytest

from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content import alcohol
from rag_assistant.content import post_generator as post_generator_module
from rag_assistant.content.drafts import PostDraft
from rag_assistant.content.facts import Facts
from rag_assistant.content.policies import load_content_policy
from rag_assistant.content.post_generator import generate_post
from rag_assistant.content.post_prompt import (
    ALCOHOL_RULE,
    build_post_prompt,
    collect_prompt_facts,
)
from rag_assistant.content.quality_gate import check_alcohol, validate_post_draft
from rag_assistant.content.safety import sanitize_text
from rag_assistant.content.story import generate_story_text
from rag_assistant.content.visuals import build_image_prompt

TODAY = date(2026, 12, 1)
PLAN = {
    "plan_id": "plan-ZH-2026-12-08-alcohol",
    "location_id": "ZH_L",
    "date": "2026-12-08",
    "format": "Пост",
    "topic": "Закуски к напиткам",
    "idea": "Сыр и снеки",
    "status": "draft",
}


def _facts_zh(**overrides) -> Facts:
    values = {
        "location_id": "ZH_L",
        "profile": {
            "location_id": "ZH_L",
            "entity_name": "Жидкий хлеб — Лукьяново",
            "address": "рядом с Серпуховом, за рекой",
            "hours": "10:00–20:00",
            "phone": "+7(900) 000-00-00",
            "booking_url": "",
        },
        "services": (),
        "products": (
            {
                "entity_name": "Пиво IPA Starovar",
                "price_value": 350,
                "unit": "л.",
                "category": "розлив",
                "alcohol_strength": "6,5%",
            },
            {
                "entity_name": "Крым безалкогольное",
                "price_value": 100,
                "unit": "л.",
                "category": "розлив",
                "alcohol_strength": "0,0%",
            },
            {
                "entity_name": "Лимонад Бочкари",
                "price_value": 135,
                "unit": "л.",
                "category": "напитки",
            },
        ),
        "promotions": (),
        "topics": (),
        "cta": ("Наличие уточняйте перед поездкой.",),
        "hashtags": (
            ("#РазливноеПиво", "ZH_L"),
            ("#МагазинНапитков", ""),
        ),
        "season_note": "Дата: 08.12.2026, сезон: зима.",
    }
    values.update(overrides)
    return Facts(**values)


def _draft(**overrides) -> PostDraft:
    values = {
        "plan_id": PLAN["plan_id"],
        "date": PLAN["date"],
        "location_id": "ZH_L",
        "platform": "Telegram",
        "format": "Пост",
        "topic": "Закуски к напиткам",
        "title": "Вечер закусок",
        "text": (
            "Сырные закуски и снеки к столу. "
            "Наличие уточняйте перед поездкой. 18+"
        ),
        "hashtags": "#МагазинНапитков #Закуски #Снеки",
        "cta": "Наличие уточняйте перед поездкой.",
        "visual_description": "Сыр и снеки на столе.",
    }
    values.update(overrides)
    return PostDraft(**values)


def test_soft_removes_alcohol_from_live_post(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "soft")
    monkeypatch.setattr(
        post_generator_module, "save_post_draft", lambda draft: None
    )
    payload = json.dumps(
        {
            "title": "Вечер закусок",
            "text": (
                "Пиво IPA Starovar — 350 ₽/л, скидка 10%. "
                "Алкоголь 0. 18+. "
                "Сырные закуски и снеки к столу. "
                "Наличие уточняйте перед поездкой."
            ),
            "hashtags": "#РазливноеПиво #МагазинНапитков",
            "cta": "Наличие уточняйте перед поездкой.",
            "visual_description": "Бутылка пива на столе.",
            "notes": "",
        },
        ensure_ascii=False,
    )

    draft = generate_post(
        PLAN,
        facts=_facts_zh(),
        llm=lambda system, user, temperature: payload,
        today=TODAY,
    )

    assert "IPA" not in draft.text
    assert "Starovar" not in draft.text
    assert "350" not in draft.text
    assert "алкоголь 0" not in draft.text.lower()
    assert "#РазливноеПиво" not in draft.hashtags
    assert alcohol.ALCOHOL_REMOVED_NOTE in draft.notes
    assert "пив" not in draft.visual_description.lower()
    assert "бутылк" not in draft.visual_description.lower()
    preview = TelegramBot._format_post_preview(
        None,
        draft,
        SimpleNamespace(decision="rejected", score=0.0, issues=[]),
        "report.json",
    )
    assert "Что проверить:" in preview
    assert alcohol.ALCOHOL_REMOVED_NOTE in preview


def test_topic_about_beer_is_rejected(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "soft")
    plan_row = {
        **PLAN,
        "topic": "Разливное пиво IPA",
        "idea": "Разливное пиво",
    }
    draft = _draft()

    report = validate_post_draft(
        draft,
        plan_row=plan_row,
        facts=_facts_zh(),
        today=TODAY,
        with_judge=False,
    )

    errors = [
        issue for issue in report.errors() if issue.code == "alcohol_advertising"
    ]
    assert errors
    assert "Выберите другую тему" in errors[0].message
    assert report.decision == "rejected"
    preview = TelegramBot._format_post_preview(None, draft, report, "report.json")
    assert "Статус: Требует правки" in preview
    assert "Выберите другую тему" in preview


def test_non_alcoholic_beer_is_kept_with_warning(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "soft")
    policy = load_content_policy("drinks")
    text = "Безалкогольное пиво Балтика 0, 0,0% — новинка."

    result = sanitize_text(text, location_id="ZH_L")
    assert "Балтика" in result.text
    assert alcohol.ALCOHOL_REMOVED_NOTE not in result.fixes

    issues = check_alcohol(
        _draft(text=text),
        {**PLAN, "topic": "Новинки"},
        _facts_zh(),
        policy,
    )
    assert [issue.code for issue in issues] == ["non_alcoholic_beer"]
    assert issues[0].severity == "warning"


def test_beer_without_non_alcoholic_marker_is_removed(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "soft")

    result = sanitize_text("Пиво Балтика 0 — новинка.", location_id="ZH_L")

    assert "Балтика" not in result.text
    assert alcohol.ALCOHOL_REMOVED_NOTE in result.fixes


def test_block_removes_non_alcoholic_beer_too(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "block")
    policy = load_content_policy("drinks")
    text = "Безалкогольное пиво Балтика 0, 0,0% — новинка."

    result = sanitize_text(text, location_id="ZH_L")
    assert "Балтика" not in result.text

    issues = check_alcohol(
        _draft(text=text),
        {**PLAN, "topic": "Новинки"},
        _facts_zh(),
        policy,
    )
    assert [issue.code for issue in issues] == ["alcohol_advertising"]
    assert issues[0].severity == "error"


def test_non_alcoholic_drinks_have_no_false_positives(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "soft")
    policy = load_content_policy("drinks")
    texts = (
        "Безалкогольный лимонад 135 ₽/л.",
        "Квас хлебный.",
        "Ромашковый чай.",
        "Апельсиновый сок.",
    )

    for text in texts:
        result = sanitize_text(text, location_id="ZH_L")
        assert text.split(".")[0] in result.text
        assert alcohol.ALCOHOL_REMOVED_NOTE not in result.fixes
        issues = check_alcohol(
            _draft(text=text, title="Напитки", topic="Напитки"),
            {**PLAN, "topic": "Напитки"},
            _facts_zh(),
            policy,
        )
        assert issues == []


def test_warn_mode_keeps_text_and_gives_warning(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "warn")
    policy = load_content_policy("drinks")
    text = "Разливное пиво IPA Starovar — 350 ₽."

    result = sanitize_text(text, location_id="ZH_L")
    assert "IPA Starovar" in result.text

    issues = check_alcohol(
        _draft(text=text), {**PLAN, "topic": "Закуски"}, _facts_zh(), policy
    )
    assert issues
    assert all(issue.severity == "warning" for issue in issues)
    assert any(issue.code == "alcohol_advertising" for issue in issues)


def test_generator_facts_and_prompt_exclude_alcohol(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "soft")
    facts = _facts_zh(
        promotions=(
            {
                "entity_name": "От 3 литров пенного дешевле",
                "promo_available": True,
                "valid_until": "2027-12-31",
                "conditions": "Скидка 10%",
                "restrictions": "При покупке 3 литров разливного пива",
            },
            {
                "entity_name": "Безалкогольное пиво — скидка 10%",
                "promo_available": True,
                "valid_until": "2027-12-31",
                "conditions": "Скидка 10%",
            },
        ),
        topics=(
            {"entity_name": "Разливное пиво"},
            {"entity_name": "Закуски к напиткам"},
        ),
    )

    prepared = collect_prompt_facts(
        PLAN, facts, platform="Telegram", today=TODAY
    )
    product_names = [row["entity_name"] for row in prepared.products]
    promo_names = [row["entity_name"] for row in prepared.promotions]
    topic_names = [row["entity_name"] for row in prepared.topics]

    assert "Пиво IPA Starovar" not in product_names
    assert "Крым безалкогольное" in product_names
    assert "Лимонад Бочкари" in product_names
    assert "От 3 литров пенного дешевле" not in promo_names
    assert "Безалкогольное пиво — скидка 10%" in promo_names
    assert "Разливное пиво" not in topic_names
    assert "Закуски к напиткам" in topic_names

    system, user = build_post_prompt(
        PLAN, facts, platform="Telegram", today=TODAY
    )
    assert ALCOHOL_RULE in system
    assert ALCOHOL_RULE in user
    assert "Пиво IPA Starovar" not in user
    assert "Крым безалкогольное" in user


def test_story_fields_remove_alcohol(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "soft")
    draft = _draft(
        title="Пивной вечер",
        text=(
            "Сырные закуски и снеки к столу. "
            "Наличие уточняйте перед поездкой. 18+"
        ),
        cta="Пиво к столу",
        visual_description="Бутылка пива",
    )
    payload = json.dumps(
        {
            "title": "Разливное пиво IPA",
            "offer": "Пиво Starovar 350 ₽",
            "cta": "Берите пиво",
            "caption": "Пиво и закуски",
        },
        ensure_ascii=False,
    )

    story = generate_story_text(
        draft,
        llm=lambda system, user, temperature: payload,
        location_id="ZH_L",
    )

    assert "пив" not in story.title.lower()
    assert "starovar" not in story.offer.lower()
    assert "пив" not in story.cta.lower()
    assert "пив" not in story.caption.lower()
    assert alcohol.ALCOHOL_REMOVED_NOTE in story.fixes


def test_visual_prompt_forbids_alcohol(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "soft")
    draft = _draft(
        title="Пивной вечер",
        topic="Разливное пиво",
        visual_description="Бутылка пива и пивной кран на столе",
    )

    prompt = build_image_prompt(draft, niche="drinks")

    assert "без алкоголя" in prompt
    assert "без пивных кранов" in prompt
    assert "Бутылка пива" not in prompt
    frame_lines = [
        line for line in prompt.splitlines() if line.startswith("Кадр:")
    ]
    assert all("пив" not in line.lower() for line in frame_lines)
    assert all("бутылк" not in line.lower() for line in frame_lines)


def test_policy_is_disabled_without_env(monkeypatch):
    monkeypatch.delenv("ALCOHOL_POLICY", raising=False)
    policy = load_content_policy("drinks")
    text = "Разливное пиво IPA Starovar — 350 ₽."

    result = sanitize_text(text, location_id="ZH_L")

    assert "IPA Starovar" in result.text
    assert alcohol.policy_mode() == alcohol.MODE_OFF
    assert alcohol.startup_warning() == alcohol.UNSET_WARNING
    assert check_alcohol(_draft(text=text), PLAN, _facts_zh(), policy) == []


def test_monkeypatch_resets_policy_between_tests(monkeypatch):
    monkeypatch.setenv("ALCOHOL_POLICY", "block")
    assert alcohol.policy_mode() == alcohol.MODE_BLOCK
    assert alcohol.startup_warning() == ""

    monkeypatch.delenv("ALCOHOL_POLICY", raising=False)
    assert alcohol.policy_mode() == alcohol.MODE_OFF


def test_salon_wording_is_not_alcohol():
    """«Мастером» не должно считаться ромом, иначе посты салона блокируются."""
    sentence = "Подберём форму и длину вместе с мастером."

    assert alcohol.find_markers(sentence) == ()
    assert alcohol.classify(sentence) == "none"
    assert alcohol.alcohol_sentences(sentence) == ()
    # Настоящий ром по-прежнему распознаётся.
    assert alcohol.classify("Ром и кола") == "alcohol"

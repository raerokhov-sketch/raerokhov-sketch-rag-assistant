"""Политики ниш управляют названиями, нишами и поставкой без правок кода."""

from rag_assistant.content.entities import replace_unknown_entities
from rag_assistant.content.facts import Facts
from rag_assistant.content.policies import (
    clear_policy_cache,
    content_generic_words_for_location,
    foreign_niche_markers,
    location_names_for_location,
    supply_note_triggers_for_location,
)
from rag_assistant.content.post_prompt import supply_note_required

COMMON = """\
schema_version: 1
locations:
  X1: {niche: lingerie, hashtag_niche: "Магазин нижнего белья", names: ["Ателье Кружева", "Кружева"]}
default_platform: telegram
platforms:
  telegram: {min_chars: 10, max_chars: 1000}
"""

LINGERIE = """\
niche: lingerie
niche_markers: [бельё, кружево, комплект]
content_generic_words: [магазин]
supply_note_triggers: [поставка]
supply_confirmation_markers: [в наличии, поступили]
"""

BEAUTY = """\
niche: beauty
niche_markers: [стрижка, уход]
"""


def _policy_dir(tmp_path):
    (tmp_path / "quality_gate.yaml").write_text(COMMON, encoding="utf-8")
    (tmp_path / "lingerie.yaml").write_text(LINGERIE, encoding="utf-8")
    (tmp_path / "beauty.yaml").write_text(BEAUTY, encoding="utf-8")
    clear_policy_cache()
    return tmp_path


def test_location_names_and_generic_words_come_from_yaml(tmp_path):
    policy_dir = _policy_dir(tmp_path)

    assert location_names_for_location("X1", policy_dir=policy_dir) == (
        "Ателье Кружева",
        "Кружева",
    )
    assert content_generic_words_for_location("X1", policy_dir=policy_dir) == (
        "магазин",
    )
    assert supply_note_triggers_for_location("X1", policy_dir=policy_dir) == (
        "поставка",
    )


def test_brand_forms_are_protected_for_fictional_location(tmp_path):
    policy_dir = _policy_dir(tmp_path)
    facts = Facts(location_id="X1", policy_dir=policy_dir)
    protected = facts.protected_names()

    for phrase in ("Ателье Кружева", "Ателье Кружевами", "Ателье Кружевам"):
        result = replace_unknown_entities(
            f"Новая коллекция {phrase}\nИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ: {phrase}",
            [],
            [],
            protected,
        )
        assert phrase in result.text
        assert result.fixes == ()
        assert result.issues == ()


def test_unknown_quoted_entity_is_not_replaced_by_category(tmp_path):
    policy_dir = _policy_dir(tmp_path)
    facts = Facts(location_id="X1", policy_dir=policy_dir)

    result = replace_unknown_entities(
        "Кружевные палочки\nИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ: кружевные палочки",
        [],
        [],
        facts.protected_names(),
    )

    assert "кружевные палочки" in result.text.lower()
    assert "раздел" not in result.text
    assert [issue.code for issue in result.issues] == ["unknown_entity"]


def test_foreign_niche_is_detected_by_policy_markers(tmp_path):
    policy_dir = _policy_dir(tmp_path)

    assert set(foreign_niche_markers(
        "стрижка и уход за волосами", "X1", policy_dir=policy_dir
    )) == {"стрижка", "уход"}
    assert foreign_niche_markers(
        "бельё и комплект", "X1", policy_dir=policy_dir
    ) == ()


def test_supply_note_trigger_is_separate_from_supply_markers(tmp_path):
    policy_dir = _policy_dir(tmp_path)
    triggers = supply_note_triggers_for_location("X1", policy_dir=policy_dir)
    facts = Facts(location_id="X1", policy_dir=policy_dir)

    assert triggers == ("поставка",)
    assert supply_note_required(
        {"topic": "Новая коллекция", "idea": "", "notes": "подтвердить поставку"},
        facts,
        triggers,
    )
    assert not supply_note_required(
        {"topic": "Новая коллекция", "idea": "", "notes": "в наличии"},
        facts,
        triggers,
    )

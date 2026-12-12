"""Товары в фактах локации запрашиваются с фильтром по точке."""

from unittest.mock import patch

from rag_assistant.content.facts import collect_facts
from rag_assistant.knowledge.search import KnowledgeHit


def _hit(sheet_key: str, **metadata) -> KnowledgeHit:
    return KnowledgeHit(
        text="Товар: Тестовая позиция.",
        distance=0.0,
        metadata={"sheet_key": sheet_key, **metadata},
    )


def test_products_are_requested_for_the_draft_location():
    calls: list[dict] = []

    def fake_find_by_metadata(**kwargs):
        calls.append(kwargs)
        if kwargs.get("sheet_key") == "products":
            return [
                _hit(
                    "products",
                    location_id="ZH_S",
                    entity_name="Тестовая позиция",
                    price_value=100,
                    unit="шт.",
                )
            ]
        return []

    with patch(
        "rag_assistant.content.facts.find_by_metadata",
        side_effect=fake_find_by_metadata,
    ):
        facts = collect_facts("ZH_S", platform="Telegram")

    product_calls = [call for call in calls if call.get("sheet_key") == "products"]
    assert product_calls
    assert product_calls[0]["location_id"] == "ZH_S"
    assert [row["entity_name"] for row in facts.products] == ["Тестовая позиция"]


def test_salon_does_not_request_shop_products():
    calls: list[dict] = []

    def fake_find_by_metadata(**kwargs):
        calls.append(kwargs)
        return []

    with patch(
        "rag_assistant.content.facts.find_by_metadata",
        side_effect=fake_find_by_metadata,
    ):
        collect_facts("TK", platform="Telegram")

    assert not [call for call in calls if call.get("sheet_key") == "products"]

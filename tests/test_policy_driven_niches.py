"""Ниши хештегов и маркеры наличия берутся из политик, без правки кода."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rag_assistant.content.facts import collect_facts
from rag_assistant.content.policies import (
    hashtag_niche_for_location,
    supply_confirmation_markers_for_location,
)
from rag_assistant.content.validators import validate_no_stock_claims
from rag_assistant.knowledge.search import KnowledgeHit

COMMON_POLICY = """\
schema_version: 1
locations:
  X1: {niche: lingerie, hashtag_niche: "Магазин нижнего белья"}
  X2: {niche: lingerie}
default_platform: telegram
platforms:
  telegram: {min_chars: 10, max_chars: 1000}
"""

NICHE_POLICY = """\
niche: lingerie
supply_confirmation_markers: [поступил, уже в наличии]
"""


def _hit(tag: str, niche: str, geo: str = "") -> KnowledgeHit:
    return KnowledgeHit(
        text=f"Хештег: {tag}",
        distance=0.0,
        metadata={
            "sheet_key": "hashtags",
            "entity_name": tag,
            "geo_hint": geo,
            "platform": "Telegram",
            "niche": niche,
        },
    )


class PolicyDrivenNicheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.policy_dir = Path(self._temporary.name)
        (self.policy_dir / "quality_gate.yaml").write_text(
            COMMON_POLICY, encoding="utf-8"
        )
        (self.policy_dir / "lingerie.yaml").write_text(
            NICHE_POLICY, encoding="utf-8"
        )

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_hashtag_niche_and_supply_markers_come_from_policy(self) -> None:
        self.assertEqual(
            hashtag_niche_for_location("X1", policy_dir=self.policy_dir),
            "Магазин нижнего белья",
        )
        self.assertEqual(
            supply_confirmation_markers_for_location(
                "X1", policy_dir=self.policy_dir
            ),
            ("поступил", "уже в наличии"),
        )

    def test_new_location_hashtags_are_filtered_by_its_policy(self) -> None:
        def fake_find_by_metadata(**kwargs):
            if kwargs.get("sheet_key") != "hashtags":
                return []
            return [
                _hit("#Кружево", "Магазин нижнего белья"),
                _hit("#БьютиСоветы", "Салон красоты"),
            ]

        with patch(
            "rag_assistant.content.facts.find_by_metadata",
            side_effect=fake_find_by_metadata,
        ):
            facts = collect_facts(
                "X1", platform="Telegram", policy_dir=self.policy_dir
            )

        self.assertEqual(
            [tag for tag, _geo in facts.hashtags], ["#Кружево"]
        )

    def test_new_location_supply_check_uses_its_policy(self) -> None:
        markers = supply_confirmation_markers_for_location(
            "X1", policy_dir=self.policy_dir
        )

        issues = validate_no_stock_claims(
            "Комплект поступил, уже в наличии", markers
        )

        self.assertEqual(
            [issue.code for issue in issues], ["unverified_availability"]
        )

    def test_missing_hashtag_niche_keeps_only_geo_tags_and_warns(self) -> None:
        def fake_find_by_metadata(**kwargs):
            if kwargs.get("sheet_key") != "hashtags":
                return []
            return [
                _hit("#ОбщийТег", "Магазин нижнего белья"),
                _hit("#ЛокальныйТег", "Магазин нижнего белья", geo="X2"),
            ]

        with patch(
            "rag_assistant.content.facts.find_by_metadata",
            side_effect=fake_find_by_metadata,
        ):
            facts = collect_facts(
                "X2", platform="Telegram", policy_dir=self.policy_dir
            )

        self.assertEqual(
            [tag for tag, _geo in facts.hashtags], ["#ЛокальныйТег"]
        )
        self.assertTrue(
            any("Ниша банка хештегов" in warning for warning in facts.warnings)
        )


if __name__ == "__main__":
    unittest.main()

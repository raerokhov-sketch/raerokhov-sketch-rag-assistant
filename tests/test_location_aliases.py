"""Резолвер названий точек: коды берутся из политики, подписи — из данных."""

import tempfile
import unittest
from pathlib import Path

from rag_assistant.knowledge.location_aliases import (
    extend_with_rows,
    load_location_index,
)

COMMON_POLICY = """\
schema_version: 1
locations:
  X1: {niche: test, names: ["Тестоград", "Тестоград-центр"]}
  X2: {niche: test, names: ["Тестополь"]}
default_platform: telegram
platforms:
  telegram: {min_chars: 10, max_chars: 1000}
"""


class LocationIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.policy_dir = Path(self._temporary.name)
        (self.policy_dir / "quality_gate.yaml").write_text(
            COMMON_POLICY, encoding="utf-8"
        )

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_codes_and_names_come_from_policy(self) -> None:
        index = load_location_index(self.policy_dir)

        self.assertEqual(index.labels["X1"], "Тестоград")
        self.assertEqual(index.resolve("Тестоград, Тестополь"), (["X1", "X2"], []))

    def test_full_name_alias_is_resolved(self) -> None:
        index = load_location_index(self.policy_dir)

        self.assertEqual(index.resolve("Тестоград-центр"), (["X1"], []))

    def test_unknown_location_is_reported(self) -> None:
        index = load_location_index(self.policy_dir)

        codes, unknown = index.resolve("Тестоград; Неизвестноград")

        self.assertEqual(codes, ["X1"])
        self.assertEqual(unknown, ["Неизвестноград"])

    def test_value_without_separator_finds_both_locations(self) -> None:
        index = load_location_index(self.policy_dir)

        self.assertEqual(index.resolve("Тестоград и Тестополь"), (["X1", "X2"], []))

    def test_profile_rows_add_synonyms_and_labels(self) -> None:
        index = extend_with_rows(
            load_location_index(self.policy_dir),
            [
                {
                    "location_id": "X2",
                    "Название": "Тестополь — север",
                    "Синонимы": "Северный тестополь",
                }
            ],
        )

        self.assertEqual(index.labels["X2"], "Тестополь — север")
        self.assertEqual(index.resolve("Северный тестополь"), (["X2"], []))

    def test_missing_policy_returns_warning_without_failure(self) -> None:
        with tempfile.TemporaryDirectory() as empty_directory:
            index = load_location_index(Path(empty_directory))

        self.assertEqual(dict(index.aliases), {})
        self.assertTrue(index.warnings)
        self.assertEqual(index.resolve("Тестоград"), ([], ["Тестоград"]))


if __name__ == "__main__":
    unittest.main()

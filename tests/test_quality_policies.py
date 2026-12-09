import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from rag_assistant.content.policies import (
    DEFAULT_POLICY_DIR,
    clear_policy_cache,
    load_content_policy,
    load_platform_rule,
    niche_for_location,
)
from rag_assistant.content.quality_models import PolicyError


class PolicyLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_policy_cache()

    def tearDown(self) -> None:
        clear_policy_cache()

    def test_beauty_policy_loaded_from_yaml(self) -> None:
        policy = load_content_policy("beauty")

        self.assertEqual(policy.niche, "beauty")
        self.assertIn("лечит", policy.forbidden_claims)
        self.assertEqual(policy.max_claims_without_source, 0)
        self.assertFalse(policy.require_claims)
        self.assertEqual(len(policy.version), 12)
        self.assertIn("beauty.yaml", policy.source_paths)

    def test_drinks_policy_requires_18_plus(self) -> None:
        policy = load_content_policy("drinks")

        self.assertEqual(policy.required_disclaimers, ("18+",))
        self.assertTrue(policy.alcohol_requires_age_marker)
        self.assertTrue(policy.require_claims)

    def test_niche_mapping_for_locations(self) -> None:
        self.assertEqual(niche_for_location("TK"), "beauty")
        self.assertEqual(niche_for_location("ZH_L"), "drinks")
        self.assertEqual(niche_for_location("ZH_S"), "drinks")
        self.assertEqual(niche_for_location("Жидкий хлеб — Скрипово"), "drinks")

    def test_platform_rule_loaded_from_yaml(self) -> None:
        policy = load_content_policy("beauty")
        rule = load_platform_rule(policy, "Telegram")

        self.assertEqual(rule.name, "telegram")
        self.assertEqual(rule.min_chars, 200)
        self.assertEqual(rule.max_chars, 3500)
        self.assertEqual(rule.min_hashtags, 3)

    def test_policy_version_changes_with_content(self) -> None:
        original = load_content_policy("beauty")
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            for name in ("quality_gate.yaml", "beauty.yaml", "drinks.yaml"):
                shutil.copy(DEFAULT_POLICY_DIR / name, directory / name)
            path = directory / "beauty.yaml"
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            data["max_claims_without_source"] = 5
            path.write_text(
                yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
            clear_policy_cache()
            changed = load_content_policy("beauty", policy_dir=directory)

        self.assertNotEqual(original.version, changed.version)
        self.assertEqual(changed.max_claims_without_source, 5)

    def test_missing_policy_file_raises_policy_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            with self.assertRaises(PolicyError):
                load_content_policy("beauty", policy_dir=Path(temporary_directory))


if __name__ == "__main__":
    unittest.main()

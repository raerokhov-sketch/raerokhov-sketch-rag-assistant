import shutil
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path

import yaml
from quality_fixtures import facts_tk, facts_zh

from rag_assistant.content.claims import collect_fact_references, extract_claims
from rag_assistant.content.policies import (
    DEFAULT_POLICY_DIR,
    clear_policy_cache,
    load_content_policy,
)
from rag_assistant.content.quality_gate import check_facts
from rag_assistant.content.quality_models import PolicyError


class ClaimExtractionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.beauty = load_content_policy("beauty")
        self.drinks = load_content_policy("drinks")

    def test_extracts_and_confirms_price_from_facts(self) -> None:
        claims = extract_claims("Женская стрижка — 950 ₽.", facts_tk(), self.beauty)

        prices = [claim for claim in claims if claim.claim_type == "price"]
        self.assertEqual(len(prices), 1)
        self.assertTrue(prices[0].confirmed)
        self.assertEqual(prices[0].value, "950")
        self.assertIn("price:TK:Женская стрижка=950", prices[0].evidence or "")

    def test_unknown_price_is_unconfirmed(self) -> None:
        claims = extract_claims(
            "Женская стрижка — 999 ₽.", facts_tk(), self.beauty
        )

        prices = [claim for claim in claims if claim.claim_type == "price"]
        self.assertTrue(prices)
        self.assertFalse(prices[0].confirmed)

    def test_promotion_without_facts_is_unconfirmed(self) -> None:
        claims = extract_claims("Скидка 20% на всё.", facts_zh(), self.drinks)

        promotions = [claim for claim in claims if claim.claim_type == "promotion"]
        self.assertTrue(promotions)
        self.assertTrue(all(not claim.confirmed for claim in promotions))

    def test_service_marker_without_entity_is_unconfirmed(self) -> None:
        facts = facts_tk()
        empty_services = type(facts)(
            location_id=facts.location_id,
            profile=facts.profile,
            services=(),
            products=facts.products,
            promotions=facts.promotions,
            topics=facts.topics,
            cta=facts.cta,
            hashtags=facts.hashtags,
            season_note=facts.season_note,
        )
        claims = extract_claims("Пилинг для лица.", empty_services, self.beauty)

        services = [claim for claim in claims if claim.claim_type == "service"]
        self.assertTrue(services)
        self.assertFalse(services[0].confirmed)

    def test_address_and_hours_are_confirmed_from_profile(self) -> None:
        claims = extract_claims(
            "Приходите на ул. Менжинского, 27: работаем с 10:00 до 22:00.",
            facts_tk(),
            self.beauty,
        )

        address = [claim for claim in claims if claim.claim_type == "address"]
        hours = [claim for claim in claims if claim.claim_type == "hours"]
        self.assertTrue(address and address[0].confirmed)
        self.assertTrue(hours and hours[0].confirmed)

    def test_availability_claim_uses_configured_severity(self) -> None:
        claims = extract_claims(
            "IPA Starovar в наличии.", facts_zh(), self.drinks
        )
        issues = check_facts(claims, facts_zh(), self.drinks)

        availability = [
            issue for issue in issues if issue.evidence and "наличии" in issue.evidence
        ]
        self.assertTrue(availability)
        self.assertEqual(availability[0].severity, "warning")

    def test_no_claims_returns_empty_list(self) -> None:
        self.assertEqual(extract_claims("Добро пожаловать.", facts_tk(), self.beauty), [])

    def test_date_range_is_not_hours(self) -> None:
        claims = extract_claims(
            "Период: 01.12–05.12. Ждём вас в гости.", facts_tk(), self.beauty
        )

        self.assertFalse([c for c in claims if c.claim_type == "hours"])

    def test_address_regex_ignores_ordinary_words(self) -> None:
        claims = extract_claims(
            "Мы рядом, наш дом, до дома, и т.д., работаем с душой.",
            facts_tk(),
            self.beauty,
        )

        self.assertFalse([c for c in claims if c.claim_type == "address"])

    def test_address_regex_matches_street_and_house(self) -> None:
        claims = extract_claims(
            "Приходите на ул. Менжинского, 27.", facts_tk(), self.beauty
        )

        addresses = [c for c in claims if c.claim_type == "address"]
        self.assertTrue(addresses)
        self.assertTrue(addresses[0].confirmed)

    def test_hours_regex_matches_colon_and_context(self) -> None:
        colon = extract_claims(
            "Работаем 10:00–22:00.", facts_tk(), self.beauty
        )
        context = extract_claims(
            "Работаем с 10 до 22.", facts_tk(), self.beauty
        )

        self.assertTrue(
            [c for c in colon if c.claim_type == "hours" and c.confirmed]
        )
        self.assertTrue(
            [c for c in context if c.claim_type == "hours" and c.confirmed]
        )

    def test_percent_mismatch_is_unconfirmed(self) -> None:
        claims = extract_claims(
            "Скидка 50% на Первый визит.", facts_tk(), self.beauty
        )

        promotions = [c for c in claims if c.claim_type == "promotion"]
        self.assertTrue(promotions)
        self.assertFalse(promotions[0].confirmed)

    def _promo_facts(self):
        return replace(
            facts_zh(),
            promotions=(
                {
                    "entity_name": "Креветки от 5 кг — скидка 15%",
                    "promo_available": True,
                    "valid_until": "2026-12-15",
                    "conditions": "Скидка 15%",
                    "restrictions": (
                        "При покупке 5 кг и более креветок Магадан или "
                        "Креветка северная — скидка 15%"
                    ),
                },
            ),
        )

    def test_promotion_claim_is_confirmed_by_actual_row(self) -> None:
        claims = extract_claims(
            "Акция «Креветки от 5 кг — скидка 15%»: скидка 15% до 15.12.2026.",
            self._promo_facts(),
            self.drinks,
            post_date=date(2026, 12, 1),
        )

        promotions = [c for c in claims if c.claim_type == "promotion"]
        self.assertTrue(promotions)
        self.assertTrue(all(claim.confirmed for claim in promotions))

    def test_promotion_claim_with_other_percent_is_unconfirmed(self) -> None:
        claims = extract_claims(
            "Акция «Креветки от 5 кг — скидка 15%»: скидка 20% до 15.12.2026.",
            self._promo_facts(),
            self.drinks,
            post_date=date(2026, 12, 1),
        )

        promotions = [c for c in claims if c.claim_type == "promotion"]
        self.assertTrue(promotions)
        self.assertTrue(any(not claim.confirmed for claim in promotions))

    def test_promotion_claim_after_valid_until_is_unconfirmed(self) -> None:
        claims = extract_claims(
            "Акция «Креветки от 5 кг — скидка 15%»: скидка 15% до 20.12.2026.",
            self._promo_facts(),
            self.drinks,
            post_date=date(2026, 12, 1),
        )

        promotions = [c for c in claims if c.claim_type == "promotion"]
        self.assertTrue(promotions)
        self.assertTrue(any(not claim.confirmed for claim in promotions))

    def test_expired_promotion_is_not_a_source(self) -> None:
        claims = extract_claims(
            "Акция «Креветки от 5 кг — скидка 15%»: скидка 15%.",
            self._promo_facts(),
            self.drinks,
            post_date=date(2026, 12, 20),
        )

        promotions = [c for c in claims if c.claim_type == "promotion"]
        self.assertTrue(promotions)
        self.assertTrue(all(not claim.confirmed for claim in promotions))

    def test_collect_fact_references_is_deduplicated(self) -> None:
        references = collect_fact_references(facts_tk(), "Telegram")

        self.assertIn("profile:TK:address", references)
        self.assertIn("price:TK:Женская стрижка=950", references)
        self.assertEqual(len(references), len(set(references)))


class PolicyRegexTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_policy_cache()

    def tearDown(self) -> None:
        clear_policy_cache()

    def _copy_policies(self, directory: Path) -> Path:
        for name in ("quality_gate.yaml", "beauty.yaml", "drinks.yaml"):
            shutil.copy(DEFAULT_POLICY_DIR / name, directory / name)
        return directory

    def _edit(self, path: Path, mutator) -> None:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        mutator(data)
        path.write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    def test_invalid_claim_regex_raises_policy_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = self._copy_policies(Path(temporary_directory))
            self._edit(
                directory / "quality_gate.yaml",
                lambda data: data["claim_regex"].__setitem__("hours", ["[("]),
            )
            clear_policy_cache()
            with self.assertRaises(PolicyError):
                load_content_policy("beauty", policy_dir=directory)

    def test_address_regex_is_config_driven(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = self._copy_policies(Path(temporary_directory))
            self._edit(
                directory / "quality_gate.yaml",
                lambda data: data["claim_regex"]["address"].append(
                    r"(?i)\bТестовая\s+\d+"
                ),
            )
            clear_policy_cache()
            policy = load_content_policy("beauty", policy_dir=directory)
            claims = extract_claims("Тестовая 5.", facts_tk(), policy)

        self.assertTrue([c for c in claims if c.claim_type == "address"])


if __name__ == "__main__":
    unittest.main()

import shutil
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path

import yaml
from quality_fixtures import (
    PLAN_TK,
    PLAN_ZH,
    TODAY,
    TK_TEXT,
    ZH_TEXT,
    facts_tk,
    facts_zh,
    failing_judge,
    good_judge,
    plan_row,
    strict_judge,
    valid_post_tk,
    valid_post_zh,
)

from rag_assistant.content.policies import (
    DEFAULT_POLICY_DIR,
    clear_policy_cache,
    load_content_policy,
)
from rag_assistant.content.quality_gate import (
    check_duplicate_recent,
    validate_post_draft,
)


def _codes(report, severity: str | None = None) -> list[str]:
    return [
        issue.code
        for issue in report.issues
        if severity is None or issue.severity == severity
    ]


class QualityGateLayerTests(unittest.TestCase):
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

    def test_valid_post_is_approved(self) -> None:
        report = validate_post_draft(
            valid_post_tk(),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertTrue(report.is_valid)
        self.assertEqual(report.decision, "approve")
        self.assertGreaterEqual(report.score, 85)
        self.assertEqual(report.errors(), [])
        self.assertTrue(report.facts_used)
        self.assertTrue(report.human_review_required)

    def test_price_not_in_facts_is_error(self) -> None:
        draft = valid_post_tk(text=TK_TEXT + " Женская стрижка стоит 999 ₽.")
        report = validate_post_draft(
            draft,
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertEqual(report.decision, "rejected")
        self.assertIn("unconfirmed_claim", _codes(report, "error"))

    def test_promotion_without_confirmation_is_error(self) -> None:
        draft = valid_post_tk(text=TK_TEXT + " Скидка 20% на всё.")
        report = validate_post_draft(
            draft,
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertEqual(report.decision, "rejected")
        self.assertTrue(
            any(
                issue.code == "unconfirmed_claim" and "promotion" in issue.message
                for issue in report.errors()
            )
        )

    def test_policy_quote_does_not_warn_about_unknown_entity(self) -> None:
        report = validate_post_draft(
            valid_post_zh(
                text=ZH_TEXT.replace("18+", "").strip()
                + " «Приходите к нам!»",
            ),
            plan_row=plan_row(PLAN_ZH),
            facts=facts_zh(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertNotIn("unknown_entity", _codes(report))

    def test_product_name_typo_is_warning(self) -> None:
        facts = replace(
            facts_zh(),
            products=(
                *facts_zh().products,
                {
                    "entity_name": "Брют Василеостровская 0,5",
                    "price_value": 400,
                    "unit": "шт.",
                    "category": "розлив",
                },
            ),
        )
        report = validate_post_draft(
            valid_post_zh(
                text=ZH_TEXT + " Попробуйте «Брут Василеостровская».",
            ),
            plan_row=plan_row(PLAN_ZH),
            facts=facts,
            judge=good_judge,
            today=TODAY,
        )

        unknown = [
            issue for issue in report.issues if issue.code == "unknown_entity"
        ]
        self.assertEqual(len(unknown), 1)
        self.assertEqual(unknown[0].severity, "warning")
        self.assertIn("Брут Василеостровская", unknown[0].evidence or "")

    def test_promotion_row_confirms_post_claims(self) -> None:
        promo_text = (
            "Акция «Креветки от 5 кг — скидка 15%»: при покупке 5 кг и более "
            "креветок Магадан или Креветка северная — скидка 15% до 15.12.2026. "
            "18+. Наличие уточняйте перед поездкой. "
        ) * 3
        report = validate_post_draft(
            valid_post_zh(text=promo_text),
            plan_row=plan_row(PLAN_ZH),
            facts=self._promo_facts(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertNotIn("unconfirmed_claim", _codes(report))

    def test_promotion_row_rejects_other_percent(self) -> None:
        promo_text = (
            "Акция «Креветки от 5 кг — скидка 15%»: скидка 20% "
            "до 15.12.2026. 18+. Наличие уточняйте перед поездкой. "
        ) * 3
        report = validate_post_draft(
            valid_post_zh(text=promo_text),
            plan_row=plan_row(PLAN_ZH),
            facts=self._promo_facts(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertIn("unconfirmed_claim", _codes(report, "error"))
        self.assertEqual(report.decision, "rejected")

    def test_promotion_row_rejects_late_date(self) -> None:
        promo_text = (
            "Акция «Креветки от 5 кг — скидка 15%»: скидка 15% "
            "до 20.12.2026. 18+. Наличие уточняйте перед поездкой. "
        ) * 3
        report = validate_post_draft(
            valid_post_zh(text=promo_text),
            plan_row=plan_row(PLAN_ZH),
            facts=self._promo_facts(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertIn("unconfirmed_claim", _codes(report, "error"))
        self.assertEqual(report.decision, "rejected")

    def test_medical_claim_for_beauty_is_error(self) -> None:
        draft = valid_post_tk(text=TK_TEXT + " Процедура лечит.")
        report = validate_post_draft(
            draft,
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertEqual(report.decision, "rejected")
        self.assertIn("forbidden_claim", _codes(report, "error"))

    def test_drinks_without_18_plus_is_error(self) -> None:
        draft = valid_post_zh(text=ZH_TEXT.replace("18+", "").strip())
        report = validate_post_draft(
            draft,
            plan_row=plan_row(PLAN_ZH),
            facts=facts_zh(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertEqual(report.decision, "rejected")
        self.assertIn("missing_disclaimer", _codes(report, "error"))

    def test_empty_cta_is_error(self) -> None:
        report = validate_post_draft(
            valid_post_tk(cta=""),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertEqual(report.decision, "rejected")
        self.assertIn("cta_missing", _codes(report, "error"))

    def test_empty_hashtags_is_warning(self) -> None:
        report = validate_post_draft(
            valid_post_tk(hashtags=""),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertIn("hashtags_empty", _codes(report, "warning"))
        self.assertEqual(report.decision, "approve")

    def test_past_date_is_warning(self) -> None:
        report = validate_post_draft(
            valid_post_tk(date="2026-11-30"),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertIn("date_in_past", _codes(report, "warning"))
        self.assertNotEqual(report.decision, "rejected")

    def test_past_date_forces_needs_revision(self) -> None:
        report = validate_post_draft(
            valid_post_tk(date="2026-12-05"),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=date(2026, 12, 6),
        )

        self.assertIn("date_in_past", _codes(report, "warning"))
        self.assertEqual(report.decision, "needs_revision")

    def test_location_mismatch_is_error(self) -> None:
        report = validate_post_draft(
            valid_post_tk(),
            plan_row=plan_row(PLAN_ZH),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertEqual(report.decision, "rejected")
        self.assertIn("location_mismatch", _codes(report, "error"))

    def test_duplicate_recent_topic_forces_needs_revision(self) -> None:
        recent = [
            {
                "publication_id": "pub-old",
                "date": "2026-12-01",
                "location_id": "TK",
                "topic": "Зимний уход за волосами",
                "title": "Зимний уход за волосами",
                "cta": "Запишитесь через онлайн-запись салона.",
            }
        ]
        report = validate_post_draft(
            valid_post_tk(),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
            recent_publications=recent,
        )

        self.assertIn("duplicate_recent", _codes(report, "warning"))
        self.assertEqual(report.decision, "needs_revision")

    def test_duplicate_recent_other_location_is_ignored(self) -> None:
        recent = [
            {
                "publication_id": "pub-old",
                "date": "2026-12-01",
                "location_id": "ZH_L",
                "topic": "Зимний уход за волосами",
                "title": "Зимний уход за волосами",
                "cta": "Запишитесь через онлайн-запись салона.",
            }
        ]
        report = validate_post_draft(
            valid_post_tk(),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
            recent_publications=recent,
        )

        self.assertNotIn("duplicate_recent", _codes(report))

    def test_duplicate_recent_ignores_shared_cta(self) -> None:
        recent = [
            {
                "publication_id": "pub-old",
                "date": "2026-12-01",
                "location_id": "TK",
                "topic": "Подготовка к визиту",
                "title": "Как выбрать формат визита",
                "text": (
                    "Перед визитом стоит определить желаемый результат. "
                    "Администратор поможет выбрать мастера и время. "
                    "Расскажите о своих ожиданиях заранее."
                ),
                "cta": "Запишитесь через онлайн-запись салона.",
            }
        ]
        report = validate_post_draft(
            valid_post_tk(),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
            recent_publications=recent,
        )

        self.assertNotIn("duplicate_recent", _codes(report))
        self.assertEqual(report.decision, "approve")

    def test_duplicate_recent_detects_same_text_with_other_cta(self) -> None:
        recent = [
            {
                "publication_id": "pub-old",
                "date": "2026-12-01",
                "location_id": "TK",
                "topic": "Подготовка к визиту",
                "title": "Как выбрать формат визита",
                "text": TK_TEXT,
                "cta": "Заходите в салон.",
            }
        ]
        report = validate_post_draft(
            valid_post_tk(),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
            recent_publications=recent,
        )

        self.assertIn("duplicate_recent", _codes(report, "warning"))

    def test_duplicate_recent_ignores_boilerplate_only_text(self) -> None:
        policy = load_content_policy("beauty", policy_dir=DEFAULT_POLICY_DIR)
        recent = [
            {
                "publication_id": "pub-old",
                "date": "2026-12-01",
                "location_id": "TK",
                "title": "Другая тема",
                "text": "Наличие уточняйте перед поездкой. 18+",
                "cta": "Запишитесь через онлайн-запись салона.",
            }
        ]

        issues = check_duplicate_recent(
            valid_post_tk(text="Наличие уточняйте перед поездкой. 18+"),
            recent,
            policy,
        )

        self.assertEqual(issues, [])

    def test_caps_in_known_product_name_is_not_tone_excess(self) -> None:
        facts = replace(
            facts_zh(),
            products=(
                *facts_zh().products,
                {
                    "entity_name": "ГОРНЫЙ ВЕТЕР ИПА",
                    "price_value": 400,
                    "unit": "л.",
                    "category": "розлив",
                },
            ),
        )
        report = validate_post_draft(
            valid_post_zh(
                text=ZH_TEXT + " Пиво «ГОРНЫЙ ВЕТЕР ИПА» стоит 400 ₽."
            ),
            plan_row=plan_row(PLAN_ZH),
            facts=facts,
            judge=good_judge,
            today=TODAY,
        )

        self.assertNotIn("tone_excess", _codes(report))

    def test_caps_unknown_word_is_tone_excess(self) -> None:
        report = validate_post_draft(
            valid_post_tk(text=TK_TEXT + " СРОЧНО приходите в салон."),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertIn("tone_excess", _codes(report, "warning"))

    def test_require_claims_true_without_claims_is_error(self) -> None:
        text = (
            "Дружелюбный магазин ждёт вас каждый день. Заходите за покупками "
            "и выбирайте настроение. Мы рядом, всегда рады помочь с выбором. "
            "Приходите в гости и делитесь впечатлениями. 18+. Наличие "
            "уточняйте перед поездкой."
        )
        report = validate_post_draft(
            valid_post_zh(text=text, topic="Визит в магазин", title="Визит в магазин"),
            plan_row=plan_row(PLAN_ZH),
            facts=facts_zh(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertEqual(report.decision, "rejected")
        self.assertIn("no_claims_required", _codes(report, "error"))

    def test_require_claims_false_without_claims_is_info(self) -> None:
        report = validate_post_draft(
            valid_post_tk(topic="Визит в салон", title="Визит в салон"),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        info = [issue for issue in report.issues if issue.code == "no_claims"]
        self.assertTrue(info)
        self.assertIn("Фактчекинг не применялся", info[0].message)
        self.assertEqual(report.decision, "approve")


class JudgeAndConfigTests(unittest.TestCase):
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

    def test_judge_returns_score_and_reasons(self) -> None:
        report = validate_post_draft(
            valid_post_tk(),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertIsNotNone(report.judge)
        self.assertEqual(report.judge.score, 90)
        self.assertEqual(report.judge.reasons, ("Тон спокойный",))
        self.assertFalse(report.judge.failed)

    def test_judge_failure_uses_fallback(self) -> None:
        report = validate_post_draft(
            valid_post_tk(),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=failing_judge,
            today=TODAY,
        )

        self.assertIsNotNone(report.judge)
        self.assertTrue(report.judge.failed)
        self.assertEqual(report.judge.score, 70)
        self.assertIn("judge_failed", _codes(report, "warning"))

    def test_judge_cannot_approve_rejected_post(self) -> None:
        draft = valid_post_tk(text=TK_TEXT + " Женская стрижка стоит 999 ₽.")
        report = validate_post_draft(
            draft,
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=good_judge,
            today=TODAY,
        )

        self.assertEqual(report.decision, "rejected")

    def test_judge_cannot_reject_valid_post(self) -> None:
        report = validate_post_draft(
            valid_post_tk(),
            plan_row=plan_row(PLAN_TK),
            facts=facts_tk(),
            judge=strict_judge,
            today=TODAY,
        )

        self.assertEqual(report.errors(), [])
        self.assertEqual(report.decision, "needs_revision")
        self.assertNotEqual(report.decision, "rejected")
        self.assertEqual(report.judge.score, 0)

    def test_policy_severity_is_config_driven(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = self._copy_policies(Path(temporary_directory))
            self._edit(
                directory / "quality_gate.yaml",
                lambda data: data["claim_severity"].__setitem__("price", "warning"),
            )
            clear_policy_cache()
            draft = valid_post_tk(text=TK_TEXT + " Женская стрижка стоит 999 ₽.")
            report = validate_post_draft(
                draft,
                plan_row=plan_row(PLAN_TK),
                facts=facts_tk(),
                today=TODAY,
                policy_dir=directory,
                with_judge=False,
            )

        price_issues = [
            issue
            for issue in report.issues
            if issue.code == "unconfirmed_claim" and "price" in issue.message
        ]
        self.assertTrue(price_issues)
        self.assertEqual(price_issues[0].severity, "warning")
        self.assertNotEqual(report.decision, "rejected")

    def test_fact_severity_is_config_driven(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = self._copy_policies(Path(temporary_directory))
            self._edit(
                directory / "quality_gate.yaml",
                lambda data: data["fact_severities"].__setitem__(
                    "forbidden_phrase", "warning"
                ),
            )
            clear_policy_cache()
            draft = valid_post_tk(text=TK_TEXT + " Это лучший выбор.")
            report = validate_post_draft(
                draft,
                plan_row=plan_row(PLAN_TK),
                facts=facts_tk(),
                today=TODAY,
                policy_dir=directory,
                with_judge=False,
            )

        phrase_issues = [
            issue for issue in report.issues if issue.code == "forbidden_phrase"
        ]
        self.assertTrue(phrase_issues)
        self.assertEqual(phrase_issues[0].severity, "warning")
        self.assertNotEqual(report.decision, "rejected")


class SupplyAndClaimsTests(unittest.TestCase):
    def test_supply_check_is_enabled_only_by_flag(self) -> None:
        draft = valid_post_zh(
            text=(
                "Свежие веники уже в продаже. "
                + ZH_TEXT.replace("Наличие уточняйте перед поездкой.", "")
            ),
            cta="Заходите в гости",
        )

        required = validate_post_draft(
            draft,
            plan_row=plan_row(PLAN_ZH),
            facts=facts_zh(),
            today=TODAY,
            with_judge=False,
            require_supply_note=True,
        )
        self.assertIn("unverified_availability", _codes(required, "error"))
        self.assertIn(
            "missing_availability_disclaimer", _codes(required, "error")
        )

        optional = validate_post_draft(
            draft,
            plan_row=plan_row(PLAN_ZH),
            facts=facts_zh(),
            today=TODAY,
            with_judge=False,
            require_supply_note=False,
        )
        self.assertNotIn("unverified_availability", _codes(optional))
        self.assertNotIn(
            "missing_availability_disclaimer", _codes(optional)
        )

    def test_supply_topic_with_neutral_phrase_has_no_phrase_issue(self) -> None:
        report = validate_post_draft(
            valid_post_zh(text=ZH_TEXT + " Свежие веники."),
            plan_row=plan_row(PLAN_ZH),
            facts=facts_zh(),
            today=TODAY,
            with_judge=False,
            require_supply_note=True,
        )

        self.assertIn("unverified_availability", _codes(report, "error"))
        self.assertNotIn(
            "missing_availability_disclaimer", _codes(report)
        )

    def test_no_claims_required_is_warning_for_idea(self) -> None:
        neutral = (
            "Спокойный текст без цен, адресов и часов. "
            + "Рассказываем о поводе зайти и выбрать формат. " * 6
            + "18+"
        )
        report = validate_post_draft(
            valid_post_zh(
                title="Зимний повод", topic="Зимний повод", text=neutral
            ),
            plan_row=plan_row(PLAN_ZH),
            facts=facts_zh(),
            today=TODAY,
            with_judge=False,
            no_claims_as_warning=True,
        )

        severities = {
            issue.severity
            for issue in report.issues
            if issue.code == "no_claims_required"
        }
        self.assertEqual(severities, {"warning"})


if __name__ == "__main__":
    unittest.main()

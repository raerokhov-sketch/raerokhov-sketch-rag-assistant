import json
import unittest
from datetime import date
from pathlib import Path

import yaml
from quality_fixtures import (
    PLAN_TK,
    PLAN_ZH,
    facts_tk,
    facts_zh,
    plan_row,
    valid_post_tk,
    valid_post_zh,
)

from rag_assistant.content.quality_gate import validate_post_draft

FIXTURES = Path(__file__).parent / "fixtures" / "quality_gate_cases.yaml"
BASE_POSTS = {"tk": valid_post_tk, "zh": valid_post_zh}
FACTS = {"tk": facts_tk, "zh": facts_zh}
PLANS = {"tk": PLAN_TK, "zh": PLAN_ZH}
DECISIONS = {"approve", "needs_revision", "rejected"}


def load_cases() -> tuple[dict, list[dict]]:
    data = yaml.safe_load(FIXTURES.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise AssertionError("quality_gate_cases.yaml должен содержать cases")
    return data.get("defaults", {}), data["cases"]


def _judge(spec: dict | None):
    if spec is None:
        return None
    score = float(spec.get("score", 90))
    reasons = list(spec.get("reasons", []))

    def call(system: str, user: str, temperature: float) -> str:
        return json.dumps({"score": score, "reasons": reasons}, ensure_ascii=False)

    return call


def _build(case: dict, defaults: dict):
    base = case["base"]
    draft = BASE_POSTS[base](**case.get("draft", {}))
    facts = FACTS[case.get("facts", base)]()
    plan = PLANS[case.get("plan", base)]
    judge = _judge(case.get("judge", defaults.get("judge")))
    today = date.fromisoformat(case.get("today", defaults["today"]))
    return draft, facts, plan_row(plan), judge, today


class GoldenQualityGateTests(unittest.TestCase):
    def test_cases_schema(self) -> None:
        _defaults, cases = load_cases()
        ids = [case["id"] for case in cases]
        self.assertEqual(len(ids), len(set(ids)))
        for case in cases:
            self.assertIn(case["base"], BASE_POSTS)
            self.assertIn(case["expected"]["decision"], DECISIONS)

    def test_golden_cases(self) -> None:
        defaults, cases = load_cases()
        metrics = {
            "cases": 0,
            "decision_mismatch": 0,
            "false_positives": 0,
            "misses": 0,
            "severity_mismatch": 0,
            "claim_false_positives": 0,
            "claim_misses": 0,
        }
        failures: list[str] = []

        for case in cases:
            case_id = case["id"]
            draft, facts, plan, judge, today = _build(case, defaults)
            report = validate_post_draft(
                draft,
                plan_row=plan,
                facts=facts,
                judge=judge,
                today=today,
                with_judge=judge is not None,
            )
            expected = case["expected"]
            allowed_extra = set(defaults.get("allowed_extra_codes", ()))
            allowed_extra.update(case.get("allowed_extra_codes", ()))

            actual_all = {issue.code for issue in report.issues}
            actual_signal = {
                issue.code
                for issue in report.issues
                if issue.severity in {"error", "warning"}
            }
            expected_codes = set(expected.get("issue_codes", ()))

            missing = expected_codes - actual_all
            unexpected = actual_signal - expected_codes - allowed_extra

            severity_problems: list[str] = []
            for code, wanted in expected.get("severities", {}).items():
                actual = {
                    issue.severity
                    for issue in report.issues
                    if issue.code == code
                }
                if wanted not in actual:
                    severity_problems.append(
                        f"{code}: ожидалось {wanted}, получено {sorted(actual)}"
                    )

            claim_types = {claim.claim_type for claim in report.claim_checks}
            forbidden_claims = set(expected.get("forbid_claim_types", ()))
            expected_claim_types = set(expected.get("expect_claim_types", ()))
            claim_false = forbidden_claims & claim_types
            claim_missing = expected_claim_types - claim_types

            if report.decision != expected["decision"]:
                metrics["decision_mismatch"] += 1
                failures.append(
                    f"{case_id}: decision {report.decision}, "
                    f"ожидалось {expected['decision']}"
                )
            if missing:
                metrics["misses"] += 1
                failures.append(f"{case_id}: промахи по кодам {sorted(missing)}")
            if unexpected:
                metrics["false_positives"] += 1
                failures.append(
                    f"{case_id}: ложные срабатывания {sorted(unexpected)}"
                )
            if severity_problems:
                metrics["severity_mismatch"] += 1
                failures.append(
                    f"{case_id}: severity — " + "; ".join(severity_problems)
                )
            if claim_false:
                metrics["claim_false_positives"] += 1
                failures.append(
                    f"{case_id}: лишние claims {sorted(claim_false)}"
                )
            if claim_missing:
                metrics["claim_misses"] += 1
                failures.append(
                    f"{case_id}: не найдены claims {sorted(claim_missing)}"
                )
            metrics["cases"] += 1

        print(
            f"Golden cases: {metrics['cases']} | "
            f"decision mismatch: {metrics['decision_mismatch']} | "
            f"false positives: {metrics['false_positives']} | "
            f"misses: {metrics['misses']} | "
            f"claim FP: {metrics['claim_false_positives']} | "
            f"claim misses: {metrics['claim_misses']}"
        )
        self.assertEqual(
            failures,
            [],
            "Golden cases failed:\n" + "\n".join(failures),
        )


if __name__ == "__main__":
    unittest.main()

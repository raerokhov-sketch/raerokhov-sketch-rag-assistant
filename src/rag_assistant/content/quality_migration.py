"""Dry-run миграции существующих черновиков через Content Quality Gate."""

import json
import os
from collections import Counter
from collections.abc import Callable
from datetime import date
from pathlib import Path

from ..config import PROJECT_ROOT
from .drafts import POST_DRAFTS_DIR, PostDraft, load_post_draft, utc_now
from .facts import Facts, collect_facts
from .post_pipeline import find_plan_row
from .policies import DEFAULT_POLICY_DIR
from .quality_gate import validate_post_draft
from .quality_judge import ChatCallable
from .quality_models import PolicyError
from .quality_reports import VALIDATION_REPORTS_DIR, save_validation_report
from .sheet_writer import DEFAULT_WORKBOOK_PATH

MIGRATION_REPORT_PATH = Path(
    os.getenv(
        "MIGRATION_REPORT_PATH",
        str(PROJECT_ROOT / "output" / "migration_report.json"),
    )
)
DECISIONS = ("approve", "needs_revision", "rejected")


def _base_result(path: Path, draft: PostDraft) -> dict[str, object]:
    return {
        "file": path.as_posix(),
        "publication_id": draft.publication_id,
        "plan_id": draft.plan_id,
        "location_id": draft.location_id,
        "topic": draft.topic,
        "legacy_skip": False,
        "skip_reason": "",
        "decision": None,
        "is_valid": False,
        "score": None,
        "policy_version": "",
        "niche": "",
        "claims_checked": 0,
        "claims_confirmed": 0,
        "warnings_count": 0,
        "errors": [],
        "report_path": "",
    }


def _skip_result(path: Path, reason: str) -> dict[str, object]:
    return {
        "file": path.as_posix(),
        "publication_id": "",
        "plan_id": "",
        "location_id": "",
        "topic": "",
        "legacy_skip": True,
        "skip_reason": reason,
        "decision": None,
        "is_valid": False,
        "score": None,
        "policy_version": "",
        "niche": "",
        "claims_checked": 0,
        "claims_confirmed": 0,
        "warnings_count": 0,
        "errors": [],
        "report_path": "",
    }


def migrate_post_drafts(
    *,
    drafts_dir: Path = POST_DRAFTS_DIR,
    output_path: Path = MIGRATION_REPORT_PATH,
    policy_dir: Path = DEFAULT_POLICY_DIR,
    workbook_path: Path = DEFAULT_WORKBOOK_PATH,
    facts_provider: Callable[[PostDraft], Facts] | None = None,
    judge: ChatCallable | None = None,
    today: date | None = None,
    report_dir: Path = VALIDATION_REPORTS_DIR,
) -> dict[str, object]:
    """Dry-run: проверяет все черновики и пишет migration_report.json."""
    drafts_dir = Path(drafts_dir)
    if not drafts_dir.is_dir():
        raise FileNotFoundError(f"Папка с черновиками не найдена: {drafts_dir}")

    results: list[dict[str, object]] = []
    counts: Counter[str] = Counter({decision: 0 for decision in DECISIONS})
    skipped = 0

    for path in sorted(drafts_dir.glob("*.json")):
        try:
            draft = load_post_draft(path)
        except Exception as exc:
            results.append(_skip_result(path, f"unreadable_draft: {exc}"))
            skipped += 1
            continue

        entry = _base_result(path, draft)
        plan_row: dict[str, str] | None = None
        if draft.plan_id:
            try:
                plan_row = find_plan_row(
                    Path(workbook_path),
                    plan_id=draft.plan_id,
                    date=draft.date,
                    topic=draft.topic,
                )
            except Exception:
                plan_row = None
            if plan_row is None:
                entry.update(legacy_skip=True, skip_reason="plan_row_missing")
                results.append(entry)
                skipped += 1
                continue

        try:
            facts = (
                facts_provider(draft)
                if facts_provider is not None
                else collect_facts(
                    draft.location_id, platform=draft.platform
                )
            )
        except Exception as exc:
            entry.update(
                legacy_skip=True,
                skip_reason=f"facts_unavailable: {exc}",
            )
            results.append(entry)
            skipped += 1
            continue

        try:
            report = validate_post_draft(
                draft,
                plan_row=plan_row,
                facts=facts,
                judge=judge,
                today=today,
                policy_dir=Path(policy_dir),
            )
        except PolicyError as exc:
            entry.update(
                legacy_skip=True,
                skip_reason=f"policy_error: {exc}",
            )
            results.append(entry)
            skipped += 1
            continue

        report_path = save_validation_report(
            report,
            draft.publication_id,
            directory=Path(report_dir),
        )
        entry.update(
            decision=report.decision,
            is_valid=report.is_valid,
            score=report.score,
            policy_version=report.policy_version,
            niche=report.niche,
            claims_checked=len(report.claim_checks),
            claims_confirmed=sum(
                1 for claim in report.claim_checks if claim.confirmed
            ),
            warnings_count=len(report.warnings()),
            errors=[issue.to_dict() for issue in report.errors()],
            report_path=report_path.as_posix(),
        )
        counts[report.decision] += 1
        results.append(entry)

    payload: dict[str, object] = {
        "schema_version": 1,
        "generated_at": utc_now(),
        "drafts_dir": drafts_dir.as_posix(),
        "policy_dir": Path(policy_dir).as_posix(),
        "drafts_total": len(results),
        "summary": {
            **{decision: counts[decision] for decision in DECISIONS},
            "skipped": skipped,
        },
        "results": results,
    }
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(output_path)
    return payload


def format_migration_summary(payload: dict[str, object]) -> str:
    """Печатает краткую сводку dry-run миграции."""
    summary = payload.get("summary", {})
    if not isinstance(summary, dict):
        summary = {}
    return (
        f"Черновиков: {payload.get('drafts_total', 0)} · "
        f"approve: {summary.get('approve', 0)} · "
        f"needs_revision: {summary.get('needs_revision', 0)} · "
        f"rejected: {summary.get('rejected', 0)} · "
        f"skipped: {summary.get('skipped', 0)}"
    )

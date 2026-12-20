"""Оркестрация записи планов и публикаций через SheetsWriter."""

from datetime import date
from pathlib import Path

from ..config import DRIVE_CACHE_DIR
from ..sheets.schema import PLAN_COLUMNS, PUBLICATION_COLUMNS
from ..sheets.writer import SheetsWriter, WriteOutcome
from .dates import project_today
from .drafts import (
    ContentPlanDraft,
    PLAN_STATUS_APPROVED,
    PostDraft,
    utc_now,
)
from .facts import Facts
from .post_source import rows_for_date
from .quality_gate import (
    compose_notes,
    format_validation_summary,
    validate_post_draft,
)
from .quality_judge import ChatCallable
from .quality_models import QualityGateError
from .quality_reports import VALIDATION_REPORTS_DIR, save_validation_report
from .registry import ContentRegistry, Publication

# Оставлено для legacy-миграции; approve_* больше не пишут в локальный xlsx.
DEFAULT_WORKBOOK_PATH = DRIVE_CACHE_DIR / "03_База_знаний.xlsx"

PLAN_SHEET_DEFAULT = "12_Контент-планы"
PUBLICATION_SHEET_DEFAULT = "11_Реестр публикаций"


def _sync_plan_registry(
    registry: ContentRegistry | None,
    draft: ContentPlanDraft,
) -> None:
    if registry is None:
        return
    try:
        registry.add_plan(
            draft.plan_id,
            draft.location_id,
            draft.period_start,
            draft.period_end,
            [(1, draft.date, draft.format, draft.topic)],
        )
    except Exception:
        # Реестр — вторичный кэш; сбой не отменяет уже выполненную запись в Sheets.
        pass


def _sync_publication_registry(
    registry: ContentRegistry | None,
    record: dict[str, str],
) -> None:
    if registry is None:
        return
    try:
        registry.add_publication(
            Publication(
                post_id=record.get("publication_id", ""),
                published_at=record.get("date", ""),
                location_id=record.get("location_id", ""),
                platform=record.get("platform", ""),
                format=record.get("format", ""),
                topic=record.get("topic", ""),
                title=record.get("title", ""),
                cta=record.get("cta", ""),
                hashtags=record.get("hashtags", ""),
                status=record.get("status", ""),
                source="sheet",
                post_format=record.get("post_format", "") or "post",
            )
        )
    except Exception:
        pass


def build_publication_record(
    draft: PostDraft,
    *,
    created_at: str,
    notes: str,
) -> dict[str, str]:
    """Собирает строку листа 11 из одобренного черновика."""
    return {
        "publication_id": draft.publication_id,
        "date": draft.date,
        "location_id": draft.location_id,
        "platform": draft.platform,
        "format": draft.format,
        "topic": draft.topic,
        "title": draft.title,
        "text": draft.text,
        "hashtags": draft.hashtags,
        "cta": draft.cta,
        "visual_description": draft.visual_description,
        "status": "approved",
        "source_mode": draft.source_mode,
        "created_at": created_at,
        "published_at": "",
        "content_hash": draft.content_hash,
        "notes": notes,
        "post_format": getattr(draft, "post_format", "") or "post",
    }


def approve_plan(
    draft: ContentPlanDraft,
    writer: SheetsWriter,
    *,
    registry: ContentRegistry | None = None,
) -> WriteOutcome:
    """Сохраняет утверждённый план в лист 12 (status=draft)."""
    outcome = writer.append_plans([draft])
    if outcome.created:
        _sync_plan_registry(registry, draft)
    return outcome


def approve_post(
    draft: PostDraft,
    writer: SheetsWriter,
    *,
    created_at: str | None = None,
    plan_row: dict[str, str] | None = None,
    facts: Facts | None = None,
    collection=None,
    judge: ChatCallable | None = None,
    policy_dir: Path | None = None,
    reports_dir: Path | None = None,
    today: date | None = None,
    registry: ContentRegistry | None = None,
    recent_publications: list[dict[str, str]] | None = None,
    require_supply_note: bool = False,
    no_claims_as_warning: bool = False,
    link_plan: bool = True,
) -> dict[str, str]:
    """Гейт → запись в лист 11 → связь publication_id в листе 12.

    ``today`` — только для проверки даты поста; ``created_at`` — только для
    значения колонки created_at. В Excel пишет SheetsWriter, не openpyxl.
    ``link_plan=False`` — второй пост на утверждённую дату: строка листа 12
    и прежняя публикация не меняются.
    """
    validation_today = today or project_today()
    record_created_at = created_at or utc_now()

    resolved_plan_row = plan_row
    if resolved_plan_row is None and draft.plan_id:
        resolved_plan_row = writer.find_plan_row(
            draft.plan_id,
            draft.date,
            draft.topic,
        )

    report = validate_post_draft(
        draft,
        plan_row=resolved_plan_row,
        facts=facts,
        collection=collection,
        judge=judge,
        today=validation_today,
        policy_dir=policy_dir,
        recent_publications=recent_publications,
        require_supply_note=require_supply_note,
        no_claims_as_warning=no_claims_as_warning,
    )
    report_path = save_validation_report(
        report,
        draft.publication_id,
        directory=reports_dir if reports_dir is not None else VALIDATION_REPORTS_DIR,
    )
    if report.decision != "approve":
        raise QualityGateError(report, report_path)

    try:
        report_path_text = Path(report_path).as_posix()
    except TypeError:
        report_path_text = str(report_path)
    summary = (
        f"{format_validation_summary(report)} · report {report_path_text}"
    )
    notes = compose_notes(draft.notes or "", summary)
    record = build_publication_record(
        draft,
        created_at=record_created_at,
        notes=notes,
    )
    writer.append_publication(record)
    plan_linked = False
    if link_plan:
        link_plan_id = str(draft.plan_id or "").strip()
        link_date = draft.date
        link_topic = draft.topic
        if not link_plan_id and writer is not None:
            # Пост по идее: ищем строку плана именно на дату черновика.
            try:
                target_date = date.fromisoformat(str(draft.date).strip())
                rows = list(writer.read_plans())
            except (TypeError, ValueError, AttributeError, Exception):
                rows = []
            else:
                candidates = [
                    row
                    for row in rows_for_date(rows, draft.location_id, target_date)
                    if str(row.get("plan_id", "")).strip()
                ]
                if len(candidates) == 1:
                    link_plan_id = str(candidates[0].get("plan_id", "")).strip()
                    link_date = str(candidates[0].get("date", link_date)).strip()
                    link_topic = str(candidates[0].get("topic", link_topic)).strip()
        if link_plan_id:
            writer.update_plan_link(
                link_plan_id,
                link_date,
                link_topic,
                record["publication_id"],
                PLAN_STATUS_APPROVED,
            )
            plan_linked = True
    record["plan_linked"] = plan_linked
    record["validation_report_path"] = report_path_text
    _sync_publication_registry(registry, record)
    return record

"""CLI-команды обслуживания индекса документов."""

import logging

from .ingestion import get_index_freshness

logger = logging.getLogger(__name__)

REINGEST_HINT = "Запустите: python -m rag_assistant ingest"
TELEMETRY_LOGGER = "chromadb.telemetry.product.posthog"


def format_freshness_report(report: dict[str, object]) -> str:
    """Форматирует отчёт о свежести индекса для консоли."""
    lines = [
        f"Индекс актуален: {'да' if report['is_fresh'] else 'нет'}",
        f"Проиндексировано чанков: {report['indexed_chunks']}",
        f"Ожидается чанков: {report['expected_chunks']}",
        f"Файлов в индексе: {report['total_files']}",
        f"Актуальных файлов: {report['fresh_files']}",
        f"Устаревших файлов: {report['stale_files']}",
        f"Отсутствующих в индексе файлов: {report['missing_files']}",
    ]

    stale_sources = list(report["stale_sources"])
    missing_sources = list(report["missing_sources"])
    if stale_sources:
        lines.append("Устаревшие файлы:")
        lines.extend(f"  - {source}" for source in stale_sources)
    if missing_sources:
        lines.append("Отсутствующие в индексе файлы:")
        lines.extend(f"  - {source}" for source in missing_sources)
    if stale_sources or missing_sources:
        lines.append(REINGEST_HINT)
    return "\n".join(lines)


def build_sheets_writer():
    """Собирает production SheetsWriter из .env."""
    from .config import (
        GOOGLE_SERVICE_ACCOUNT_JSON,
        GOOGLE_SHEET_PLANS,
        GOOGLE_SHEET_PUBLICATIONS,
        GOOGLE_SHEETS_RETRIES,
        GOOGLE_SHEETS_TIMEOUT,
        GOOGLE_SPREADSHEET_ID,
    )
    from .sheets.client import GoogleSheetsClient
    from .sheets.writer import SheetsWriter

    client = GoogleSheetsClient(
        service_account_json=GOOGLE_SERVICE_ACCOUNT_JSON,
        spreadsheet_id=GOOGLE_SPREADSHEET_ID,
        retries=GOOGLE_SHEETS_RETRIES,
        timeout=GOOGLE_SHEETS_TIMEOUT,
    )
    return SheetsWriter(
        client,
        plans_sheet=GOOGLE_SHEET_PLANS,
        publications_sheet=GOOGLE_SHEET_PUBLICATIONS,
    )


def _print_issues(report) -> None:
    for issue in report.issues:
        print(
            f"  [{issue.severity}] {issue.code}: {issue.message}"
            + (f" ({issue.evidence})" if issue.evidence else "")
        )


def _recent_publications(writer, location_id: str):
    try:
        from .content.post_generator import load_recent_publications

        return load_recent_publications(writer, location_id, days=30)
    except Exception:
        logger.warning("Недавние публикации недоступны.", exc_info=True)
        return []


def _draft_path(publication_id: str):
    from .content.drafts import POST_DRAFTS_DIR

    return POST_DRAFTS_DIR / f"{publication_id}.json"


def run_generate_post(
    plan_id: str | None = None,
    platform: str = "Telegram",
):
    """Генерирует черновик по плану; Sheets не пишет."""
    from .content.drafts import save_post_draft  # noqa: F401
    from .content.post_generator import PostGenerationError, generate_post

    writer = build_sheets_writer()
    if plan_id:
        plan_row = writer.find_plan_row(plan_id)
        if plan_row is None:
            print(f"План {plan_id} не найден в листе 12.")
            return None
    else:
        rows = [
            row
            for row in writer.read_plans()
            if str(row.get("status", "")).strip().lower() == "draft"
        ]
        if not rows:
            print("Нет draft-строк в листе 12.")
            return None
        for index, row in enumerate(rows, start=1):
            print(
                f"{index}. {row.get('date', '')} · {row.get('format', '')} · "
                f"{row.get('topic', '')}"
            )
        choice = input("Выберите план: ").strip()
        if not choice.isdigit() or not 1 <= int(choice) <= len(rows):
            print("Некорректный выбор.")
            return None
        plan_row = rows[int(choice) - 1]

    try:
        from .content.post_style import load_post_style

        client = getattr(writer, "client", None)
        style = (
            load_post_style(
                client,
                location_id=str(plan_row.get("location_id", "")),
                allowed_cta=(),
            )
            if client is not None
            else None
        )
        draft = generate_post(
            plan_row,
            platform=platform,
            style_examples=style.text if style else "",
            style_warnings=style.warnings if style else (),
            recent_publications=_recent_publications(
                writer, str(plan_row.get("location_id", ""))
            ),
        )
    except PostGenerationError as exc:
        print(f"Не удалось сгенерировать пост: {exc}")
        return None
    path = _draft_path(draft.publication_id)
    output_text = draft.text
    try:
        # Контакты — только из профиля локации (пункт В2, запуск 10).
        from dataclasses import replace as _replace

        from .content.contacts import append_contact_block, contacts_from_profile
        from .content.drafts import save_post_draft as _save
        from .content.facts import collect_facts

        facts = collect_facts(draft.location_id, platform=platform)
        new_text, contacts_added = append_contact_block(
            draft.text, contacts_from_profile(draft.location_id, facts.profile)
        )
        if contacts_added:
            # Файл черновика и печать — с блоком; объект генератора не меняем.
            _save(_replace(draft, text=new_text))
            output_text = new_text
    except Exception as exc:  # noqa: BLE001 — печать черновика важнее контактов
        logger.warning(
            "Контактный блок не добавлен к черновику %s: %s",
            draft.publication_id,
            exc,
            exc_info=True,
        )
    print(f"Черновик: {path}")
    print(f"publication_id: {draft.publication_id}")
    print(f"Заголовок: {draft.title}")
    print(output_text)
    print(f"CTA: {draft.cta}")
    print(f"Хештеги: {draft.hashtags}")
    print(f"Примечания: {draft.notes}")
    return draft


def run_generate_free_slots_post(
    date_value: str | None = None,
    schedule_path: str | None = None,
    platform: str = "Telegram",
    location_id: str | None = None,
):
    """Собирает «Свободные окошки»; Sheets не пишет.

    Бабушкинская (TK/TK_BB) — из отчёта по занятости (schedule.json),
    Беляево — из таблицы расписания по филиалу локации.
    """
    from datetime import date as date_cls

    from . import schedule as schedule_module
    from .content.facts import collect_facts
    from .content.free_slots import (
        OccupancyReportError,
        build_free_slots_draft,
        build_free_slots_plan_row,
        load_schedule_for_day,
    )
    from .content.free_slots_schedule import (
        build_schedule_slots_draft,
        build_schedule_slots_plan_row,
        collect_schedule_slots,
        has_display_windows,
    )
    from .content.post_source import project_today
    from .content.quality_gate import validate_post_draft
    from .content.quality_reports import save_validation_report
    from .knowledge.locations import (
        FREE_SLOTS_LOCATIONS,
        LOCATION_NAMES,
        LOCATION_TK_BB,
        canonical_location_id,
        same_location,
    )

    resolved_location = str(location_id or LOCATION_TK_BB).strip() or LOCATION_TK_BB
    if resolved_location not in FREE_SLOTS_LOCATIONS:
        allowed = ", ".join(
            f"«{LOCATION_NAMES.get(canonical_location_id(code), code)}»"
            for code in dict.fromkeys(
                canonical_location_id(code) for code in FREE_SLOTS_LOCATIONS
            )
        )
        print(
            f"Локация {resolved_location}: «Свободные окошки» доступны только "
            f"для локаций {allowed}."
        )
        return None
    if date_value:
        try:
            target = date_cls.fromisoformat(str(date_value).strip())
        except ValueError:
            print(f"Некорректная дата: {date_value!r}. Ожидается ГГГГ-ММ-ДД.")
            return None
    else:
        target = project_today()

    # Legacy-отчёт по занятости (schedule.json) есть только по Бабушкинской
    # (TK/TK_BB); Беляево берёт окна из таблицы расписания по своему филиалу.
    if same_location(resolved_location, LOCATION_TK_BB):
        try:
            today_report, tomorrow_report = load_schedule_for_day(
                target, schedule_path
            )
        except FileNotFoundError as exc:
            print(f"{exc}\nПубликация не создаётся.")
            return None
        except OccupancyReportError as exc:
            print(f"Не удалось прочитать отчёт по занятости: {exc}")
            return None
        facts = collect_facts(resolved_location, platform=platform)
        draft = build_free_slots_draft(
            resolved_location,
            today=target,
            today_report=today_report,
            tomorrow_report=tomorrow_report,
            facts=facts,
            platform=platform,
        )
        if draft is None:
            print(
                "Свободных окон нет ни сегодня, ни завтра утром — "
                "публикация не создаётся."
            )
            return None
        plan_row = build_free_slots_plan_row(
            resolved_location,
            today=target,
            today_report=today_report,
            tomorrow_report=tomorrow_report,
        )
    else:
        from datetime import datetime as datetime_cls
        from datetime import timezone as timezone_cls

        from .content import yclients_slots as yclients_slots_data

        resolution = yclients_slots_data.resolve_slots(
            resolved_location,
            target,
            file_loader=collect_schedule_slots,
            use_morning=target == project_today(),
            now=datetime_cls.now(timezone_cls.utc),
        )
        for note in resolution.admin_warnings:
            print(f"Предупреждение: {note}")
        if resolution.slots is None:
            print(resolution.message or yclients_slots_data.SLOTS_UNAVAILABLE_TEXT)
            return None
        if resolution.stale:
            print(resolution.message or yclients_slots_data.SLOTS_STALE_TEXT)
            print(
                "Публикация по устаревшему файлу формируется только по "
                "подтверждению владельца."
            )
            return None
        schedule_slots = resolution.slots
        tomorrow_slots = resolution.tomorrow_slots
        if not schedule_slots.has_rows:
            print(schedule_module.SCHEDULE_NO_DATA_TEXT)
            return None
        if not has_display_windows(
            schedule_slots, tomorrow_slots=tomorrow_slots, today=target
        ):
            print(schedule_module.SCHEDULE_NO_WINDOWS_TEXT)
            return None
        facts = collect_facts(resolved_location, platform=platform)
        draft = build_schedule_slots_draft(
            resolved_location,
            today=target,
            slots=schedule_slots,
            facts=facts,
            platform=platform,
            tomorrow_slots=tomorrow_slots,
        )
        plan_row = build_schedule_slots_plan_row(
            resolved_location,
            today=target,
            slots=schedule_slots,
            tomorrow_slots=tomorrow_slots,
            facts=facts,
        )
        source_note = yclients_slots_data.admin_source_line(
            resolution.source, schedule_slots.fetched_at
        )
        if source_note:
            print(source_note)
    report = validate_post_draft(
        draft,
        plan_row=plan_row,
        facts=facts,
        today=project_today(),
        check_contacts=True,
    )
    report_path = save_validation_report(report, draft.publication_id)
    print(f"Черновик: {_draft_path(draft.publication_id)}")
    print(f"publication_id: {draft.publication_id}")
    print(f"Заголовок: {draft.title}")
    print(draft.text)
    print(f"CTA: {draft.cta}")
    print(f"Хештеги: {draft.hashtags}")
    print(f"decision: {report.decision}, score: {report.score:.1f}")
    _print_issues(report)
    print(f"Отчёт: {report_path}")
    return draft


def run_validate_post(publication_id: str):
    """Проверяет сохранённый черновик через Content Quality Gate."""
    from .content.drafts import load_post_draft
    from .content.facts import collect_facts
    from .content.quality_gate import validate_post_draft
    from .content.quality_reports import save_validation_report

    writer = build_sheets_writer()
    path = _draft_path(publication_id)
    if not path.is_file():
        print(f"Черновик не найден: {path}")
        return None
    draft = load_post_draft(path)
    plan_row = writer.find_plan_row(draft.plan_id, draft.date, draft.topic)
    facts = collect_facts(draft.location_id, platform=draft.platform)
    report = validate_post_draft(
        draft,
        plan_row=plan_row,
        facts=facts,
        recent_publications=_recent_publications(writer, draft.location_id),
    )
    report_path = save_validation_report(report, publication_id)
    print(f"decision: {report.decision}")
    print(f"score: {report.score:.1f}")
    print(f"issues: {len(report.issues)}")
    _print_issues(report)
    print(f"Отчёт: {report_path}")
    return report


def run_approve_post(publication_id: str):
    """Утверждает черновик; пишет листы 11/12 только при decision=approve."""
    from .content.drafts import load_post_draft
    from .content.facts import collect_facts
    from .content.quality_models import QualityGateError
    from .content.sheet_writer import approve_post
    from .sheets.errors import SheetsError

    writer = build_sheets_writer()
    path = _draft_path(publication_id)
    if not path.is_file():
        print(f"Черновик не найден: {path}")
        return None
    draft = load_post_draft(path)
    facts = collect_facts(draft.location_id, platform=draft.platform)
    try:
        record = approve_post(
            draft,
            writer,
            facts=facts,
            recent_publications=_recent_publications(
                writer, draft.location_id
            ),
        )
    except QualityGateError as exc:
        print(f"Публикация не записана: {exc.report.decision}")
        _print_issues(exc.report)
        if exc.report_path is not None:
            print(f"Отчёт: {exc.report_path}")
        return None
    except SheetsError as exc:
        print(f"Ошибка Google Sheets: {exc}")
        return None
    print(f"Пост утверждён: {record['publication_id']}")
    print("Лист 11 обновлён, лист 12 связан. published_at пуст.")
    return record


def run_freshness() -> None:
    """Печатает отчёт о свежести индекса коллекции ``documents``."""
    # ChromaDB 0.5.23 с новым posthog пишет ошибки телеметрии в stderr
    # даже при отключённой телеметрии — для CLI это лишний шум.
    logging.getLogger(TELEMETRY_LOGGER).setLevel(logging.CRITICAL)
    print(format_freshness_report(get_index_freshness()))

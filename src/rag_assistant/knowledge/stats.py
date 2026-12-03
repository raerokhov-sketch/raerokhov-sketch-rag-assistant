"""Статистика по проиндексированной базе знаний."""

from collections import Counter
from dataclasses import dataclass, field

from ..config import KNOWLEDGE_COLLECTION
from ..vector_store import get_collection
from .indexer import IndexResult
from .locations import location_label


@dataclass(frozen=True)
class KnowledgeStats:
    """Сводные показатели базы знаний."""

    knowledge_version: str = ""
    row_chunks: int = 0
    aggregate_chunks: int = 0
    profiles: int = 0
    topics: int = 0
    cta: int = 0
    services_total: int = 0
    active_services: int = 0
    soon_services: int = 0
    other_services: int = 0
    products_total: int = 0
    hashtags_total: int = 0
    products_by_direction: tuple[tuple[str, int], ...] = field(default_factory=tuple)
    hashtags_by_niche: tuple[tuple[str, int], ...] = field(default_factory=tuple)
    hashtags_by_platform: tuple[tuple[str, int], ...] = field(default_factory=tuple)
    promos_by_location: tuple[tuple[str, int], ...] = field(default_factory=tuple)
    locations_without_promos: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    skipped_sheets: tuple[str, ...] = field(default_factory=tuple)


def _sorted_items(counter: Counter) -> tuple[tuple[str, int], ...]:
    return tuple(sorted(counter.items(), key=lambda item: (-item[1], item[0])))


def compute_stats(result: IndexResult, collection=None) -> KnowledgeStats:
    """Считает статистику по фактическому содержимому коллекции ``knowledge``."""
    store = (
        collection
        if collection is not None
        else get_collection(KNOWLEDGE_COLLECTION)
    )
    if store.count() == 0:
        return KnowledgeStats(
            knowledge_version=result.knowledge_version,
            warnings=tuple(result.warnings),
            skipped_sheets=tuple(result.skipped_sheets),
        )

    payload = store.get(include=["metadatas"])
    metadatas = [metadata for metadata in (payload.get("metadatas") or []) if metadata]
    rows = [m for m in metadatas if m.get("chunk_kind") == "row"]
    aggregates = [m for m in metadatas if m.get("chunk_kind") == "aggregate"]

    by_sheet = Counter(str(metadata.get("sheet_key", "")) for metadata in rows)
    services = [m for m in rows if m.get("sheet_key") == "price"]
    products = [m for m in rows if m.get("sheet_key") == "products"]
    hashtags = [m for m in rows if m.get("sheet_key") == "hashtags"]
    promos = [m for m in rows if m.get("sheet_key") == "promotions"]

    active_services = sum(1 for m in services if m.get("is_active") is True)
    soon_services = sum(
        1
        for m in services
        if str(m.get("service_status", "")).strip().lower() == "скоро"
    )
    other_services = len(services) - active_services - soon_services

    available_promos = Counter(
        str(m.get("location_id", ""))
        for m in promos
        if m.get("promo_available") is True
    )
    missing_promos = tuple(
        sorted(
            {
                location_label(str(m.get("location_id", "")))
                for m in promos
                if m.get("promo_available") is False
            }
        )
    )

    return KnowledgeStats(
        knowledge_version=result.knowledge_version,
        row_chunks=len(rows),
        aggregate_chunks=len(aggregates),
        profiles=by_sheet.get("profile", 0),
        topics=by_sheet.get("topics", 0),
        cta=by_sheet.get("cta", 0),
        services_total=len(services),
        active_services=active_services,
        soon_services=soon_services,
        other_services=max(other_services, 0),
        products_total=len(products),
        hashtags_total=len(hashtags),
        products_by_direction=_sorted_items(
            Counter(str(m.get("category", "")) for m in products)
        ),
        hashtags_by_niche=_sorted_items(
            Counter(str(m.get("niche", "")) for m in hashtags)
        ),
        hashtags_by_platform=_sorted_items(
            Counter(str(m.get("platform", "")) for m in hashtags)
        ),
        promos_by_location=_sorted_items(available_promos),
        locations_without_promos=missing_promos,
        warnings=tuple(result.warnings),
        skipped_sheets=tuple(result.skipped_sheets),
    )


def format_stats(stats: KnowledgeStats, result: IndexResult) -> str:
    """Формирует текстовый отчёт по базе знаний."""
    lines = [
        "=" * 70,
        "Статистика базы знаний",
        "=" * 70,
        f"Версия базы (knowledge_version): {stats.knowledge_version[:16]}…",
        f"Источник: {result.source_file}",
        "",
        "Листы:",
    ]
    for sheet in result.sheets:
        lines.append(
            f"  {sheet.title}: строк {sheet.rows}, чанков {sheet.chunks} "
            f"(атомарных {sheet.row_chunks}, агрегированных {sheet.aggregate_chunks})"
        )
    for title in stats.skipped_sheets:
        lines.append(f"  {title}: пропущен (нет данных или нет описания)")

    lines.extend(
        [
            "",
            f"Всего чанков: {stats.row_chunks + stats.aggregate_chunks} "
            f"(атомарных {stats.row_chunks}, "
            f"агрегированных {stats.aggregate_chunks})",
            "",
            "Профили и заготовки:",
            f"  профилей локаций: {stats.profiles}",
            f"  тем и рубрик: {stats.topics}",
            f"  CTA и вопросов: {stats.cta}",
            "",
            f"Услуги салона: всего {stats.services_total}, "
            f"активных {stats.active_services}, "
            f"со статусом «Скоро» {stats.soon_services}, "
            f"прочих {stats.other_services}",
            f"Товары: всего {stats.products_total}",
        ]
    )
    for direction, count in stats.products_by_direction:
        lines.append(f"  {direction or 'без направления'}: {count}")
    lines.append(f"Хештеги: всего {stats.hashtags_total}")
    for niche, count in stats.hashtags_by_niche:
        lines.append(f"  ниша «{niche}»: {count}")
    for platform, count in stats.hashtags_by_platform:
        lines.append(f"  платформа {platform}: {count}")
    lines.append("Акции:")
    if stats.promos_by_location:
        for location, count in stats.promos_by_location:
            lines.append(f"  {location_label(location)}: {count} подтверждённых")
    else:
        lines.append("  подтверждённых акций нет")
    for location in stats.locations_without_promos:
        lines.append(f"  {location}: в базе указано «Акции отсутствуют»")

    if stats.warnings:
        lines.extend(["", "Предупреждения:"])
        lines.extend(f"  ! {warning}" for warning in stats.warnings)
    return "\n".join(lines)


"""Сборка структурных чанков из строк Excel-базы знаний."""

import hashlib
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from ..config import SCHEMA_VERSION
from . import normalize
from .location_aliases import LocationIndex
from .locations import (
    LOCATION_ZH_SHARED,
    hashtag_geo_hint,
    location_label,
    parse_locations,
)
from .sheet_specs import SheetSpec

ROW_CHUNK = "row"
AGGREGATE_CHUNK = "aggregate"
READY_STATUSES = frozenset(
    {"готов", "готово", "готова", "утверждена", "утверждено", "опубликована"}
)

Metadata = dict[str, str | int | float | bool]


@dataclass(frozen=True)
class SheetTable:
    """Нормализованное представление листа: заголовки и строки-словари."""

    title: str
    headers: tuple[str, ...]
    rows: tuple[dict[str, str], ...]
    first_data_row: int


@dataclass(frozen=True)
class ChunkRecord:
    """Готовый чанк для записи в ChromaDB."""

    id: str
    text: str
    metadata: Metadata


@dataclass(frozen=True)
class SheetBuild:
    """Результат сборки чанков одного листа."""

    title: str
    sheet_key: str
    row_count: int
    content_hash: str = ""
    chunks: tuple[ChunkRecord, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def row_chunks(self) -> int:
        return sum(1 for chunk in self.chunks if chunk.metadata["chunk_kind"] == ROW_CHUNK)

    @property
    def aggregate_chunks(self) -> int:
        return len(self.chunks) - self.row_chunks


def _hash(*parts: str) -> str:
    return hashlib.sha256("\u001f".join(parts).encode("utf-8")).hexdigest()


def _chunk_id(sheet_key: str, chunk_kind: str, key: str) -> str:
    return _hash(f"{sheet_key}|{chunk_kind}|{key}")


def _clean_metadata(metadata: Metadata) -> Metadata:
    """Убирает пустые значения: ChromaDB не принимает None."""
    return {
        key: value
        for key, value in metadata.items()
        if value is not None and value != ""
    }


# Служебные и производные поля не влияют на выдачу, поэтому в хеш содержимого
# не входят. Остальные метаданные (локация, статус, цены, доступность акции)
# учитываются: их изменение обязано переиндексировать чанк.
_VOLATILE_METADATA_KEYS = frozenset(
    {
        "content_hash",
        "source_file",
        "source_revision",
        "row_number",
        "schema_version",
    }
)


def _chunk_content_hash(text: str, metadata: Mapping[str, object]) -> str:
    """Хеш готового чанка: финальный текст плюс значимые метаданные."""
    parts = [text]
    for key in sorted(metadata):
        if key in _VOLATILE_METADATA_KEYS:
            continue
        parts.append(f"{key}={metadata[key]}")
    return _hash(*parts)


def _with_content_hash(chunk: ChunkRecord) -> ChunkRecord:
    """Пересчитывает content_hash по итоговому тексту чанка; id не меняется."""
    metadata = dict(chunk.metadata)
    metadata["content_hash"] = _chunk_content_hash(chunk.text, metadata)
    return ChunkRecord(id=chunk.id, text=chunk.text, metadata=metadata)


def _location_label(
    location_id: str,
    labels: Mapping[str, str] | None = None,
) -> str:
    """Подпись локации: из политики и листа профиля, иначе встроенная."""
    if labels:
        value = str(labels.get(location_id, "")).strip()
        if value:
            return value
    return location_label(location_id)


def _prefix(
    location_id: str,
    sheet: str,
    labels: Mapping[str, str] | None = None,
    **parts: str,
) -> str:
    items: list[str] = []
    if location_id and location_id != LOCATION_ZH_SHARED:
        items.append(f"Локация: {_location_label(location_id, labels)}")
    elif location_id == LOCATION_ZH_SHARED:
        items.append("Локация: Жидкий хлеб (общий ассортимент)")
    items.append(f"Лист: {sheet}")
    items.extend(f"{label}: {value}" for label, value in parts.items() if value)
    return "[" + " | ".join(items) + "]"


def _base_metadata(
    spec: SheetSpec,
    table: SheetTable,
    source_file: str,
    source_revision: str,
    row_number: int,
    content_hash: str,
    chunk_kind: str,
) -> Metadata:
    return {
        "source_type": "excel_row",
        "source_file": source_file,
        "source_revision": source_revision,
        "sheet": table.title,
        "sheet_key": spec.key,
        "row_number": row_number,
        "chunk_kind": chunk_kind,
        "content_hash": content_hash,
        "schema_version": SCHEMA_VERSION,
    }


def _is_ready(status: str) -> bool:
    return " ".join(str(status or "").split()).lower() in READY_STATUSES


@dataclass(frozen=True)
class _AggregateItem:
    """Строка для агрегированного чанка."""

    group_key: str
    group_label: str
    line: str
    content_hash: str
    extra: Metadata


def _build_aggregates(
    items: Sequence[_AggregateItem],
    *,
    spec: SheetSpec,
    table: SheetTable,
    source_file: str,
    revision: str,
    entity_prefix: str,
) -> list[ChunkRecord]:
    """Собирает обзорные чанки по категориям, максимум ``max_group_rows`` строк."""
    if not items:
        return []

    grouped: dict[str, list[_AggregateItem]] = defaultdict(list)
    for item in items:
        grouped[item.group_key].append(item)

    chunks: list[ChunkRecord] = []
    for group_key, group_items in grouped.items():
        limit = max(1, spec.max_group_rows)
        parts = [
            group_items[index : index + limit]
            for index in range(0, len(group_items), limit)
        ]
        for part_index, part in enumerate(parts, start=1):
            head = part[0]
            location_id = str(head.extra.get("location_id", ""))
            category = str(head.extra.get("category", ""))
            subcategory = str(head.extra.get("subcategory", ""))
            header_parts: dict[str, str] = {}
            if spec.category_column and category:
                header_parts[spec.category_column] = category
            if spec.subcategory_column and subcategory:
                header_parts[spec.subcategory_column] = subcategory
            if len(parts) > 1:
                header_parts["Фрагмент"] = f"{part_index}/{len(parts)}"
            lines = [
                f"Сводка «{head.group_label}»: {len(part)} записей.",
                *(item.line for item in part),
            ]
            metadata: Metadata = {
                "source_type": "excel_row",
                "source_file": source_file,
                "source_revision": revision,
                "sheet": table.title,
                "sheet_key": spec.key,
                "row_number": 0,
                "chunk_kind": AGGREGATE_CHUNK,
                "content_hash": _hash(*(item.content_hash for item in part)),
                "schema_version": SCHEMA_VERSION,
                "location_id": location_id,
                "category": category,
                "subcategory": subcategory,
                "entity_id": f"agg:{group_key}:{part_index}",
                "entity_name": f"{entity_prefix}{head.group_label}",
                "item_count": len(part),
            }
            for key, value in head.extra.items():
                if key in {"location_id", "category", "subcategory"}:
                    continue
                metadata[key] = value
            chunks.append(
                ChunkRecord(
                    id=_chunk_id(spec.key, AGGREGATE_CHUNK, f"{group_key}|{part_index}"),
                    text=_prefix(location_id, table.title, **header_parts)
                    + "\n"
                    + "\n".join(lines),
                    metadata=_clean_metadata(metadata),
                )
            )
    return chunks


def _build_profile(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    revision: str,
) -> tuple[list[ChunkRecord], list[str]]:
    chunks: list[ChunkRecord] = []
    warnings: list[str] = []
    fields = (
        "Ниша",
        "Адрес",
        "Часы",
        "Телефон",
        "Telegram",
        "Онлайн-запись",
        "Источник",
        "Статус",
    )
    for offset, row in enumerate(table.rows):
        row_number = _row_number(row, table, offset)
        locations = parse_locations(row.get("location_id", ""))
        if not locations:
            warnings.append(
                f"Строка {row_number}: не удалось определить локацию "
                f"«{row.get('location_id', '')}»"
            )
            continue
        name, raw_name = normalize.normalize_entity_name(row.get(spec.name_column, ""))
        values = [row.get(column, "") for column in table.headers]
        for location in locations:
            lines = [f"Название: {name}"] if name else []
            lines.extend(
                f"{column}: {row[column]}"
                for column in fields
                if row.get(column)
            )
            metadata = _base_metadata(
                spec, table, source_file, revision, row_number,
                _hash(*values), ROW_CHUNK,
            )
            metadata.update(
                {
                    "location_id": location,
                    "entity_id": location,
                    "entity_name": name,
                    "niche": row.get("Ниша", ""),
                    "status": row.get("Статус", ""),
                    "address": row.get("Адрес", ""),
                    "hours": row.get("Часы", ""),
                    "phone": row.get("Телефон", ""),
                    "telegram": row.get("Telegram", ""),
                    "booking_url": row.get("Онлайн-запись", ""),
                }
            )
            if raw_name:
                metadata["raw_entity_name"] = raw_name
            chunks.append(
                ChunkRecord(
                    id=_chunk_id(spec.key, ROW_CHUNK, f"{location}|{name}"),
                    text=_prefix(location, table.title) + "\n" + "\n".join(lines),
                    metadata=_clean_metadata(metadata),
                )
            )
    return chunks, warnings


def _build_topics(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    revision: str,
) -> tuple[list[ChunkRecord], list[str]]:
    chunks: list[ChunkRecord] = []
    warnings: list[str] = []
    aggregates: list[_AggregateItem] = []
    for offset, row in enumerate(table.rows):
        row_number = _row_number(row, table, offset)
        topic = normalize.balance_quotes(row.get("Тема", "")).strip()
        if not topic:
            warnings.append(f"Строка {row_number}: пустая тема, строка пропущена")
            continue
        locations = parse_locations(row.get("location_id", ""))
        if not locations:
            warnings.append(
                f"Строка {row_number}: тема «{topic}» без понятной локации, "
                "доступна как общая идея"
            )
            locations = [""]
        topic_id = row.get("ID", "")
        rubric = row.get("Рубрика", "")
        status = row.get("Статус", "")
        values = [row.get(column, "") for column in table.headers]
        row_hash = _hash(*values)
        for location in locations:
            lines = [f"Тема {topic_id}: {topic}" if topic_id else f"Тема: {topic}"]
            for column in (
                "Формат",
                "Что подготовить или проверить",
                "Статус",
                "Ссылка на макет / изображение",
            ):
                if row.get(column):
                    lines.append(f"{column}: {row[column]}")
            metadata = _base_metadata(
                spec, table, source_file, revision, row_number, row_hash, ROW_CHUNK,
            )
            metadata.update(
                {
                    "location_id": location,
                    "entity_id": topic_id,
                    "entity_name": topic,
                    "category": rubric,
                    "niche": row.get("Ниша", ""),
                    "status": status,
                    "is_ready": _is_ready(status),
                }
            )
            chunks.append(
                ChunkRecord(
                    id=_chunk_id(spec.key, ROW_CHUNK, f"{location}|{topic_id or topic}"),
                    text=_prefix(location, table.title, Рубрика=rubric) + "\n" + "\n".join(lines),
                    metadata=_clean_metadata(metadata),
                )
            )
            if rubric:
                aggregates.append(
                    _AggregateItem(
                        group_key=rubric,
                        group_label=rubric,
                        line=f"- {topic_id + ' · ' if topic_id else ''}{topic}"
                        + (f" ({row.get('Формат', '')})" if row.get("Формат") else ""),
                        content_hash=row_hash,
                        extra={
                            "location_id": location,
                            "category": rubric,
                            "niche": row.get("Ниша", ""),
                        },
                    )
                )
    chunks.extend(
        _build_aggregates(
            aggregates,
            spec=spec,
            table=table,
            source_file=source_file,
            revision=revision,
            entity_prefix="Темы рубрики: ",
        )
    )
    return chunks, warnings


def _build_hashtags(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    revision: str,
) -> tuple[list[ChunkRecord], list[str]]:
    chunks: list[ChunkRecord] = []
    warnings: list[str] = []
    aggregates: list[_AggregateItem] = []
    for offset, row in enumerate(table.rows):
        row_number = _row_number(row, table, offset)
        hashtag = normalize.balance_quotes(row.get("Хештег", "")).strip()
        if not hashtag:
            warnings.append(f"Строка {row_number}: пустой хештег, строка пропущена")
            continue
        platform = row.get("Платформа", "")
        hashtag_type = row.get("Тип", "")
        niche = row.get("Ниша", "")
        status = row.get("Статус", "")
        geo_hint = hashtag_geo_hint(hashtag)
        row_hash = _hash(*(row.get(column, "") for column in table.headers))

        lines = [f"Хештег: {hashtag}"]
        if status:
            lines.append(f"Статус: {status}")
        metadata = _base_metadata(
            spec, table, source_file, revision, row_number, row_hash, ROW_CHUNK,
        )
        metadata.update(
            {
                "entity_id": hashtag,
                "entity_name": hashtag,
                "platform": platform,
                "hashtag_type": hashtag_type,
                "niche": niche,
                "category": platform,
                "subcategory": hashtag_type,
                "status": status,
                "is_ready": _is_ready(status),
                "geo_hint": geo_hint,
            }
        )
        chunks.append(
            ChunkRecord(
                id=_chunk_id(spec.key, ROW_CHUNK, f"{platform}|{hashtag}"),
                text=_prefix(
                    "",
                    table.title,
                    Платформа=platform,
                    Тип=hashtag_type,
                    Ниша=niche,
                )
                + "\n"
                + "\n".join(lines),
                metadata=_clean_metadata(metadata),
            )
        )
        aggregates.append(
            _AggregateItem(
                group_key=f"{platform}|{hashtag_type}",
                group_label=f"{platform} · {hashtag_type}",
                line=f"- {hashtag}",
                content_hash=row_hash,
                extra={
                    "category": platform,
                    "subcategory": hashtag_type,
                    "platform": platform,
                    "hashtag_type": hashtag_type,
                    "niche": niche,
                },
            )
        )
    chunks.extend(
        _build_aggregates(
            aggregates,
            spec=spec,
            table=table,
            source_file=source_file,
            revision=revision,
            entity_prefix="Хештеги: ",
        )
    )
    return chunks, warnings


def _build_cta(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    revision: str,
) -> tuple[list[ChunkRecord], list[str]]:
    chunks: list[ChunkRecord] = []
    warnings: list[str] = []
    for offset, row in enumerate(table.rows):
        row_number = _row_number(row, table, offset)
        text_value = row.get("Текст", "").strip()
        if not text_value:
            warnings.append(f"Строка {row_number}: пустой текст CTA, строка пропущена")
            continue
        locations = parse_locations(row.get("location_id", ""))
        if not locations:
            warnings.append(
                f"Строка {row_number}: CTA без понятной локации, доступен для ниши"
            )
            locations = [""]
        cta_type = row.get("Тип", "")
        niche = row.get("Ниша", "")
        row_hash = _hash(*(row.get(column, "") for column in table.headers))
        label = "CTA" if "cta" in cta_type.lower() else (cta_type or "Текст")
        for location in locations:
            metadata = _base_metadata(
                spec, table, source_file, revision, row_number, row_hash, ROW_CHUNK,
            )
            metadata.update(
                {
                    "location_id": location,
                    "entity_name": text_value,
                    "category": cta_type,
                    "cta_type": cta_type,
                    "niche": niche,
                }
            )
            chunks.append(
                ChunkRecord(
                    id=_chunk_id(spec.key, ROW_CHUNK, f"{location}|{text_value}"),
                    text=_prefix(location, table.title, Тип=cta_type)
                    + f"\n{label}: {text_value}",
                    metadata=_clean_metadata(metadata),
                )
            )
    return chunks, warnings

def _build_promotions(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    revision: str,
) -> tuple[list[ChunkRecord], list[str]]:
    chunks: list[ChunkRecord] = []
    warnings: list[str] = []
    for offset, row in enumerate(table.rows):
        row_number = _row_number(row, table, offset)
        name, raw_name = normalize.normalize_entity_name(row.get("Название", ""))
        if not name:
            warnings.append(f"Строка {row_number}: пустое название акции, пропуск")
            continue
        locations = parse_locations(row.get("location_id", ""))
        if not locations:
            warnings.append(
                f"Строка {row_number}: акция «{name}» без локации, пропущена"
            )
            continue
        status = row.get("Статус", "")
        valid_until = normalize.parse_valid_until(
            row.get("Действует до", "")
        ) or normalize.parse_valid_until(status)
        promo_available = "отсутств" not in name.lower()
        row_hash = _hash(*(row.get(column, "") for column in table.headers))
        lines = [f"Акция: {name}" if promo_available else f"Акции: {name}"]
        for column in ("Условия", "Ограничения"):
            if row.get(column):
                lines.append(f"{column}: {row[column]}")
        if valid_until:
            lines.append(f"Действует до: {normalize.format_display_date(valid_until)}")
        elif row.get("Действует до"):
            lines.append(
                f"Действует до: {normalize.format_display_date(row['Действует до'])}"
            )
        if status:
            lines.append(f"Статус: {status}")
        for location in locations:
            metadata = _base_metadata(
                spec, table, source_file, revision, row_number, row_hash, ROW_CHUNK,
            )
            metadata.update(
                {
                    "location_id": location,
                    "entity_name": name,
                    "promo_name": name,
                    "promo_available": promo_available,
                    "valid_until": valid_until,
                    "status": status,
                }
            )
            if raw_name:
                metadata["raw_entity_name"] = raw_name
            chunks.append(
                ChunkRecord(
                    id=_chunk_id(spec.key, ROW_CHUNK, f"{location}|{name}"),
                    text=_prefix(location, table.title) + "\n" + "\n".join(lines),
                    metadata=_clean_metadata(metadata),
                )
            )
    return chunks, warnings


def _row_number(row: dict[str, str], table: SheetTable, offset: int) -> int:
    """Возвращает номер строки в Excel, если он сохранён в записи."""
    try:
        return int(row.get("__row__", table.first_data_row + offset))
    except (TypeError, ValueError):
        return table.first_data_row + offset


def _build_price(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    revision: str,
) -> tuple[list[ChunkRecord], list[str]]:
    chunks: list[ChunkRecord] = []
    warnings: list[str] = []
    aggregates: list[_AggregateItem] = []
    used_keys: set[str] = set()
    for offset, row in enumerate(table.rows):
        row_number = _row_number(row, table, offset)
        name, raw_name = normalize.normalize_entity_name(
            row.get(spec.name_column, "")
        )
        if not name:
            warnings.append(f"Строка {row_number}: пустое название услуги, пропуск")
            continue
        status = row.get("Статус", "")
        if normalize.is_inactive_status(status):
            warnings.append(
                f"Строка {row_number}: услуга «{name}» со статусом «{status}» "
                "проиндексирована как неактивная"
            )
        hall = normalize.balance_quotes(row.get("Зал", ""))
        group = normalize.balance_quotes(row.get("Группа услуг", ""))
        raw_hall = row.get("Зал", "") if hall != row.get("Зал", "") else ""
        price = normalize.parse_price(row.get("Мастер"))
        price_senior = normalize.parse_price(row.get("Старший мастер"))
        is_active = " ".join(status.split()).lower() == "активна"

        lines = [f"Услуга: {name}."]
        price_parts: list[str] = []
        if price is not None:
            price_parts.append(f"мастер — {normalize.format_price(price)} ₽")
        if price_senior is not None:
            price_parts.append(
                f"старший мастер — {normalize.format_price(price_senior)} ₽"
            )
        if price_parts:
            lines.append("Цена: " + "; ".join(price_parts) + ".")
        else:
            lines.append("Цена: не указана в базе знаний.")
        if status:
            lines.append(f"Статус: {status}.")
        if status and not is_active:
            lines.append("В рекламном контенте услугу нельзя подавать как доступную.")

        key = f"{hall}|{group}|{name}"
        if key in used_keys:
            duplicate_index = 2
            while f"{key}#{duplicate_index}" in used_keys:
                duplicate_index += 1
            key = f"{key}#{duplicate_index}"
        used_keys.add(key)

        row_hash = _hash(*(row.get(column, "") for column in table.headers))
        metadata = _base_metadata(
            spec, table, source_file, revision, row_number, row_hash, ROW_CHUNK,
        )
        metadata.update(
            {
                "location_id": spec.fixed_location or "",
                "entity_name": name,
                "category": hall,
                "subcategory": group,
                "hall": hall,
                "service_group": group,
                "service_name": name,
                "service_status": status,
                "status": status,
                "price_value": price,
                "price_senior": price_senior,
                "is_active": is_active,
            }
        )
        if raw_name:
            metadata["raw_entity_name"] = raw_name
        if raw_hall:
            metadata["raw_hall"] = raw_hall
        chunks.append(
            ChunkRecord(
                id=_chunk_id(spec.key, ROW_CHUNK, key),
                text=_prefix(
                    spec.fixed_location or "",
                    table.title,
                    Зал=hall,
                    **{"Группа услуг": group, "Статус": status},
                )
                + "\n"
                + "\n".join(lines),
                metadata=_clean_metadata(metadata),
            )
        )
        aggregate_price = " / ".join(
            value
            for value in (
                normalize.format_price(price),
                normalize.format_price(price_senior),
            )
            if value
        )
        aggregates.append(
            _AggregateItem(
                group_key=f"{hall}|{group}",
                group_label=f"{hall} · {group}" if hall else group,
                line=(
                    f"- {name}: {aggregate_price} ₽"
                    if aggregate_price
                    else f"- {name}: цена не указана"
                ),
                content_hash=row_hash,
                extra={
                    "location_id": spec.fixed_location or "",
                    "category": hall,
                    "subcategory": group,
                },
            )
        )
    chunks.extend(
        _build_aggregates(
            aggregates,
            spec=spec,
            table=table,
            source_file=source_file,
            revision=revision,
            entity_prefix="Услуги: ",
        )
    )
    return chunks, warnings



def _product_locations(
    row: dict[str, str],
    spec: SheetSpec,
    location_index: LocationIndex | None,
    row_number: int,
) -> tuple[list[str], list[str], str]:
    """Локации товара из колонки «Локации» листа 10.

    Пустое или нераспознанное значение — общий ассортимент (``fixed_location``):
    позиция не теряется и не приписывается конкретной точке.
    """
    fallback = spec.fixed_location or ""
    default = [fallback] if fallback else [""]
    column = spec.locations_column
    if not column or location_index is None or not location_index.aliases:
        return default, [], "fixed"
    raw = " ".join(str(row.get(column, "") or "").split())
    if not raw:
        return (
            default,
            [
                f"Строка {row_number}: колонка «{column}» пуста — "
                "позиция считается общей для точек"
            ],
            "fallback_shared",
        )
    codes, unknown = location_index.resolve(raw)
    warnings: list[str] = []
    if unknown:
        warnings.append(
            f"Строка {row_number}: не удалось распознать локации "
            + ", ".join(f"«{token}»" for token in unknown)
        )
    if not codes:
        warnings.append(
            f"Строка {row_number}: локации не распознаны — "
            "позиция считается общей для точек"
        )
        return default, warnings, "fallback_shared"
    return codes, warnings, "column"


def _build_products(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    revision: str,
    *,
    location_index: LocationIndex | None = None,
) -> tuple[list[ChunkRecord], list[str]]:
    chunks: list[ChunkRecord] = []
    warnings: list[str] = []
    aggregates: list[_AggregateItem] = []
    used_keys: set[str] = set()
    labels = location_index.labels if location_index is not None else None
    for offset, row in enumerate(table.rows):
        row_number = _row_number(row, table, offset)
        name, raw_name = normalize.normalize_entity_name(
            row.get(spec.name_column, "")
        )
        if not name:
            warnings.append(f"Строка {row_number}: пустое наименование товара, пропуск")
            continue
        code = row.get("Код", "")
        producer = row.get("Производитель", "")
        direction = row.get("Направление ТГ", "")
        strength = row.get("Крепость/IBU", "")
        profile = row.get("Сорт и вкусовые ощущения", "")
        unit = row.get("Ед. измерения", "")
        price = normalize.parse_price(row.get("Розничная цена"))
        pairing = row.get("Когда и с чем лучше употреблять", "")
        locations, location_warnings, location_source = _product_locations(
            row, spec, location_index, row_number
        )
        warnings.extend(location_warnings)
        locations_raw = (
            " ".join(str(row.get(spec.locations_column, "") or "").split())
            if spec.locations_column
            else ""
        )

        lines = [f"Товар: {name}."]
        if code:
            lines.append(f"Код: {code}.")
        if producer:
            lines.append(f"Производитель: {producer}.")
        if strength:
            lines.append(f"Крепость/IBU: {strength}.")
        if profile:
            lines.append(f"Профиль вкуса: {profile}.")
        if unit:
            lines.append(f"Единица измерения: {unit}.")
        if price is not None:
            lines.append(f"Цена: {normalize.format_price(price)} ₽.")
        lines.append("Наличие уточняйте перед поездкой.")

        key = code or f"{direction}|{name}"
        if key in used_keys:
            duplicate_index = 2
            while f"{key}#{duplicate_index}" in used_keys:
                duplicate_index += 1
            key = f"{key}#{duplicate_index}"
        used_keys.add(key)

        row_hash = _hash(*(row.get(column, "") for column in table.headers))
        for location in locations:
            metadata = _base_metadata(
                spec, table, source_file, revision, row_number, row_hash, ROW_CHUNK,
            )
            metadata.update(
                {
                    "location_id": location,
                    "entity_id": code,
                    "entity_name": name,
                    "category": direction,
                    "product_code": code,
                    "producer": producer,
                    "alcohol_strength": strength,
                    "unit": unit,
                    "price_value": price,
                    "location_source": location_source,
                }
            )
            if locations_raw:
                metadata["locations_raw"] = locations_raw
            if pairing:
                metadata["pairing_internal"] = True
                metadata["pairing_note"] = pairing
            if raw_name:
                metadata["raw_entity_name"] = raw_name
            chunks.append(
                ChunkRecord(
                    id=_chunk_id(spec.key, ROW_CHUNK, f"{location}|{key}"),
                    text=_prefix(
                        location,
                        table.title,
                        labels,
                        **{"Направление": direction},
                    )
                    + "\n"
                    + "\n".join(lines),
                    metadata=_clean_metadata(metadata),
                )
            )
            if direction:
                price_text = ""
                if price is not None:
                    price_text = f" — {normalize.format_price(price)} ₽"
                    if unit:
                        price_text += f"/{unit}"
                aggregates.append(
                    _AggregateItem(
                        group_key=f"{direction}|{location}",
                        group_label=direction,
                        line=f"- {name}{price_text}",
                        content_hash=row_hash,
                        extra={
                            "location_id": location,
                            "category": direction,
                        },
                    )
                )
    chunks.extend(
        _build_aggregates(
            aggregates,
            spec=spec,
            table=table,
            source_file=source_file,
            revision=revision,
            entity_prefix="Товары: ",
        )
    )
    return chunks, warnings



def _build_text_rows(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    revision: str,
) -> tuple[list[ChunkRecord], list[str]]:
    """Универсальные row-чанки для 06_Шаблоны и 08_Примеры."""
    chunks: list[ChunkRecord] = []
    warnings: list[str] = []
    active = {item.casefold() for item in spec.active_statuses}
    for offset, row in enumerate(table.rows):
        row_number = _row_number(row, table, offset)
        status = normalize.balance_quotes(row.get(spec.status_column or "", ""))
        if active and status.casefold() not in active:
            warnings.append(
                f"Строка {row_number}: статус «{status}», пропуск."
            )
            continue
        name = normalize.balance_quotes(row.get(spec.name_column, "")).strip()
        if not name:
            warnings.append(
                f"Строка {row_number}: пустое поле «{spec.name_column}», пропуск."
            )
            continue
        locations = (
            parse_locations(row.get("location_id", ""))
            if spec.location_mode == "from_column"
            else []
        )
        if not locations:
            locations = [""]
        entity_id = row.get(spec.id_column or "", "").strip() or str(row_number)
        category = (
            normalize.balance_quotes(row.get(spec.category_column, ""))
            if spec.category_column
            else ""
        )
        niche = (
            normalize.balance_quotes(row.get(spec.niche_column, ""))
            if spec.niche_column
            else ""
        )
        row_hash = _hash(*(row.get(column, "") for column in table.headers))
        lines = [f"{spec.name_column}: {name}"]
        for column in table.headers:
            if column in {"__row__", spec.name_column}:
                continue
            if column in spec.exclude_from_text:
                continue
            value = row.get(column, "")
            if value:
                lines.append(f"{column}: {value}")
        for location in locations:
            metadata = _base_metadata(
                spec, table, source_file, revision, row_number, row_hash, ROW_CHUNK
            )
            metadata.update(
                {
                    "location_id": location,
                    "entity_id": entity_id,
                    "entity_name": name,
                    "category": category,
                    "niche": niche,
                    "status": status,
                }
            )
            chunks.append(
                ChunkRecord(
                    id=_chunk_id(
                        spec.key,
                        ROW_CHUNK,
                        f"{location}|{entity_id}|{row_number}",
                    ),
                    text=_prefix(
                        location,
                        table.title,
                        ID=entity_id,
                        Формат=category,
                    )
                    + "\n"
                    + "\n".join(lines),
                    metadata=_clean_metadata(metadata),
                )
            )
    return chunks, warnings


PUBLICATION_TEXT_LIMIT = 600


def _build_publications(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    revision: str,
) -> tuple[list[ChunkRecord], list[str]]:
    """Атомарные чанки реестра публикаций (лист 11)."""
    chunks: list[ChunkRecord] = []
    warnings: list[str] = []
    for offset, row in enumerate(table.rows):
        row_number = _row_number(row, table, offset)
        topic = normalize.balance_quotes(row.get("topic", ""))
        title = normalize.balance_quotes(row.get("title", ""))
        if not topic and not title:
            warnings.append(
                f"Строка {row_number}: пустые тема и заголовок, пропуск"
            )
            continue
        publication_id = row.get("publication_id", "")
        locations = parse_locations(row.get("location_id", "")) or [""]
        body = row.get("text", "")[:PUBLICATION_TEXT_LIMIT]

        lines = [f"Публикация: {title or topic}"]
        for column, label in (
            ("publication_id", "ID публикации"),
            ("date", "Дата"),
            ("published_at", "Опубликовано"),
            ("platform", "Платформа"),
            ("format", "Формат"),
            ("topic", "Тема"),
            ("hashtags", "Хештеги"),
            ("cta", "CTA"),
            ("visual_description", "Визуал"),
            ("status", "Статус"),
            ("source_mode", "Режим"),
            ("notes", "Заметки"),
        ):
            if row.get(column):
                lines.append(f"{label}: {row[column]}")
        if body:
            lines.append(f"Текст: {body}")

        row_hash = _hash(*(row.get(column, "") for column in table.headers))
        for location in locations:
            metadata = _base_metadata(
                spec, table, source_file, revision, row_number, row_hash, ROW_CHUNK,
            )
            metadata.update(
                {
                    "location_id": location,
                    "entity_id": publication_id,
                    "entity_name": title or topic,
                    "publication_id": publication_id,
                    "platform": row.get("platform", ""),
                    "format": row.get("format", ""),
                    "status": row.get("status", ""),
                    "published_at": row.get("published_at", ""),
                    "publication_date": row.get("date", ""),
                }
            )
            chunks.append(
                ChunkRecord(
                    id=_chunk_id(
                        spec.key,
                        ROW_CHUNK,
                        f"{location}|{publication_id or row_number}",
                    ),
                    text=_prefix(location, table.title)
                    + "\n"
                    + "\n".join(lines),
                    metadata=_clean_metadata(metadata),
                )
            )
    return chunks, warnings


def _dispatch_builders() -> dict[str, Callable[..., tuple[list[ChunkRecord], list[str]]]]:
    """Возвращает карту обработчиков: определяется после объявления функций."""
    return {
        "profile": _build_profile,
        "topics": _build_topics,
        "hashtags": _build_hashtags,
        "cta": _build_cta,
        "promotions": _build_promotions,
        "price": _build_price,
        "products": _build_products,
        "templates": _build_text_rows,
        "examples": _build_text_rows,
        "publications": _build_publications,
        "plans": _build_plans,
    }



def build_sheet_chunks(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    source_revision: str,
    *,
    location_index: LocationIndex | None = None,
) -> SheetBuild:
    """Собирает атомарные и агрегированные чанки для одного листа."""
    builder = _dispatch_builders().get(spec.key)
    if builder is None:
        raise ValueError(f"Нет обработчика для листа «{spec.key}».")
    if spec.locations_column:
        chunks, warnings = builder(
            table,
            spec,
            source_file,
            source_revision,
            location_index=location_index,
        )
    else:
        chunks, warnings = builder(table, spec, source_file, source_revision)
    chunks = [_with_content_hash(chunk) for chunk in chunks]
    return SheetBuild(
        title=table.title,
        sheet_key=spec.key,
        row_count=len(table.rows),
        content_hash=source_revision,
        chunks=tuple(chunks),
        warnings=tuple(warnings),
    )


def table_from_sheet(sheet, spec: SheetSpec) -> SheetTable | None:
    """Преобразует лист Excel в нормализованную таблицу по описанию листа."""
    from .excel_reader import (
        clean_text,
        detect_header_row,
        header_titles,
        last_filled_column,
        read_sheet_rows,
        trim_empty_rows,
    )

    rows = trim_empty_rows(read_sheet_rows(sheet))
    header_index = detect_header_row(rows, expected_titles=spec.required_columns)
    if header_index is None:
        return None

    headers = tuple(
        header_titles(rows[header_index], last_filled_column(rows))
    )
    records: list[dict[str, str]] = []
    for offset, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        record = {
            header: clean_text(row[index]) if index < len(row) else ""
            for index, header in enumerate(headers)
        }
        if not any(record.values()):
            continue
        record["__row__"] = str(offset)
        records.append(record)
    return SheetTable(
        title=sheet.title,
        headers=headers,
        rows=tuple(records),
        first_data_row=header_index + 2,
    )




def _build_plans(
    table: SheetTable,
    spec: SheetSpec,
    source_file: str,
    revision: str,
) -> tuple[list[ChunkRecord], list[str]]:
    """Атомарные чанки контент-планов (лист 12) и сводка по плану."""
    chunks: list[ChunkRecord] = []
    warnings: list[str] = []
    aggregates: list[_AggregateItem] = []
    for offset, row in enumerate(table.rows):
        row_number = _row_number(row, table, offset)
        plan_id = row.get("plan_id", "")
        topic = normalize.balance_quotes(row.get("topic", ""))
        if not plan_id or not topic:
            warnings.append(f"Строка {row_number}: нет plan_id или темы, пропуск")
            continue
        locations = parse_locations(row.get("location_id", "")) or [""]
        free_slots = row.get("free_slots", "")

        lines = [f"План {plan_id}: {topic}"]
        for column, label in (
            ("period_start", "Период с"),
            ("period_end", "Период по"),
            ("date", "Дата"),
            ("day_of_week", "День недели"),
            ("format", "Формат"),
            ("idea", "Идея"),
            ("free_slots", "Свободные окошки"),
            ("status", "Статус"),
            ("publication_id", "Публикация"),
            ("notes", "Заметки"),
        ):
            if row.get(column):
                lines.append(f"{label}: {row[column]}")

        row_hash = _hash(*(row.get(column, "") for column in table.headers))
        for location in locations:
            metadata = _base_metadata(
                spec, table, source_file, revision, row_number, row_hash, ROW_CHUNK,
            )
            metadata.update(
                {
                    "location_id": location,
                    "entity_id": plan_id,
                    "entity_name": topic,
                    "category": row.get("format", ""),
                    "status": row.get("status", ""),
                    "plan_date": row.get("date", ""),
                    "free_slots": bool(free_slots.strip()),
                    "publication_id": row.get("publication_id", ""),
                }
            )
            chunks.append(
                ChunkRecord(
                    id=_chunk_id(
                        spec.key,
                        ROW_CHUNK,
                        f"{location}|{plan_id}|{row.get('date', '')}|{topic}",
                    ),
                    text=_prefix(
                        location,
                        table.title,
                        План=plan_id,
                        Формат=row.get("format", ""),
                    )
                    + "\n"
                    + "\n".join(lines),
                    metadata=_clean_metadata(metadata),
                )
            )

        period = "–".join(
            part
            for part in (row.get("period_start", ""), row.get("period_end", ""))
            if part
        )
        line = (
            f"- {row.get('date', '')} {row.get('day_of_week', '')} "
            f"{row.get('format', '')}: {topic}"
        )
        aggregates.append(
            _AggregateItem(
                group_key=plan_id,
                group_label=f"{plan_id} · {period}".strip(" ·"),
                line=" ".join(line.split()),
                content_hash=row_hash,
                extra={
                    "location_id": locations[0] if locations else "",
                    "category": row.get("format", ""),
                },
            )
        )
    chunks.extend(
        _build_aggregates(
            aggregates,
            spec=spec,
            table=table,
            source_file=source_file,
            revision=revision,
            entity_prefix="План: ",
        )
    )
    return chunks, warnings


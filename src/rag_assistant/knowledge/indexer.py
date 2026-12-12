"""Инкрементальная индексация Excel-базы знаний в отдельную коллекцию ChromaDB."""

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook

from ..config import KNOWLEDGE_COLLECTION
from ..vector_store import embed_texts, get_collection
from .chunk_builder import (
    ChunkRecord,
    SheetBuild,
    SheetTable,
    build_sheet_chunks,
    table_from_sheet,
)
from .location_aliases import LocationIndex, extend_with_rows, load_location_index
from .manifest import (
    KnowledgeManifest,
    SheetManifest,
    content_hash,
    load_manifest,
    save_manifest,
    utc_now,
)
from .sheet_specs import find_spec, is_pending_sheet


@dataclass(frozen=True)
class SheetStats:
    """Сводка по одному проиндексированному листу."""

    title: str
    sheet_key: str
    rows: int
    row_chunks: int
    aggregate_chunks: int
    content_hash: str
    warnings: tuple[str, ...] = ()

    @property
    def chunks(self) -> int:
        return self.row_chunks + self.aggregate_chunks


@dataclass(frozen=True)
class IndexResult:
    """Итог индексации базы знаний."""

    source_file: str
    knowledge_version: str
    changed: bool
    embedded: int
    unchanged: int
    deleted: int
    sheets: tuple[SheetStats, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    skipped_sheets: tuple[str, ...] = field(default_factory=tuple)

    @property
    def total_rows(self) -> int:
        return sum(sheet.rows for sheet in self.sheets)

    @property
    def total_chunks(self) -> int:
        return sum(sheet.chunks for sheet in self.sheets)

    @property
    def row_chunks(self) -> int:
        return sum(sheet.row_chunks for sheet in self.sheets)

    @property
    def aggregate_chunks(self) -> int:
        return sum(sheet.aggregate_chunks for sheet in self.sheets)


def file_sha256(path: Path) -> str:
    """SHA-256 файла: хранится для аудита, но не используется как ревизия."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _table_content_hash(headers: Sequence[str], rows: Sequence[dict[str, str]]) -> str:
    values = list(headers)
    for row in rows:
        values.extend(row.get(header, "") for header in headers)
    return content_hash(values)


def _sheet_stats(build: SheetBuild) -> SheetStats:
    return SheetStats(
        title=build.title,
        sheet_key=build.sheet_key,
        rows=build.row_count,
        row_chunks=build.row_chunks,
        aggregate_chunks=build.aggregate_chunks,
        content_hash=build.content_hash,
        warnings=build.warnings,
    )


def prepare_index(
    path: Path,
    source_file: str | None = None,
    *,
    policy_dir: Path | None = None,
) -> tuple[list[SheetBuild], KnowledgeManifest, list[str], list[str]]:
    """Собирает чанки и манифест без обращения к ChromaDB и API эмбеддингов."""
    path = Path(path)
    source_name = source_file or path.name
    builds, warnings, skipped, _pending = collect_builds(
        path, source_name, policy_dir=policy_dir
    )
    chunks = [chunk for build in builds for chunk in build.chunks]
    if not chunks:
        raise ValueError(
            "В базе знаний не найдено ни одного чанка: проверьте структуру листов."
        )
    manifest = KnowledgeManifest(
        source_file=source_name,
        source_sha256=file_sha256(path),
        indexed_at=utc_now(),
        chunks_hash=content_hash(
            sorted(
                f"{chunk.id}:{chunk.metadata['content_hash']}" for chunk in chunks
            )
        ),
        sheets={
            build.sheet_key: SheetManifest(
                title=build.title,
                sheet_key=build.sheet_key,
                rows=build.row_count,
                chunks=len(build.chunks),
                content_hash=build.content_hash,
            )
            for build in builds
        },
    )
    return builds, manifest, warnings, skipped
def _build_location_index(
    policy_dir: Path | None,
    tables: Sequence[tuple[object, SheetTable]],
) -> LocationIndex:
    """Собирает индекс локаций из политики и листа профиля."""
    index = load_location_index(policy_dir)
    profile_rows: Sequence[dict[str, str]] = ()
    for spec, table in tables:
        if getattr(spec, "key", "") == "profile":
            profile_rows = table.rows
            break
    return extend_with_rows(index, profile_rows)


def collect_builds(
    path: Path,
    source_file: str,
    *,
    policy_dir: Path | None = None,
) -> tuple[list[SheetBuild], list[str], list[str], list[str]]:
    """Читает книгу и собирает чанки по всем описанным листам.

    Возвращает сборки, предупреждения, пропущенные и зарезервированные листы.
    """
    workbook = load_workbook(path, read_only=True, data_only=True)
    builds: list[SheetBuild] = []
    warnings: list[str] = []
    skipped: list[str] = []
    pending: list[str] = []
    prepared: list[tuple[object, SheetTable]] = []
    try:
        for sheet in workbook.worksheets:
            spec = find_spec(sheet.title)
            if spec is None:
                if is_pending_sheet(sheet.title):
                    pending.append(sheet.title)
                    warnings.append(
                        f"Лист «{sheet.title}» пустой и зарезервирован: "
                        "индексация пропущена, данные можно добавить позже."
                    )
                else:
                    warnings.append(
                        f"Лист «{sheet.title}» не описан в sheet_specs: пропущен."
                    )
                skipped.append(sheet.title)
                continue
            if not spec.index_for_knowledge:
                skipped.append(sheet.title)
                warnings.append(
                    f"Лист «{sheet.title}»: операционная таблица публикаций, "
                    "в базу знаний не индексируется."
                )
                continue
            table = table_from_sheet(sheet, spec)
            if table is None:
                skipped.append(sheet.title)
                warnings.append(
                    f"Лист «{sheet.title}»: не найдена строка заголовка, пропущен."
                )
                continue
            if not table.rows:
                skipped.append(sheet.title)
                warnings.append(
                    f"Лист «{sheet.title}»: нет строк данных, индексация пропущена."
                )
                continue
            prepared.append((spec, table))
    finally:
        workbook.close()

    location_index = _build_location_index(policy_dir, prepared)
    warnings.extend(location_index.warnings)
    for spec, table in prepared:
        revision = _table_content_hash(table.headers, table.rows)
        build = build_sheet_chunks(
            table,
            spec,
            source_file,
            revision,
            location_index=location_index,
        )
        builds.append(build)
        warnings.extend(
            f"«{table.title}»: {warning}" for warning in build.warnings
        )
    return builds, warnings, skipped, pending


def _existing_state(collection) -> tuple[list[str], dict[str, dict]]:
    existing = collection.get(include=["metadatas"])
    ids = list(existing.get("ids") or [])
    metadatas = existing.get("metadatas") or []
    mapping = {
        chunk_id: dict(metadata or {})
        for chunk_id, metadata in zip(ids, metadatas)
    }
    return ids, mapping



def describe_index(
    path: Path,
    source_file: str | None = None,
    *,
    policy_dir: Path | None = None,
) -> IndexResult:
    """Описывает базу знаний без записи в ChromaDB и без эмбеддингов."""
    builds, manifest, warnings, skipped = prepare_index(
        path, source_file, policy_dir=policy_dir
    )
    return IndexResult(
        source_file=manifest.source_file,
        knowledge_version=manifest.knowledge_version,
        changed=False,
        embedded=0,
        unchanged=0,
        deleted=0,
        sheets=tuple(_sheet_stats(build) for build in builds),
        warnings=tuple(warnings),
        skipped_sheets=tuple(skipped),
    )


def index_knowledge(
    path: Path,
    *,
    source_file: str | None = None,
    collection=None,
    manifest_path: Path | None = None,
    embed: Callable[[Sequence[str]], list[list[float]]] | None = None,
    batch_size: int = 64,
    force: bool = False,
    policy_dir: Path | None = None,
) -> IndexResult:
    """Индексирует базу знаний, обновляя только изменившиеся строки."""
    path = Path(path)
    if batch_size < 1:
        raise ValueError("Размер пакета эмбеддингов должен быть положительным.")
    builds, manifest, warnings, skipped = prepare_index(
        path, source_file, policy_dir=policy_dir
    )
    source_name = manifest.source_file
    chunks: list[ChunkRecord] = [chunk for build in builds for chunk in build.chunks]

    store = (
        collection
        if collection is not None
        else get_collection(KNOWLEDGE_COLLECTION)
    )
    previous = load_manifest(manifest_path)
    result_sheets = tuple(_sheet_stats(build) for build in builds)

    if (
        not force
        and previous is not None
        and previous.knowledge_version == manifest.knowledge_version
        and store.count() > 0
    ):
        save_manifest(manifest, manifest_path)
        return IndexResult(
            source_file=source_name,
            knowledge_version=manifest.knowledge_version,
            changed=False,
            embedded=0,
            unchanged=len(chunks),
            deleted=0,
            sheets=result_sheets,
            warnings=tuple(warnings),
            skipped_sheets=tuple(skipped),
        )

    existing_ids, existing_metadata = _existing_state(store)
    desired = {chunk.id: chunk for chunk in chunks}
    to_embed = [
        chunk
        for chunk in chunks
        if existing_metadata.get(chunk.id, {}).get("content_hash")
        != chunk.metadata["content_hash"]
    ]
    if force:
        to_embed = list(chunks)
    stale_ids = [chunk_id for chunk_id in existing_ids if chunk_id not in desired]

    embed_fn = embed if embed is not None else embed_texts
    embedded = 0
    if to_embed:
        vectors: list[list[float]] = []
        for start in range(0, len(to_embed), batch_size):
            batch = to_embed[start : start + batch_size]
            vectors.extend(embed_fn([chunk.text for chunk in batch]))
        if len(vectors) != len(to_embed):
            raise RuntimeError(
                "Количество эмбеддингов не совпадает с количеством изменённых чанков."
            )
        store.upsert(
            ids=[chunk.id for chunk in to_embed],
            documents=[chunk.text for chunk in to_embed],
            metadatas=[chunk.metadata for chunk in to_embed],
            embeddings=vectors,
        )
        embedded = len(to_embed)
    if stale_ids:
        store.delete(ids=stale_ids)

    save_manifest(manifest, manifest_path)
    return IndexResult(
        source_file=source_name,
        knowledge_version=manifest.knowledge_version,
        changed=bool(embedded or stale_ids),
        embedded=embedded,
        unchanged=len(chunks) - embedded,
        deleted=len(stale_ids),
        sheets=result_sheets,
        warnings=tuple(warnings),
        skipped_sheets=tuple(skipped),
    )


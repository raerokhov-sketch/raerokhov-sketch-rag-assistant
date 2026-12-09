"""Загрузка текстовых документов и индексация чанков в ChromaDB."""

import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path

import chromadb
from chromadb.errors import InternalError, InvalidCollectionException

from .chunking import SUPPORTED_SUFFIXES, chunks_for_file, iter_document_files
from .config import CHROMA_COLLECTION, CHROMA_DIR, RAW_DATA_DIR
from .vector_store import embed_texts

UPSERT_BATCH_SIZE = 50
UPSERT_RETRY_DELAYS = (1.0, 2.0, 4.0)
UPSERT_PAUSE = 0.2
FRESHNESS_PAGE_SIZE = 500

def _chunk_id(source: str, chunk_index: int) -> str:
    identity = f"{source}:{chunk_index}".encode("utf-8")
    return hashlib.sha256(identity).hexdigest()


def _recreate_collection():
    """Удаляет коллекцию и создаёт её заново, чтобы пересобрать HNSW-индекс."""
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    try:
        client.delete_collection(name=CHROMA_COLLECTION)
    except ValueError:
        pass
    return client.create_collection(
        name=CHROMA_COLLECTION,
        metadata={"hnsw:space": "cosine"},
    )


def _upsert_in_batches(
    collection,
    ids: list[str],
    documents: list[str],
    metadatas: list[dict[str, str | int]],
    embeddings: list[list[float]],
) -> None:
    """Записывает чанки пакетами с паузами и повторами при сбоях ChromaDB."""
    total = len(ids)
    for start in range(0, total, UPSERT_BATCH_SIZE):
        end = min(start + UPSERT_BATCH_SIZE, total)
        batch_number = start // UPSERT_BATCH_SIZE + 1
        batch = {
            "ids": ids[start:end],
            "documents": documents[start:end],
            "metadatas": metadatas[start:end],
            "embeddings": embeddings[start:end],
        }
        for attempt in range(len(UPSERT_RETRY_DELAYS) + 1):
            try:
                collection.upsert(**batch)
                break
            except InternalError as exc:
                if attempt >= len(UPSERT_RETRY_DELAYS):
                    raise RuntimeError(
                        f"ChromaDB не приняла батч {batch_number} "
                        f"(чанки {start + 1}–{end} из {total}): {exc}. "
                        f"До сбоя записано чанков: {start}. "
                        "Индексация остановлена, уже добавленные чанки сохранены. "
                        "Повторный запуск пересоберёт коллекцию с нуля."
                    ) from exc
                delay = UPSERT_RETRY_DELAYS[attempt]
                print(
                    f"ChromaDB: ошибка батча {batch_number} "
                    f"(чанки {start + 1}–{end}), повтор через {delay:.0f} с: {exc}"
                )
                time.sleep(delay)
        time.sleep(UPSERT_PAUSE)


def ingest_documents(
    source_dir: Path = RAW_DATA_DIR,
    batch_size: int = 100,
) -> int:
    """Индексирует поддерживаемые файлы; возвращает число сохранённых чанков.

    Коллекция ``documents`` каждый раз пересоздаётся целиком: это исключает
    частичные удаления и гарантирует согласованность HNSW-индекса.
    """
    source_dir = Path(source_dir)
    if batch_size < 1:
        raise ValueError("Размер пакета эмбеддингов должен быть положительным.")
    if not source_dir.is_dir():
        raise FileNotFoundError(f"Папка с исходными документами не найдена: {source_dir}")

    files = iter_document_files(source_dir)
    if not files:
        raise ValueError(
            f"В {source_dir} нет файлов поддерживаемых форматов: "
            f"{', '.join(sorted(SUPPORTED_SUFFIXES))}."
        )

    documents: list[str] = []
    metadatas: list[dict[str, str | int]] = []
    ids: list[str] = []
    source_hashes: dict[str, str] = {}
    source_paths: dict[str, Path] = {}
    for path in files:
        source = path.relative_to(source_dir).as_posix()
        contents = path.read_bytes()
        source_hashes[source] = hashlib.sha256(contents).hexdigest()
        source_paths[source] = path

    for path in files:
        source = path.relative_to(source_dir).as_posix()
        for chunk_index, chunk in enumerate(chunks_for_file(path)):
            documents.append(chunk)
            metadatas.append(
                {
                    "source": source,
                    "chunk_index": chunk_index,
                    "content_hash": source_hashes[source],
                }
            )
            ids.append(_chunk_id(source, chunk_index))

    if not documents:
        raise ValueError("В исходных файлах не найден текст для индексации.")

    embeddings: list[list[float]] = []
    for start in range(0, len(documents), batch_size):
        embeddings.extend(embed_texts(documents[start : start + batch_size]))
    if len(embeddings) != len(documents):
        raise RuntimeError(
            "Количество полученных эмбеддингов не совпадает с количеством чанков."
        )

    collection = _recreate_collection()
    _upsert_in_batches(collection, ids, documents, metadatas, embeddings)
    return len(documents)


@dataclass
class _IndexedSource:
    """Состояние источника в индексе: хеши файла и число чанков."""

    hashes: set[str] = field(default_factory=set)
    chunks: int = 0


def _indexed_sources(collection=None) -> dict[str, _IndexedSource]:
    """Собирает по источникам хеши и число чанков из коллекции ``documents``."""
    if collection is None:
        client = chromadb.PersistentClient(path=str(CHROMA_DIR))
        try:
            collection = client.get_collection(CHROMA_COLLECTION)
        except (ValueError, InvalidCollectionException):
            return {}

    state: dict[str, _IndexedSource] = {}
    offset = 0
    while True:
        batch = collection.get(
            include=["metadatas"],
            limit=FRESHNESS_PAGE_SIZE,
            offset=offset,
        )
        metadatas = batch.get("metadatas") or []
        for metadata in metadatas:
            if not metadata:
                continue
            source = str(metadata.get("source", "")).strip()
            if not source:
                continue
            entry = state.setdefault(source, _IndexedSource())
            entry.chunks += 1
            content_hash = str(metadata.get("content_hash", "")).strip()
            if content_hash:
                entry.hashes.add(content_hash)
        if len(metadatas) < FRESHNESS_PAGE_SIZE:
            break
        offset += len(metadatas)
    return state


def get_index_freshness(
    source_dir: Path = RAW_DATA_DIR,
    collection=None,
) -> dict[str, object]:
    """Сравнивает файлы папки с метаданными чанков коллекции ``documents``.

    Для каждого поддерживаемого файла считается SHA-256 содержимого и число
    ожидаемых чанков. Источник считается свежим, если в индексе есть его чанки,
    все они записаны с текущим хешем файла и их столько же, сколько даёт текущее
    разбиение. Файлы без чанков (пустые) не влияют на актуальность: индексировать
    в них нечего.

    ``is_fresh`` истинно только при отсутствии устаревших и отсутствующих
    источников и при совпадении общего числа чанков в индексе с ожидаемым.
    """
    source_dir = Path(source_dir)
    if not source_dir.is_dir():
        raise FileNotFoundError(
            f"Папка с исходными документами не найдена: {source_dir}"
        )

    files = iter_document_files(source_dir)
    indexed = _indexed_sources(collection)

    total_files = 0
    fresh_files = 0
    expected_chunks = 0
    stale_sources: list[str] = []
    missing_sources: list[str] = []
    on_disk: set[str] = set()

    for path in files:
        source = path.relative_to(source_dir).as_posix()
        on_disk.add(source)
        total_files += 1
        current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            expected = len(chunks_for_file(path))
        except Exception:
            # Повреждённый файл не должен ломать проверку свежести: сообщаем
            # о нём как об отсутствующем в индексе источнике.
            missing_sources.append(source)
            continue
        expected_chunks += expected

        entry = indexed.get(source)
        if expected == 0 and entry is None:
            fresh_files += 1
            continue
        if entry is None or not entry.hashes or entry.chunks == 0:
            missing_sources.append(source)
            continue
        if (
            entry.chunks == expected
            and len(entry.hashes) == 1
            and current_hash in entry.hashes
        ):
            fresh_files += 1
        else:
            stale_sources.append(source)

    # Чанки источников, которых больше нет на диске, — устаревшие записи индекса.
    stale_sources.extend(sorted(set(indexed) - on_disk))
    stale_sources.sort()
    missing_sources.sort()

    indexed_chunks = sum(entry.chunks for entry in indexed.values())
    is_fresh = (
        total_files > 0
        and not stale_sources
        and not missing_sources
        and indexed_chunks == expected_chunks
    )
    return {
        "total_files": total_files,
        "fresh_files": fresh_files,
        "stale_files": len(stale_sources),
        "missing_files": len(missing_sources),
        "stale_sources": stale_sources,
        "missing_sources": missing_sources,
        "indexed_chunks": indexed_chunks,
        "expected_chunks": expected_chunks,
        "is_fresh": is_fresh,
    }


if __name__ == "__main__":
    indexed_count = ingest_documents()
    print(f"Проиндексировано чанков: {indexed_count}")

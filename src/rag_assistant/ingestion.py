"""Загрузка текстовых документов и индексация чанков в ChromaDB."""

import hashlib
import time
from pathlib import Path

import chromadb
from chromadb.errors import InternalError

from .chunking import SUPPORTED_SUFFIXES, chunks_for_file, iter_document_files
from .config import CHROMA_COLLECTION, CHROMA_DIR, RAW_DATA_DIR
from .vector_store import embed_texts

UPSERT_BATCH_SIZE = 50
UPSERT_RETRY_DELAYS = (1.0, 2.0, 4.0)
UPSERT_PAUSE = 0.2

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


if __name__ == "__main__":
    indexed_count = ingest_documents()
    print(f"Проиндексировано чанков: {indexed_count}")

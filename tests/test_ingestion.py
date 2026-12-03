import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rag_assistant.chunking import chunks_for_file
from rag_assistant.ingestion import ingest_documents


class IngestDocumentsTests(unittest.TestCase):
    def test_recreates_collection_and_indexes_all_chunks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            source_dir = Path(temporary_directory) / "raw"
            source_dir.mkdir()
            (source_dir / "guide.txt").write_text(
                " ".join(f"Слово{index}." for index in range(150)),
                encoding="utf-8",
            )
            (source_dir / "notes.txt").write_text(
                " ".join(f"Заметка{index}." for index in range(150)),
                encoding="utf-8",
            )
            expected = {
                path.relative_to(source_dir).as_posix(): chunks_for_file(path)
                for path in sorted(source_dir.glob("*.txt"))
            }
            expected_count = sum(len(chunks) for chunks in expected.values())
            collection = _FakeCollection()

            with (
                patch(
                    "rag_assistant.ingestion.embed_texts",
                    side_effect=lambda texts: [[0.1] for _ in texts],
                ),
                patch(
                    "rag_assistant.ingestion._recreate_collection",
                    return_value=collection,
                ) as recreate,
            ):
                count = ingest_documents(source_dir)

        recreate.assert_called_once_with()
        self.assertEqual(count, expected_count)
        self.assertEqual(len(collection.upserted["ids"]), expected_count)
        self.assertEqual(len(set(collection.upserted["ids"])), expected_count)
        self.assertEqual(
            collection.upserted["documents"],
            [chunk for source in sorted(expected) for chunk in expected[source]],
        )
        self.assertEqual(
            [metadata["source"] for metadata in collection.upserted["metadatas"]],
            [
                source
                for source in sorted(expected)
                for _chunk in expected[source]
            ],
        )
        chunk_indexes: dict[str, list[int]] = {}
        for metadata in collection.upserted["metadatas"]:
            chunk_indexes.setdefault(metadata["source"], []).append(
                metadata["chunk_index"]
            )
        for source, chunks in expected.items():
            self.assertEqual(chunk_indexes[source], list(range(len(chunks))))

    def test_recreates_collection_on_every_run(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            source_dir = Path(temporary_directory) / "raw"
            source_dir.mkdir()
            (source_dir / "guide.txt").write_text(
                "Повторная индексация файла. " * 20,
                encoding="utf-8",
            )
            collection = _FakeCollection()

            with (
                patch(
                    "rag_assistant.ingestion.embed_texts",
                    side_effect=lambda texts: [[0.1] for _ in texts],
                ),
                patch(
                    "rag_assistant.ingestion._recreate_collection",
                    return_value=collection,
                ) as recreate,
            ):
                first_count = ingest_documents(source_dir)
                second_count = ingest_documents(source_dir)

        self.assertEqual(recreate.call_count, 2)
        self.assertGreater(first_count, 0)
        self.assertEqual(first_count, second_count)
        self.assertEqual(len(collection.upserted["ids"]), first_count + second_count)

    def test_rejects_directory_without_supported_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            with self.assertRaises(ValueError):
                ingest_documents(Path(temporary_directory))


class _FakeCollection:
    """Коллекция без get/delete: их вызов означал бы частичное чтение или удаление."""

    def __init__(self) -> None:
        self.upserted: dict[str, list] = {
            "ids": [],
            "documents": [],
            "metadatas": [],
            "embeddings": [],
        }

    def upsert(self, **kwargs: list) -> None:
        for key, value in kwargs.items():
            self.upserted[key].extend(value)


if __name__ == "__main__":
    unittest.main()

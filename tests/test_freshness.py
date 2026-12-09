import hashlib
import tempfile
import unittest
from pathlib import Path

from rag_assistant.chunking import chunks_for_file
from rag_assistant.cli import format_freshness_report
from rag_assistant.ingestion import get_index_freshness


def _write_text(path: Path, prefix: str, words: int = 120) -> None:
    path.write_text(
        " ".join(f"{prefix}{index}." for index in range(words)),
        encoding="utf-8",
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _chunks(path: Path) -> int:
    return len(chunks_for_file(path))


def _indexed(**sources: tuple[str, int]) -> list[dict[str, object]]:
    """Собирает метаданные чанков в формате ``ingest_documents``."""
    metadatas: list[dict[str, object]] = []
    for source, (digest, chunks) in sources.items():
        for chunk_index in range(chunks):
            metadatas.append(
                {
                    "source": source,
                    "chunk_index": chunk_index,
                    "content_hash": digest,
                }
            )
    return metadatas


class _FakeCollection:
    """Коллекция только для чтения метаданных: запись в freshness не нужна."""

    def __init__(self, metadatas: list[dict[str, object]]) -> None:
        self.metadatas = metadatas

    def get(self, include=None, limit=None, offset=0) -> dict[str, object]:
        end = offset + limit if limit is not None else None
        return {"metadatas": [dict(item) for item in self.metadatas[offset:end]]}

    def count(self) -> int:
        return len(self.metadatas)


class IndexFreshnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.source_dir = Path(self._temporary.name) / "raw"
        self.source_dir.mkdir()
        self.guide = self.source_dir / "guide.txt"
        self.notes = self.source_dir / "notes.txt"
        _write_text(self.guide, "Слово")

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _freshness(self, metadatas: list[dict[str, object]]) -> dict[str, object]:
        return get_index_freshness(
            self.source_dir, collection=_FakeCollection(metadatas)
        )

    def test_matching_hashes_report_fresh_index(self) -> None:
        _write_text(self.notes, "Заметка")
        metadatas = _indexed(
            **{
                "guide.txt": (_sha256(self.guide), _chunks(self.guide)),
                "notes.txt": (_sha256(self.notes), _chunks(self.notes)),
            }
        )

        report = self._freshness(metadatas)

        self.assertTrue(report["is_fresh"])
        self.assertEqual(report["total_files"], 2)
        self.assertEqual(report["fresh_files"], 2)
        self.assertEqual(report["stale_files"], 0)
        self.assertEqual(report["missing_files"], 0)
        self.assertEqual(report["stale_sources"], [])
        self.assertEqual(report["missing_sources"], [])
        self.assertEqual(report["indexed_chunks"], report["expected_chunks"])
        self.assertGreater(int(report["expected_chunks"]), 0)

    def test_changed_file_is_stale(self) -> None:
        old_hash = _sha256(self.guide)
        chunks = _chunks(self.guide)
        _write_text(self.guide, "Правка")

        report = self._freshness(
            _indexed(**{"guide.txt": (old_hash, chunks)})
        )

        self.assertFalse(report["is_fresh"])
        self.assertEqual(report["stale_sources"], ["guide.txt"])
        self.assertEqual(report["stale_files"], 1)
        self.assertEqual(report["missing_sources"], [])

    def test_file_absent_from_index_is_missing(self) -> None:
        _write_text(self.notes, "Заметка")

        report = self._freshness(
            _indexed(**{"guide.txt": (_sha256(self.guide), _chunks(self.guide))})
        )

        self.assertFalse(report["is_fresh"])
        self.assertEqual(report["missing_sources"], ["notes.txt"])
        self.assertEqual(report["missing_files"], 1)
        self.assertEqual(report["stale_sources"], [])

    def test_source_without_chunks_is_missing(self) -> None:
        _write_text(self.notes, "Заметка")
        metadatas = _indexed(
            **{"guide.txt": (_sha256(self.guide), _chunks(self.guide))}
        )
        # Запись есть, но у неё нет content_hash: валидных чанков у файла нет.
        metadatas.append({"source": "notes.txt", "chunk_index": 0, "content_hash": ""})

        report = self._freshness(metadatas)

        self.assertFalse(report["is_fresh"])
        self.assertEqual(report["missing_sources"], ["notes.txt"])
        self.assertEqual(report["stale_sources"], [])

    def test_empty_index_reports_every_file_missing(self) -> None:
        report = self._freshness([])

        self.assertFalse(report["is_fresh"])
        self.assertEqual(report["missing_sources"], ["guide.txt"])
        self.assertEqual(report["indexed_chunks"], 0)


class FreshnessReportTests(unittest.TestCase):
    def test_report_lists_sources_and_ingest_hint(self) -> None:
        text = format_freshness_report(
            {
                "is_fresh": False,
                "indexed_chunks": 10,
                "expected_chunks": 12,
                "total_files": 3,
                "fresh_files": 1,
                "stale_files": 1,
                "missing_files": 1,
                "stale_sources": ["google/base.xlsx"],
                "missing_sources": ["google/brief.md"],
            }
        )

        self.assertIn("Индекс актуален: нет", text)
        self.assertIn("Проиндексировано чанков: 10", text)
        self.assertIn("Ожидается чанков: 12", text)
        self.assertIn("Устаревшие файлы:\n  - google/base.xlsx", text)
        self.assertIn("Отсутствующие в индексе файлы:\n  - google/brief.md", text)
        self.assertIn("Запустите: python -m rag_assistant ingest", text)

    def test_fresh_report_has_no_hint(self) -> None:
        text = format_freshness_report(
            {
                "is_fresh": True,
                "indexed_chunks": 5,
                "expected_chunks": 5,
                "total_files": 1,
                "fresh_files": 1,
                "stale_files": 0,
                "missing_files": 0,
                "stale_sources": [],
                "missing_sources": [],
            }
        )

        self.assertIn("Индекс актуален: да", text)
        self.assertNotIn("Запустите:", text)


if __name__ == "__main__":
    unittest.main()

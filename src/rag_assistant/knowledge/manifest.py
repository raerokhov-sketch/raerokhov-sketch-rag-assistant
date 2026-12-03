"""Манифест версии базы знаний и его сохранение."""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ..config import KNOWLEDGE_DIR, SCHEMA_VERSION

MANIFEST_FILENAME = "manifest.json"


@dataclass(frozen=True)
class SheetManifest:
    """Сведения о проиндексированном листе."""

    title: str
    sheet_key: str
    rows: int
    chunks: int
    content_hash: str

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "sheet_key": self.sheet_key,
            "rows": self.rows,
            "chunks": self.chunks,
            "content_hash": self.content_hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "SheetManifest":
        return cls(
            title=str(data.get("title", "")),
            sheet_key=str(data.get("sheet_key", "")),
            rows=int(data.get("rows", 0)),
            chunks=int(data.get("chunks", 0)),
            content_hash=str(data.get("content_hash", "")),
        )


@dataclass(frozen=True)
class KnowledgeManifest:
    """Версия базы знаний: какие листы и с каким содержимым проиндексированы."""

    source_file: str
    source_sha256: str
    indexed_at: str
    sheets: dict[str, SheetManifest] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION
    chunks_hash: str = ""

    @property
    def knowledge_version(self) -> str:
        """Хеш содержимого базы: не зависит от времени синка и байтов xlsx."""
        payload = {
            "schema_version": self.schema_version,
            "chunks_hash": self.chunks_hash,
            "sheets": {
                key: sheet.content_hash for key, sheet in sorted(self.sheets.items())
            },
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @property
    def total_rows(self) -> int:
        return sum(sheet.rows for sheet in self.sheets.values())

    @property
    def total_chunks(self) -> int:
        return sum(sheet.chunks for sheet in self.sheets.values())

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "source_file": self.source_file,
            "source_sha256": self.source_sha256,
            "indexed_at": self.indexed_at,
            "knowledge_version": self.knowledge_version,
            "chunks_hash": self.chunks_hash,
            "sheets": {key: value.to_dict() for key, value in self.sheets.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "KnowledgeManifest":
        raw_sheets = data.get("sheets") or {}
        sheets = {
            str(key): SheetManifest.from_dict(value)
            for key, value in dict(raw_sheets).items()
        }
        return cls(
            source_file=str(data.get("source_file", "")),
            source_sha256=str(data.get("source_sha256", "")),
            indexed_at=str(data.get("indexed_at", "")),
            sheets=sheets,
            schema_version=int(data.get("schema_version", SCHEMA_VERSION)),
            chunks_hash=str(data.get("chunks_hash", "")),
        )


def utc_now() -> str:
    """Текущее время в ISO-формате (UTC)."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def default_manifest_path() -> Path:
    return KNOWLEDGE_DIR / MANIFEST_FILENAME


def load_manifest(path: Path | None = None) -> KnowledgeManifest | None:
    """Читает манифест; возвращает None, если файла ещё нет."""
    manifest_path = Path(path) if path is not None else default_manifest_path()
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return KnowledgeManifest.from_dict(data)


def save_manifest(
    manifest: KnowledgeManifest,
    path: Path | None = None,
) -> Path:
    """Сохраняет манифест атомарно и возвращает путь к файлу."""
    manifest_path = Path(path) if path is not None else default_manifest_path()
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = manifest_path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(manifest_path)
    return manifest_path


def content_hash(values: list[str]) -> str:
    """Хеш нормализованного содержимого строки или листа."""
    return hashlib.sha256("\u001f".join(values).encode("utf-8")).hexdigest()

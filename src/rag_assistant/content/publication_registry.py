"""Реестр публикаций в Telegram-канал (JSON) и статус публикации в черновике.

Реестр живёт в ``output/publications/publication_registry.json``: по каждому
``publication_id`` хранится статус «Опубликован» / «Опубликован частично»,
дата-время по Москве, маскированный chat_id, отправленные шаги (``photo``,
``text:1``…), message_id и ссылка на пост для публичного канала. Частичная
отправка запоминает уже ушедшие шаги, поэтому повтор досылает только
недостающее, а полностью опубликованный черновик повторно не отправляется.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..config import PROJECT_ROOT
from .drafts import POST_DRAFTS_DIR

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
REGISTRY_FILENAME = "publication_registry.json"
DEFAULT_REGISTRY_DIR = PROJECT_ROOT / "output" / "publications"
DEFAULT_REGISTRY_PATH = DEFAULT_REGISTRY_DIR / REGISTRY_FILENAME

PUBLICATION_STATUS_PUBLISHED = "Опубликован"
PUBLICATION_STATUS_PARTIAL = "Опубликован частично"


@dataclass(frozen=True)
class PublicationRecord:
    """Запись реестра о публикации черновика в канал."""

    publication_id: str
    location_id: str
    status: str
    published_at: str
    chat_id_masked: str = ""
    channel_title: str = ""
    steps: tuple[str, ...] = ()
    message_ids: tuple[int, ...] = ()
    post_url: str = ""
    description: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "publication_id": self.publication_id,
            "location_id": self.location_id,
            "status": self.status,
            "published_at": self.published_at,
            "chat_id_masked": self.chat_id_masked,
            "channel_title": self.channel_title,
            "steps": list(self.steps),
            "message_ids": list(self.message_ids),
            "post_url": self.post_url,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> "PublicationRecord":
        steps = data.get("steps") or ()
        message_ids = data.get("message_ids") or ()
        return cls(
            publication_id=str(data.get("publication_id", "")),
            location_id=str(data.get("location_id", "")),
            status=str(data.get("status", "")),
            published_at=str(data.get("published_at", "")),
            chat_id_masked=str(data.get("chat_id_masked", "") or ""),
            channel_title=str(data.get("channel_title", "") or ""),
            steps=tuple(str(item) for item in steps if str(item)),
            message_ids=tuple(
                int(item) for item in message_ids if str(item).lstrip("-").isdigit()
            ),
            post_url=str(data.get("post_url", "") or ""),
            description=str(data.get("description", "") or ""),
        )


class PublicationRegistry:
    """Читает и пишет JSON-реестр публикаций; повреждённый файл не ломает бота."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_REGISTRY_PATH

    # --- чтение -----------------------------------------------------------

    def _read(self) -> dict[str, dict]:
        if not self.path.is_file():
            return {}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — битый реестр не должен ломать старт
            logger.warning("Реестр публикаций не прочитан как JSON.", exc_info=True)
            return {}
        records = payload.get("publications") if isinstance(payload, dict) else None
        if not isinstance(records, dict):
            return {}
        return {
            str(key): value for key, value in records.items() if isinstance(value, dict)
        }

    def get(self, publication_id: str) -> PublicationRecord | None:
        """Запись по ``publication_id`` или ``None``."""
        key = str(publication_id or "").strip()
        if not key:
            return None
        payload = self._read().get(key)
        return PublicationRecord.from_dict(payload) if payload else None

    def is_published(self, publication_id: str) -> bool:
        """True, если черновик уже полностью опубликован."""
        record = self.get(publication_id)
        return record is not None and record.status == PUBLICATION_STATUS_PUBLISHED

    def completed_steps(self, publication_id: str) -> tuple[str, ...]:
        """Шаги, которые уже ушли в канал (для досылки недостающего)."""
        record = self.get(publication_id)
        return record.steps if record is not None else ()

    # --- запись -----------------------------------------------------------

    def save(self, record: PublicationRecord) -> PublicationRecord:
        """Сохраняет запись, не теряя остальные публикации."""
        records = self._read()
        records[record.publication_id] = record.to_dict()
        payload = {
            "schema_version": SCHEMA_VERSION,
            "publications": records,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return record


def update_draft_publication(
    record: PublicationRecord,
    *,
    directory: Path | str | None = None,
) -> Path | None:
    """Записывает статус публикации в JSON черновика.

    Верхнеуровневый ``status`` становится «Опубликован»/«Опубликован частично»,
    а дата-время, маскированный chat_id, message_id и ссылка — в блоке
    ``publication``. Если файла черновика нет, возвращается ``None``.
    """
    target_dir = Path(directory) if directory is not None else Path(POST_DRAFTS_DIR)
    path = target_dir / f"{record.publication_id}.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — испорченный JSON не блокирует публикацию
        logger.warning("Черновик %s не прочитан как JSON.", path.name, exc_info=True)
        return None
    if not isinstance(payload, dict):
        return None
    payload["status"] = record.status
    payload["publication"] = record.to_dict()
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path


"""Синхронизация файлов Google Drive с локальным кешем.

Скачивание идёт по хешу содержимого: если файл не изменился, повторной
обработки не будет. Если сети нет, но локальная копия уже сохранена,
используется она — работа не блокируется.
"""

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from ..config import DRIVE_CACHE_DIR
from .docx_reader import DocxParseError, docx_to_text
from .models import DownloadedFile
from .public_provider import DriveError, PublicDriveProvider

STATUS_UNCHANGED = "unchanged"
STATUS_DOWNLOADED = "downloaded"
STATUS_CACHED = "cached"
STATUS_TXT_FALLBACK = "txt-fallback"


@dataclass(frozen=True)
class SyncResult:
    """Результат синхронизации одного файла."""

    status: str
    path: Path
    sha256: str
    message: str

    @property
    def changed(self) -> bool:
        """True, если локальный файл был создан или обновлён."""
        return self.status in {
            STATUS_DOWNLOADED,
            STATUS_TXT_FALLBACK,
        }


def write_bytes_atomic(target: Path, content: bytes) -> None:
    """Атомарно записывает файл через временный ``.tmp`` рядом с целевым."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(f"{target.suffix}.tmp")
    temporary.write_bytes(content)
    os.replace(temporary, target)


def store_downloaded(
    target: Path,
    downloaded: DownloadedFile,
    label: str,
) -> SyncResult:
    """Сохраняет скачанный файл в кеш, если его содержимое изменилось.

    Общий хелпер для ``DriveSync`` и медиабанка: сравнение идёт по SHA-256
    содержимого, поэтому повторное скачивание не перезаписывает файл.
    """
    target = Path(target)
    current = file_sha256(target) if target.exists() else None
    if current == downloaded.sha256:
        return SyncResult(
            status=STATUS_UNCHANGED,
            path=target,
            sha256=current,
            message=f"{label}: изменений нет",
        )
    write_bytes_atomic(target, downloaded.content)
    return SyncResult(
        status=STATUS_DOWNLOADED,
        path=target,
        sha256=downloaded.sha256,
        message=f"{label}: скачан {target.name}",
    )


def file_sha256(path: Path) -> str:
    """Считает SHA-256 содержимого файла."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class DriveSync:
    """Скачивает файлы Drive в локальный кеш и следит за ревизиями."""

    def __init__(
        self,
        provider: PublicDriveProvider | None = None,
        cache_dir: Path = DRIVE_CACHE_DIR,
    ) -> None:
        self._provider = provider if provider is not None else PublicDriveProvider()
        self._cache_dir = Path(cache_dir)

    @property
    def cache_dir(self) -> Path:
        return self._cache_dir

    def sync_spreadsheet(self, file_id: str, filename: str) -> SyncResult:
        """Скачивает Google Sheets как xlsx, если содержимое изменилось."""
        target = self._cache_dir / filename
        try:
            downloaded = self._provider.export_spreadsheet_xlsx(file_id)
        except DriveError as exc:
            return self._use_cached(target, exc)
        return self._store(target, downloaded, "Таблица Google Sheets")

    def sync_document(self, file_id: str, base_name: str) -> SyncResult:
        """Скачивает Google Docs как docx и сохраняет текст рядом в .md.

        Если docx недоступен или не парсится, используется текстовый экспорт.
        """
        docx_target = self._cache_dir / f"{base_name}.docx"
        text_target = self._cache_dir / f"{base_name}.md"
        try:
            downloaded = self._provider.export_document_docx(file_id)
            text = docx_to_text(downloaded.content)
        except (DriveError, DocxParseError) as exc:
            return self._document_txt_fallback(file_id, base_name, exc)

        result = self._store(docx_target, downloaded, "Документ Google Docs")
        self._write_text(text_target, text)
        return SyncResult(
            status=result.status,
            path=text_target,
            sha256=result.sha256,
            message=f"{result.message}; текст сохранён в {text_target.name}",
        )

    def _document_txt_fallback(
        self,
        file_id: str,
        base_name: str,
        error: Exception,
    ) -> SyncResult:
        text_target = self._cache_dir / f"{base_name}.md"
        try:
            text = self._provider.export_document_txt(file_id)
        except DriveError as exc:
            return self._use_cached(text_target, exc)
        self._write_text(text_target, text)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return SyncResult(
            status=STATUS_TXT_FALLBACK,
            path=text_target,
            sha256=digest,
            message=(
                "docx недоступен или не разобран "
                f"({type(error).__name__}), использован текстовый экспорт"
            ),
        )

    def _store(
        self,
        target: Path,
        downloaded: DownloadedFile,
        label: str,
    ) -> SyncResult:
        return store_downloaded(target, downloaded, label)

    def _use_cached(self, target: Path, error: Exception) -> SyncResult:
        if target.exists():
            return SyncResult(
                status=STATUS_CACHED,
                path=target,
                sha256=file_sha256(target),
                message=(
                    f"Не удалось скачать файл ({error}). Используется локальная "
                    f"копия {target.name}."
                ),
            )
        raise DriveError(
            f"Не удалось скачать файл и локальной копии нет: {error}"
        ) from error

    def _write_bytes(self, target: Path, content: bytes) -> None:
        write_bytes_atomic(target, content)

    def _write_text(self, target: Path, text: str) -> None:
        self._write_bytes(target, text.encode("utf-8"))

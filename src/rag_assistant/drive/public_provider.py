"""Публичный провайдер Google Drive: экспорт файлов по ссылке без OAuth.

Провайдер работает только с объектами, у которых включён доступ «по ссылке».
Для закрытых файлов Google возвращает HTML-страницу входа — такой ответ
распознаётся и превращается в понятную ошибку.
"""

import hashlib
import time
from collections.abc import Callable, Mapping
from html.parser import HTMLParser

import requests

from .models import DownloadedFile, DriveItem

SHEETS_EXPORT_URL = "https://docs.google.com/spreadsheets/d/{file_id}/export"
DOCS_EXPORT_URL = "https://docs.google.com/document/d/{file_id}/export"
FOLDER_VIEW_URL = "https://drive.google.com/embeddedfolderview"
DOWNLOAD_URL = "https://drive.google.com/uc"

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

USER_AGENT = "rag-content-assistant/0.2 (+google-drive-public-export)"
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_ACCESS_DENIED_MARKERS = (
    "открыть доступ",
    "войдите",
    "не удалось открыть файл",
    "request access",
    "sign in",
    "you need access",
)


class DriveError(RuntimeError):
    """Общая ошибка при работе с Google Drive."""


class DriveAccessDenied(DriveError):
    """Файл существует, но доступ по ссылке не выдан."""


class DriveNotFound(DriveError):
    """Файл не найден или ссылка указана неверно."""


class DriveUnavailable(DriveError):
    """Сетевая ошибка или сервис Google временно недоступен."""


class _FolderViewParser(HTMLParser):
    """Извлекает элементы папки из HTML-страницы ``embeddedfolderview``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[DriveItem] = []
        self._pending: dict[str, object] | None = None
        self._title_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        class_names = attributes.get("class", "").split()
        entry_id = attributes.get("id", "")

        if "flip-entry" in class_names and entry_id.startswith("entry-"):
            self._flush()
            self._pending = {
                "file_id": entry_id[len("entry-") :],
                "href": "",
                "is_folder": None,
            }
            return

        if self._pending is None:
            return

        if "flip-entry-title" in class_names:
            self._title_parts = []
        elif tag == "a" and attributes.get("href"):
            self._pending["href"] = attributes["href"]
        elif tag == "img":
            source = attributes.get("src", "").lower()
            if "folder" in source:
                self._pending["is_folder"] = True
            elif "file" in source:
                self._pending["is_folder"] = False

    def handle_data(self, data: str) -> None:
        if self._title_parts is not None:
            self._title_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "div" and self._title_parts is not None:
            title = " ".join("".join(self._title_parts).split())
            self._title_parts = None
            if self._pending is not None:
                self._pending["title"] = title

    def close(self) -> None:
        super().close()
        self._flush()

    def _flush(self) -> None:
        if self._pending is None:
            return
        file_id = str(self._pending.get("file_id", ""))
        title = str(self._pending.get("title") or "").strip()
        if file_id:
            href = str(self._pending.get("href") or "")
            is_folder = self._pending.get("is_folder")
            self.items.append(
                DriveItem(
                    file_id=file_id,
                    name=title or file_id,
                    is_folder=is_folder if isinstance(is_folder, bool) else None,
                    web_view_link=(
                        href
                        if href.startswith("http")
                        else f"https://drive.google.com/open?id={file_id}"
                    ),
                )
            )
        self._pending = None


class PublicDriveProvider:
    """Экспортирует файлы Google Drive по публичной ссылке."""

    def __init__(
        self,
        *,
        session: requests.Session | None = None,
        timeout: float = 60.0,
        retries: int = 3,
        backoff: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if retries < 0:
            raise ValueError("Число повторов не должно быть отрицательным.")
        self._session = session if session is not None else requests.Session()
        self._timeout = timeout
        self._retries = retries
        self._backoff = backoff
        self._sleep = sleep

    def export_spreadsheet_xlsx(self, file_id: str) -> DownloadedFile:
        """Скачивает Google Sheets как xlsx."""
        return self._export(file_id, SHEETS_EXPORT_URL, "xlsx", XLSX_MIME)

    def export_document_docx(self, file_id: str) -> DownloadedFile:
        """Скачивает Google Docs как docx."""
        return self._export(file_id, DOCS_EXPORT_URL, "docx", DOCX_MIME)

    def export_document_txt(self, file_id: str) -> str:
        """Скачивает Google Docs как обычный текст (резервный формат)."""
        downloaded = self._export(file_id, DOCS_EXPORT_URL, "txt", "text/plain")
        return downloaded.content.decode("utf-8")

    def download_binary(self, file_id: str) -> DownloadedFile:
        """Скачивает файл Диска как есть (изображение, вложение) по публичной ссылке."""
        if not file_id.strip():
            raise ValueError("Идентификатор файла не должен быть пустым.")
        response = self._request(DOWNLOAD_URL, {"export": "download", "id": file_id})
        self._raise_for_status(response, file_id)
        self._ensure_binary(response, file_id, "binary")
        return DownloadedFile(
            content=response.content,
            sha256=hashlib.sha256(response.content).hexdigest(),
            content_type=response.headers.get("content-type", "application/octet-stream"),
        )

    def list_children(self, folder_id: str) -> list[DriveItem]:
        """Возвращает элементы публичной папки по её идентификатору."""
        if not folder_id.strip():
            raise ValueError("Идентификатор папки не должен быть пустым.")
        response = self._request(FOLDER_VIEW_URL, {"id": folder_id})
        self._raise_for_status(response, folder_id)
        parser = _FolderViewParser()
        parser.feed(response.text)
        parser.close()
        return parser.items

    def _export(
        self,
        file_id: str,
        url_template: str,
        export_format: str,
        expected_mime: str,
    ) -> DownloadedFile:
        if not file_id.strip():
            raise ValueError("Идентификатор файла не должен быть пустым.")
        response = self._request(
            url_template.format(file_id=file_id),
            {"format": export_format},
        )
        self._raise_for_status(response, file_id)
        self._ensure_binary(response, file_id, export_format)
        return DownloadedFile(
            content=response.content,
            sha256=hashlib.sha256(response.content).hexdigest(),
            content_type=response.headers.get("content-type", expected_mime),
        )

    def _request(self, url: str, params: Mapping[str, str]) -> requests.Response:
        for attempt in range(self._retries + 1):
            try:
                response = self._session.get(
                    url,
                    params=dict(params),
                    timeout=self._timeout,
                    allow_redirects=True,
                    headers={"User-Agent": USER_AGENT},
                )
            except requests.RequestException as exc:
                if attempt >= self._retries:
                    raise DriveUnavailable(
                        "Не удалось соединиться с Google Drive. Проверьте интернет "
                        "и доступность docs.google.com."
                    ) from exc
            else:
                if (
                    response.status_code in _RETRYABLE_STATUSES
                    and attempt < self._retries
                ):
                    self._sleep(self._backoff * (2**attempt))
                    continue
                return response
            self._sleep(self._backoff * (2**attempt))
        raise DriveUnavailable(
            "Не удалось соединиться с Google Drive. Проверьте интернет "
            "и доступность docs.google.com."
        )

    def _raise_for_status(self, response: requests.Response, file_id: str) -> None:
        status = response.status_code
        if status in {401, 403}:
            raise DriveAccessDenied(
                f"Нет доступа к файлу {file_id}. Откройте доступ «Все, у кого есть "
                "ссылка» (роль «Читатель») или обновите идентификатор в .env."
            )
        if status == 404:
            raise DriveNotFound(
                f"Файл {file_id} не найден. Проверьте идентификатор в .env."
            )
        if status >= 400:
            raise DriveError(
                f"Google Drive вернул ошибку {status} для файла {file_id}."
            )

    def _ensure_binary(
        self,
        response: requests.Response,
        file_id: str,
        export_format: str,
    ) -> None:
        content_type = response.headers.get("content-type", "").lower()
        preview = response.content[:512].lower()
        is_html = content_type.startswith("text/html") or b"<html" in preview
        if is_html:
            text = response.text.lower()
            if any(marker in text for marker in _ACCESS_DENIED_MARKERS):
                raise DriveAccessDenied(
                    f"Google вернул страницу входа вместо файла {file_id}. "
                    "Похоже, доступ по ссылке закрыт."
                )
            raise DriveError(
                f"Google вернул HTML вместо файла {file_id} в формате "
                f"{export_format}. Проверьте, что ссылка ведёт на нужный документ."
            )
        if not response.content:
            raise DriveError(f"Google вернул пустой файл {file_id}.")
        if export_format in {"xlsx", "docx"} and not response.content.startswith(b"PK"):
            raise DriveError(
                f"Файл {file_id} не похож на {export_format}: отсутствует "
                "ZIP-заголовок архива."
            )


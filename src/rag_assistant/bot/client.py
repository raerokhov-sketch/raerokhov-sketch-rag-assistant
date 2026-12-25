"""Минимальный HTTP-клиент Telegram Bot API.

Без внешних зависимостей: используется ``requests``, который уже есть в проекте.
Клиент только отправляет сообщения и получает обновления — публикаций
и записей в сторонние сервисы нет.
"""

from collections.abc import Mapping, Sequence
import json
from pathlib import Path

import requests

API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LENGTH = 4096
MAX_CAPTION_LENGTH = 1024
MAX_VOICE_BYTES = 20 * 1024 * 1024


class TelegramError(RuntimeError):
    """Ошибка Telegram Bot API."""


class TelegramClient:
    """Тонкая обёртка над Bot API для long polling."""

    def __init__(
        self,
        token: str,
        *,
        session: requests.Session | None = None,
        timeout: float = 40.0,
    ) -> None:
        if not token.strip():
            raise ValueError("Токен Telegram-бота не задан.")
        self._token = token.strip()
        self._session = session if session is not None else requests.Session()
        self._timeout = timeout

    def get_updates(
        self,
        offset: int | None = None,
        *,
        poll_timeout: int = 25,
    ) -> list[dict]:
        """Забирает новые обновления (long polling)."""
        params: dict[str, str | int] = {"timeout": poll_timeout}
        if offset is not None:
            params["offset"] = offset
        payload = self._call("getUpdates", params)
        updates = payload.get("result") or []
        return [update for update in updates if isinstance(update, dict)]

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: Mapping | None = None,
        entities: Sequence[Mapping] | None = None,
    ) -> dict:
        """Отправляет текстовое сообщение.

        ``entities`` — сущности Bot API (например, ``text_link`` для слова
        «Запишись»); смещения считаются в UTF-16, см. ``content.contacts``.
        """
        if not str(text).strip():
            raise ValueError("Нельзя отправить пустое сообщение.")
        data: dict[str, object] = {
            "chat_id": chat_id,
            "text": text[:MAX_MESSAGE_LENGTH],
            "disable_web_page_preview": True,
        }
        if entities:
            data["entities"] = json.dumps(list(entities), ensure_ascii=False)
        if reply_markup is not None:
            data["reply_markup"] = dict(reply_markup)
        return self._call("sendMessage", data, post=True)

    def answer_callback_query(self, callback_query_id: str) -> dict:
        """Подтверждает нажатие кнопки, чтобы Telegram убрал «часики»."""
        return self._call(
            "answerCallbackQuery",
            {"callback_query_id": callback_query_id},
            post=True,
        )

    def send_photo(
        self,
        chat_id: int,
        photo_path: str | Path,
        *,
        caption: str | None = None,
        caption_entities: Sequence[Mapping] | None = None,
        reply_markup: Mapping | None = None,
    ) -> dict:
        """Отправляет одно изображение файлом (multipart)."""
        path = Path(photo_path)
        if not path.is_file():
            raise TelegramError(f"Файл изображения не найден: {path}")
        data: dict[str, object] = {"chat_id": chat_id}
        if caption:
            data["caption"] = str(caption)[:MAX_CAPTION_LENGTH]
        if caption and caption_entities:
            data["caption_entities"] = json.dumps(
                list(caption_entities), ensure_ascii=False
            )
        if reply_markup is not None:
            data["reply_markup"] = json.dumps(dict(reply_markup), ensure_ascii=False)
        url = f"{API_BASE}/bot{self._token}/sendPhoto"
        try:
            with path.open("rb") as stream:
                response = self._session.post(
                    url,
                    data=data,
                    files={"photo": (path.name, stream, "image/png")},
                    timeout=self._timeout,
                )
        except requests.RequestException as exc:
            raise TelegramError(f"Не удалось связаться с Telegram: {exc}") from exc
        return self._check_response(response)

    def send_media_group(self, chat_id: int, photo_paths: list[str | Path]) -> dict:
        """Отправляет группу изображений (альбом) файлами."""
        paths = [Path(item) for item in photo_paths]
        if not paths:
            raise ValueError("Нет файлов для отправки.")
        for path in paths:
            if not path.is_file():
                raise TelegramError(f"Файл изображения не найден: {path}")
        media: list[dict[str, str]] = []
        url = f"{API_BASE}/bot{self._token}/sendMediaGroup"
        streams = []
        try:
            files: dict[str, tuple[str, object, str]] = {}
            for index, path in enumerate(paths):
                stream = path.open("rb")
                streams.append(stream)
                key = f"photo{index}"
                files[key] = (path.name, stream, "image/png")
                media.append({"type": "photo", "media": f"attach://{key}"})
            data = {
                "chat_id": str(chat_id),
                "media": json.dumps(media, ensure_ascii=False),
            }
            try:
                response = self._session.post(
                    url, data=data, files=files, timeout=self._timeout
                )
            except requests.RequestException as exc:
                raise TelegramError(f"Не удалось связаться с Telegram: {exc}") from exc
        finally:
            for stream in streams:
                stream.close()
        return self._check_response(response)

    def get_file(self, file_id: str) -> dict:
        """Возвращает метаданные файла Telegram (``file_path`` и размер)."""
        payload = self._call("getFile", {"file_id": file_id})
        result = payload.get("result") or {}
        if not isinstance(result, dict) or not result.get("file_path"):
            raise TelegramError("Telegram не вернул путь к файлу.")
        return result

    def download_file(
        self,
        file_path: str,
        *,
        max_bytes: int = MAX_VOICE_BYTES,
    ) -> bytes:
        """Скачивает файл Telegram (голосовое ogg/opus), лимит 20 МБ."""
        if not str(file_path).strip():
            raise ValueError("Путь к файлу Telegram не должен быть пустым.")
        url = f"{API_BASE}/file/bot{self._token}/{file_path}"
        try:
            response = self._session.get(url, timeout=self._timeout)
        except requests.RequestException as exc:
            raise TelegramError(f"Не удалось скачать файл Telegram: {exc}") from exc
        if response.status_code >= 400:
            raise TelegramError(
                f"Telegram вернул ошибку {response.status_code} при скачивании файла."
            )
        content = response.content
        if len(content) > max_bytes:
            raise TelegramError("Файл больше 20 МБ: Telegram не отдаёт такие файлы.")
        if not content:
            raise TelegramError("Telegram вернул пустой файл.")
        return content

    def fetch_voice(
        self,
        file_id: str,
        *,
        max_bytes: int = MAX_VOICE_BYTES,
    ) -> tuple[str, bytes]:
        """getFile + скачивание: возвращает ``(file_path, content)``."""
        metadata = self.get_file(file_id)
        declared_size = int(metadata.get("file_size") or 0)
        if declared_size > max_bytes:
            raise TelegramError("Файл больше 20 МБ: загрузка недоступна.")
        file_path = str(metadata["file_path"])
        return file_path, self.download_file(file_path, max_bytes=max_bytes)

    def fetch_file(
        self,
        file_id: str,
        *,
        max_bytes: int = MAX_VOICE_BYTES,
    ) -> tuple[str, bytes]:
        """getFile + скачивание любого файла (фото, документ): ``(file_path, content)``."""
        return self.fetch_voice(file_id, max_bytes=max_bytes)

    def _call(
        self,
        method: str,
        payload: dict,
        *,
        post: bool = False,
    ) -> dict:
        url = f"{API_BASE}/bot{self._token}/{method}"
        try:
            if post:
                response = self._session.post(url, json=payload, timeout=self._timeout)
            else:
                response = self._session.get(url, params=payload, timeout=self._timeout)
        except requests.RequestException as exc:
            raise TelegramError(f"Не удалось связаться с Telegram: {exc}") from exc

        return self._check_response(response)

    def _check_response(self, response) -> dict:
        if response.status_code >= 400:
            raise TelegramError(
                f"Telegram вернул ошибку {response.status_code}: {response.text[:300]}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise TelegramError("Telegram вернул ответ не в формате JSON.") from exc
        if not data.get("ok", False):
            raise TelegramError(
                f"Telegram отклонил запрос: {data.get('description', 'без описания')}"
            )
        return data


def split_message(text: str, limit: int = 3900) -> list[str]:
    """Делит длинный ответ на части, не разрывая строки."""
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    current: list[str] = []
    current_length = 0
    for line in text.splitlines():
        addition = len(line) + 1
        if current and current_length + addition > limit:
            parts.append("\n".join(current))
            current = []
            current_length = 0
        current.append(line)
        current_length += addition
    if current:
        parts.append("\n".join(current))
    return parts or [text[:limit]]

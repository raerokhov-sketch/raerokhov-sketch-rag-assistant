"""Минимальный HTTP-клиент Telegram Bot API.

Без внешних зависимостей: используется ``requests``, который уже есть в проекте.
Клиент только отправляет сообщения и получает обновления — публикаций
и записей в сторонние сервисы нет.
"""

from collections.abc import Mapping

import requests

API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LENGTH = 4096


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
    ) -> dict:
        """Отправляет текстовое сообщение."""
        if not str(text).strip():
            raise ValueError("Нельзя отправить пустое сообщение.")
        data: dict[str, object] = {
            "chat_id": chat_id,
            "text": text[:MAX_MESSAGE_LENGTH],
            "disable_web_page_preview": True,
        }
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

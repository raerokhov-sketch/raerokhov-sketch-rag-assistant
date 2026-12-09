"""Клиент Google Sheets API с ленивой авторизацией."""

import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from .errors import (
    SheetNotFoundError,
    SheetsConfigError,
    SheetsError,
    SheetsNotFoundError,
    SheetsPermissionError,
    SheetsUnavailableError,
)
from .schema import a1_range

SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


class SheetsClient(Protocol):
    """Минимальный интерфейс чтения/записи листов."""

    def list_sheets(self) -> list[str]: ...
    def read_values(self, sheet: str, range_a1: str) -> list[list[str]]: ...
    def append_rows(self, sheet: str, rows: Sequence[Sequence[str]]) -> str: ...
    def update_values(
        self, sheet: str, range_a1: str, values: Sequence[Sequence[str]]
    ) -> None: ...
    def delete_rows(self, sheet: str, start_row: int, end_row: int) -> None: ...


def _status_code(exc: Exception) -> int | None:
    response = getattr(exc, "resp", None)
    if isinstance(response, int):
        return response
    status = getattr(response, "status", None)
    if isinstance(status, int):
        return status
    for name in ("status_code", "status", "code"):
        value = getattr(exc, name, None)
        if isinstance(value, int):
            return value
    return None


def _is_network_error(exc: Exception) -> bool:
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return True
    text = str(exc).lower()
    return any(
        marker in text
        for marker in ("timeout", "timed out", "connection", "temporarily unavailable")
    )


class GoogleSheetsClient:
    """Обёртка над spreadsheets API (scope spreadsheets)."""

    def __init__(
        self,
        *,
        service_account_json: Path | str,
        spreadsheet_id: str,
        retries: int = 3,
        timeout: float = 30.0,
        backoff: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        service=None,
    ) -> None:
        spreadsheet_id = str(spreadsheet_id or "").strip()
        if not spreadsheet_id:
            raise SheetsConfigError(
                "GOOGLE_SPREADSHEET_ID не задан. Укажите ID таблицы в .env."
            )
        if retries < 0:
            raise ValueError("Число повторов не должно быть отрицательным.")
        self._service_account_json = Path(service_account_json)
        self._spreadsheet_id = spreadsheet_id
        self._retries = retries
        self._timeout = timeout
        self._backoff = backoff
        self._sleep = sleep
        self._service = service

    @property
    def service(self):
        if self._service is None:
            self._service = self._build_service()
        return self._service

    def _build_service(self):
        if not self._service_account_json.is_file():
            raise SheetsConfigError(
                "Файл ключа сервисного аккаунта не найден. "
                "Проверьте GOOGLE_SERVICE_ACCOUNT_JSON в .env."
            )
        try:
            from google.oauth2 import service_account
            from googleapiclient.discovery import build
        except ImportError as exc:  # библиотеки не установлены
            raise SheetsConfigError(
                "Установите google-api-python-client и google-auth "
                "(см. requirements.txt)."
            ) from exc
        credentials = service_account.Credentials.from_service_account_file(
            str(self._service_account_json),
            scopes=[SHEETS_SCOPE],
        )
        return build(
            "sheets",
            "v4",
            credentials=credentials,
            cache_discovery=False,
        )

    def list_sheets(self) -> list[str]:
        payload = self._execute(
            lambda: self.service.spreadsheets()
            .get(
                spreadsheetId=self._spreadsheet_id,
                fields="sheets.properties.title",
            )
            .execute()
        )
        return [
            str(item.get("properties", {}).get("title", ""))
            for item in payload.get("sheets", [])
            if item.get("properties", {}).get("title")
        ]

    def read_values(self, sheet: str, range_a1: str) -> list[list[str]]:
        target = a1_range(sheet, range_a1)
        payload = self._execute(
            lambda: self.service.spreadsheets()
            .values()
            .get(
                spreadsheetId=self._spreadsheet_id,
                range=target,
                valueRenderOption="FORMATTED_VALUE",
            )
            .execute()
        )
        rows = payload.get("values", [])
        return [
            ["" if value is None else str(value) for value in row]
            for row in rows
            if isinstance(row, list)
        ]

    def append_rows(self, sheet: str, rows: Sequence[Sequence[str]]) -> str:
        target = a1_range(sheet, "A1")
        payload = self._execute(
            lambda: self.service.spreadsheets()
            .values()
            .append(
                spreadsheetId=self._spreadsheet_id,
                range=target,
                valueInputOption="RAW",
                insertDataOption="INSERT_ROWS",
                body={"values": [list(row) for row in rows]},
            )
            .execute()
        )
        return str(payload.get("updates", {}).get("updatedRange", ""))

    def update_values(
        self, sheet: str, range_a1: str, values: Sequence[Sequence[str]]
    ) -> None:
        target = a1_range(sheet, range_a1)
        self._execute(
            lambda: self.service.spreadsheets()
            .values()
            .update(
                spreadsheetId=self._spreadsheet_id,
                range=target,
                valueInputOption="RAW",
                body={"values": [list(row) for row in values]},
            )
            .execute()
        )

    def delete_rows(self, sheet: str, start_row: int, end_row: int) -> None:
        if end_row < start_row:
            return
        metadata = self._execute(
            lambda: self.service.spreadsheets()
            .get(
                spreadsheetId=self._spreadsheet_id,
                fields="sheets.properties(sheetId,title)",
            )
            .execute()
        )
        entries = [
            item.get("properties", {})
            for item in metadata.get("sheets", [])
        ]
        titles = [str(item.get("title", "")) for item in entries]
        sheet_id = next(
            (
                item.get("sheetId")
                for item in entries
                if str(item.get("title", "")) == sheet
            ),
            None,
        )
        if sheet_id is None:
            raise SheetNotFoundError(sheet, titles)
        request = {
            "deleteDimension": {
                "range": {
                    "sheetId": int(sheet_id),
                    "dimension": "ROWS",
                    "startIndex": int(start_row) - 1,
                    "endIndex": int(end_row),
                }
            }
        }
        self._execute(
            lambda: self.service.spreadsheets()
            .batchUpdate(
                spreadsheetId=self._spreadsheet_id,
                body={"requests": [request]},
            )
            .execute()
        )

    def _execute(self, call: Callable[[], object]):
        last_error: Exception | None = None
        for attempt in range(self._retries + 1):
            try:
                return call()
            except Exception as exc:  # noqa: BLE001 — маппинг внешних ошибок
                if isinstance(exc, SheetsError):
                    raise
                last_error = exc
                status = _status_code(exc)
                if status in {401, 403}:
                    raise SheetsPermissionError(
                        "Нет прав на таблицу. Выдайте сервисному аккаунту "
                        "доступ «Редактор» и повторите."
                    ) from exc
                if status == 404:
                    raise SheetsNotFoundError(
                        "Таблица или лист не найдены. Проверьте "
                        "GOOGLE_SPREADSHEET_ID и названия листов."
                    ) from exc
                retryable = status in RETRYABLE_STATUSES or (
                    status is None and _is_network_error(exc)
                )
                if retryable and attempt < self._retries:
                    self._sleep(self._backoff * (2**attempt))
                    continue
                if retryable:
                    raise SheetsUnavailableError(
                        "Google Sheets недоступен. Проверьте сеть и повторите позже."
                    ) from exc
                raise SheetsError(f"Ошибка Google Sheets API: {exc}") from exc
        raise SheetsUnavailableError(
            "Google Sheets недоступен. Проверьте сеть и повторите позже."
        ) from last_error

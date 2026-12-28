"""Клиент YClients API только для чтения (запуск 12Б).

Только GET-запросы: методы создания и изменения записей не реализованы.
Базовый адрес — ``config.YCLIENTS_API_BASE`` (https://api.yclients.com/api/v1).
Авторизация — заголовок ``Authorization: Bearer <partner_token>`` и, если задан,
``, User <user_token>``. Токены берутся только из настроек, в сообщения и логи
не попадают: исключения содержат метод и статус, но не заголовки.

Ограничения запросов: таймаут, до двух повторов на сетевые ошибки и 5xx, учёт
``Retry-After`` при 429, кеш ответов в памяти на ``SLOTS_YCLIENTS_CACHE_SECONDS``,
пауза между запросами и ограничение числа одновременных запросов.

HTTP-транспорт подменяемый (``transport``): объект с методом
``get(url, params=..., headers=..., timeout=...)``, возвращающий ответ с
``status_code``, ``headers`` и ``json()``. В тестах используется фиктивный
транспорт, реальных сетевых запросов нет.
"""

from __future__ import annotations

import threading
import time as time_module
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Protocol

from .. import config

ACCEPT_HEADER = "application/vnd.yclients.v2+json"
STAFF_LIST_PATH = "/book_staff/{company_id}"
STAFF_TIMES_PATH = "/book_times/{company_id}/{staff_id}/{day}"
POSITIONS_PATH = "/positions/{company_id}"
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_PAUSE_SECONDS = 0.6
DEFAULT_MIN_INTERVAL_SECONDS = 0.35
DEFAULT_MAX_PARALLEL = 2
RATE_LIMIT_STATUS = 429
SERVER_ERROR_STATUSES = frozenset({500, 502, 503, 504})
AUTH_ERROR_STATUSES = frozenset({401, 403})
# Поля, по которым определяется доступность сотрудника для онлайн-записи.
ONLINE_FLAGS = (
    "is_online",
    "online_booking",
    "bookable",
    "is_bookable",
    "for_booking",
)


class YClientsError(RuntimeError):
    """Ошибка YClients; ``kind`` нужен для решения «данные не получены».

    Виды: ``not_configured`` (нет токена/company_id), ``network``, ``timeout``,
    ``auth`` (401/403), ``rate_limit`` (429 после повторов), ``server`` (5xx
    после повторов), ``http`` (прочие 4xx), ``bad_response`` (не JSON или
    ``success=false``), ``stale_data`` (ответ старше допустимого возраста).
    """

    def __init__(self, message: str, *, kind: str = "api") -> None:
        super().__init__(message)
        self.kind = kind


class YClientsNotConfigured(YClientsError):
    """Настройки YClients для локации не заданы — слоты из API не получить."""

    def __init__(self, message: str = "Настройки YClients не заданы.") -> None:
        super().__init__(message, kind="not_configured")


class HttpResponse(Protocol):
    """Минимальный протокол ответа HTTP для подмены в тестах."""

    status_code: int
    headers: Any

    def json(self) -> Any:  # pragma: no cover - протокол
        ...


class HttpTransport(Protocol):
    """Минимальный протокол HTTP-клиента (requests.Session подходит)."""

    def get(self, url: str, **kwargs: Any) -> HttpResponse:  # pragma: no cover
        ...


@dataclass(frozen=True)
class StaffMember:
    """Сотрудник филиала из ``book_staff`` (без персональных контактов)."""

    staff_id: int
    name: str
    position: str = ""
    bookable: bool = True
    online_booking: bool = True
    position_id: int | None = None


@dataclass(frozen=True)
class _CacheEntry:
    """Запись кеша: момент сохранения по монотонным часам и время ответа."""

    stored_at: float
    fetched_at: datetime
    payload: dict


def _truthy(value: object, default: bool = True) -> bool:
    """Bool из значения API (0/1, true/false, «да»/«нет»); None — default."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    try:
        return int(value) != 0
    except (TypeError, ValueError):
        text = str(value).strip().lower()
        if text in {"true", "yes", "да"}:
            return True
        if text in {"false", "no", "нет"}:
            return False
        return default


def _clean_text(value: object) -> str:
    """Имя/должность без лишних пробелов (значение не меняется)."""
    return " ".join(str(value if value is not None else "").split())


def _position_title(item: dict) -> str:
    """Должность из сотрудника: ``position.title``, иначе ``specialization``."""
    position = item.get("position")
    if isinstance(position, dict) and position.get("title"):
        return _clean_text(position.get("title"))
    if isinstance(position, str) and position.strip():
        return _clean_text(position)
    return _clean_text(item.get("specialization"))


def _online_booking(item: dict) -> bool:
    """Доступность для онлайн-записи по известным полям сотрудника."""
    for key in ONLINE_FLAGS:
        if key in item and item[key] is not None:
            return _truthy(item[key], default=True)
    if item.get("hidden") is not None:
        return not _truthy(item.get("hidden"), default=False)
    return True


def _as_list(value: object) -> list:
    """Ответ API в виде списка: ``data`` бывает объектом вместо списка."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    return []


def parse_time_minutes(value: object) -> int | None:
    """«10:30» → 630; некорректное значение → None."""
    text = _clean_text(value)
    if not text:
        return None
    parts = text.split(":")
    if len(parts) < 2:
        return None
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
    except ValueError:
        return None
    if not 0 <= hours <= 24 or not 0 <= minutes < 60:
        return None
    total = hours * 60 + minutes
    return total if 0 <= total <= 24 * 60 else None


def _retry_after_seconds(response: HttpResponse) -> float | None:
    """Пауза из заголовка ``Retry-After`` (секунды); иначе None."""
    headers = getattr(response, "headers", None) or {}
    try:
        raw = headers.get("Retry-After") or headers.get("retry-after")
    except AttributeError:  # не словарь/не поддерживает get
        return None
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except ValueError:
        return None
    return value if value >= 0 else None


class YClientsClient:
    """Небольшой клиент только для чтения расписания YClients.

    Параметры ``clock``/``sleep``/``now`` подменяются в тестах: реального
    ожидания и реальных сетевых запросов в тестах нет.
    """

    def __init__(
        self,
        *,
        partner_token: str,
        user_token: str = "",
        base_url: str | None = None,
        transport: HttpTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_pause: float = DEFAULT_RETRY_PAUSE_SECONDS,
        min_interval: float = DEFAULT_MIN_INTERVAL_SECONDS,
        max_parallel: int = DEFAULT_MAX_PARALLEL,
        cache_ttl: float = 0,
        clock=None,
        sleep=None,
        now=None,
    ) -> None:
        if not str(partner_token or "").strip():
            raise YClientsNotConfigured()
        self._partner_token = str(partner_token).strip()
        self._user_token = str(user_token or "").strip()
        self._base_url = str(base_url or config.yclients_api_base()).rstrip("/")
        if transport is None:
            import requests

            transport = requests.Session()
        self._transport = transport
        self._timeout = max(1.0, float(timeout))
        self._max_retries = max(0, int(max_retries))
        self._retry_pause = max(0.0, float(retry_pause))
        self._min_interval = max(0.0, float(min_interval))
        self._cache_ttl = max(0.0, float(cache_ttl))
        self._clock = clock or time_module.monotonic
        self._sleep = sleep or time_module.sleep
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._cache: dict[str, _CacheEntry] = {}
        self._lock = threading.Lock()
        self._parallel = threading.BoundedSemaphore(max(1, int(max_parallel)))
        self._last_request_at = 0.0
        self.last_fetched_at: datetime | None = None
        self.last_from_cache = False

    # --- служебное -----------------------------------------------------
    def _headers(self) -> dict[str, str]:
        """Заголовки запроса; токены остаются только в заголовке."""
        authorization = f"Bearer {self._partner_token}"
        if self._user_token:
            authorization = f"{authorization}, User {self._user_token}"
        return {"Authorization": authorization, "Accept": ACCEPT_HEADER}

    def _pace(self) -> None:
        """Пауза между запросами, чтобы не превышать лимиты API."""
        with self._lock:
            current = self._clock()
            wait = self._min_interval - (current - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
            self._last_request_at = self._clock()

    def _cache_key(self, path: str, params: dict | None) -> str:
        items = "&".join(
            f"{key}={value}" for key, value in sorted((params or {}).items())
        )
        return f"{path}?{items}"

    def get_json(self, path: str, params: dict | None = None) -> dict:
        """GET JSON с кешем в памяти и повторами (только чтение)."""
        key = self._cache_key(path, params)
        cached = self._cache.get(key)
        if cached is not None and self._cache_ttl > 0:
            age = self._clock() - cached.stored_at
            if age < self._cache_ttl:
                self.last_fetched_at = cached.fetched_at
                self.last_from_cache = True
                return cached.payload
        payload = self._request(path, params or {})
        fetched_at = self._now()
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        self._cache[key] = _CacheEntry(
            stored_at=self._clock(), fetched_at=fetched_at, payload=payload
        )
        self.last_fetched_at = fetched_at
        self.last_from_cache = False
        return payload

    def clear_cache(self) -> None:
        """Сбрасывает кеш ответов в памяти (тесты, принудительное обновление)."""
        self._cache.clear()

    def _request(self, path: str, params: dict) -> dict:
        """Один GET с повторами; детали ошибок без токенов и тел ответов."""
        url = f"{self._base_url}/{path.lstrip('/')}"
        attempt = 0
        while True:
            attempt += 1
            with self._parallel:
                self._pace()
                try:
                    response = self._transport.get(
                        url,
                        params=params,
                        headers=self._headers(),
                        timeout=self._timeout,
                    )
                except Exception as exc:  # сеть/таймаут: requests и фиктивные
                    if attempt <= self._max_retries:
                        self._sleep(self._retry_pause * attempt)
                        continue
                    raise YClientsError(
                        f"YClients: сетевая ошибка при запросе {path}.",
                        kind="network",
                    ) from exc
            status = int(getattr(response, "status_code", 0) or 0)
            if status == RATE_LIMIT_STATUS:
                if attempt <= self._max_retries:
                    pause = _retry_after_seconds(response)
                    self._sleep(
                        pause if pause is not None else self._retry_pause * attempt
                    )
                    continue
                raise YClientsError(
                    f"YClients ограничил частоту запросов ({status}).",
                    kind="rate_limit",
                )
            if status in SERVER_ERROR_STATUSES:
                if attempt <= self._max_retries:
                    self._sleep(self._retry_pause * attempt)
                    continue
                raise YClientsError(
                    f"YClients вернул ошибку сервера ({status}).", kind="server"
                )
            if status in AUTH_ERROR_STATUSES:
                raise YClientsError(
                    f"YClients отклонил авторизацию ({status}).", kind="auth"
                )
            if status >= 400:
                raise YClientsError(
                    f"YClients вернул HTTP {status}.", kind="http"
                )
            try:
                payload = response.json()
            except Exception as exc:  # не JSON
                raise YClientsError(
                    "YClients вернул некорректный JSON.", kind="bad_response"
                ) from exc
            if isinstance(payload, dict) and payload.get("success") is False:
                raise YClientsError(
                    "YClients вернул success=false.", kind="bad_response"
                )
            if not isinstance(payload, dict):
                return {"success": True, "data": payload}
            return payload

    # --- методы чтения -------------------------------------------------
    def book_staff(
        self, company_id: str, day: date | None = None
    ) -> list[StaffMember]:
        """Сотрудники филиала (``book_staff``): id, имя, должность, онлайн-запись."""
        params: dict[str, str] = {}
        if day is not None:
            params["date"] = day.isoformat()
        payload = self.get_json(
            STAFF_LIST_PATH.format(company_id=str(company_id).strip()), params
        )
        staff: list[StaffMember] = []
        for item in _as_list(payload.get("data")):
            if not isinstance(item, dict) or item.get("id") is None:
                continue
            try:
                staff_id = int(item["id"])
            except (TypeError, ValueError):
                continue
            position_id: int | None = None
            if item.get("position_id") is not None:
                try:
                    position_id = int(item["position_id"])
                except (TypeError, ValueError):
                    position_id = None
            staff.append(
                StaffMember(
                    staff_id=staff_id,
                    name=_clean_text(item.get("name")),
                    position=_position_title(item),
                    bookable=_truthy(item.get("bookable"), default=True),
                    online_booking=_online_booking(item),
                    position_id=position_id,
                )
            )
        return staff

    def book_times(
        self,
        company_id: str,
        staff_id: int | str,
        day: date,
        *,
        service_ids: tuple[int, ...] = (),
    ) -> tuple[int, ...]:
        """Времена начала записи сотрудника на дату (минуты от начала суток)."""
        params: dict[str, str] = {}
        if service_ids:
            params["service_ids"] = ",".join(str(value) for value in service_ids)
        payload = self.get_json(
            STAFF_TIMES_PATH.format(
                company_id=str(company_id).strip(),
                staff_id=str(staff_id).strip(),
                day=day.isoformat(),
            ),
            params,
        )
        data = payload.get("data")
        if isinstance(data, dict):
            data = data.get("times") or data.get("time") or []
        minutes: list[int] = []
        for item in _as_list(data):
            raw = item.get("time") if isinstance(item, dict) else item
            value = parse_time_minutes(raw)
            if value is None and isinstance(item, dict):
                value = parse_time_minutes(str(item.get("datetime", ""))[11:16])
            if value is not None and value not in minutes:
                minutes.append(value)
        return tuple(sorted(minutes))

    def positions(self, company_id: str) -> dict[int, str]:
        """Справочник должностей ``position_id → title`` (пусто — недоступен)."""
        try:
            payload = self.get_json(
                POSITIONS_PATH.format(company_id=str(company_id).strip())
            )
        except YClientsError as exc:
            if exc.kind in {"auth", "http"}:
                return {}
            raise
        mapping: dict[int, str] = {}
        for item in _as_list(payload.get("data")):
            if not isinstance(item, dict) or item.get("id") is None:
                continue
            try:
                position_id = int(item["id"])
            except (TypeError, ValueError):
                continue
            title = _clean_text(item.get("title") or item.get("name"))
            if title:
                mapping[position_id] = title
        return mapping


def build_client(
    *, transport: HttpTransport | None = None, **kwargs: Any
) -> YClientsClient:
    """Клиент из настроек: токены только из окружения; без токена — ошибка."""
    partner_token = config.yclients_partner_token()
    if not partner_token:
        raise YClientsNotConfigured(
            "YCLIENTS_PARTNER_TOKEN не задан — слоты YClients недоступны."
        )
    kwargs.setdefault("cache_ttl", config.slots_yclients_cache_seconds())
    return YClientsClient(
        partner_token=partner_token,
        user_token=config.yclients_user_token(),
        base_url=config.yclients_api_base(),
        transport=transport,
        **kwargs,
    )

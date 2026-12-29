"""Клиент YClients API только для чтения (запуск 12Б).

Только GET-запросы: методы создания и изменения записей не реализованы.
Базовый адрес — ``config.YCLIENTS_API_BASE`` (https://api.yclients.com/api/v1).
Авторизация — заголовок ``Authorization: Bearer <partner_token>`` и, если задан,
``, User <user_token>``. Токены берутся только из настроек, в сообщения и логи
не попадают: исключения содержат метод и статус, но не заголовки.

Ограничения запросов: таймаут, до двух повторов на сетевые ошибки и 5xx,
одна повторная попытка при 429 с учётом ``Retry-After``, кеш ответов в памяти
на ``SLOTS_YCLIENTS_CACHE_SECONDS``, пауза между запросами и ограничение числа
одновременных запросов.

Диагностика (запуск 12Б-2): сообщение об ошибке содержит вид ошибки (лимит
429, доступ 401/403, неверный company_id/staff_id 404, 5xx, таймаут, сеть),
HTTP-статус, код и короткое сообщение из тела ответа API (``meta``/``message``/
``errors``), ``Retry-After``, номер запроса по счёту и затраченное время.
Токены, телефоны и e-mail из тела ответа вырезаются: в текст ошибки попадает
только короткая очищенная строка.

HTTP-транспорт подменяемый (``transport``): объект с методом
``get(url, params=..., headers=..., timeout=...)``, возвращающий ответ с
``status_code``, ``headers`` и ``json()``. В тестах используется фиктивный
транспорт, реальных сетевых запросов нет.
"""

from __future__ import annotations

import re
import threading
import time as time_module
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Protocol

from .. import config

ACCEPT_HEADER = "application/vnd.yclients.v2+json"
STAFF_LIST_PATH = "/book_staff/{company_id}"
STAFF_TIMES_PATH = "/book_times/{company_id}/{staff_id}/{day}"
# Запуск 12Б-6: расписание сотрудника (рабочие часы) — конец смены мастера.
# Метод отдаёт интервалы работы на дату; может требовать YCLIENTS_USER_TOKEN.
STAFF_SCHEDULE_PATH = "/schedule/{company_id}/{staff_id}/{start}/{end}"
POSITIONS_PATH = "/positions/{company_id}"
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RETRIES = 2
# При 429 — ровно одна повторная попытка (после паузы из Retry-After).
RATE_LIMIT_MAX_RETRIES = 1
DEFAULT_RETRY_PAUSE_SECONDS = 0.6
DEFAULT_MIN_INTERVAL_SECONDS = 0.35
DEFAULT_MAX_PARALLEL = 2
RATE_LIMIT_STATUS = 429
SERVER_ERROR_STATUSES = frozenset({500, 502, 503, 504})
AUTH_ERROR_STATUSES = frozenset({401, 403})
NOT_FOUND_STATUS = 404
# Поля, по которым определяется доступность сотрудника для онлайн-записи.
ONLINE_FLAGS = (
    "is_online",
    "online_booking",
    "bookable",
    "is_bookable",
    "for_booking",
)
# Признаки уволенного и скрытого сотрудника (book_staff возвращает всех).
FIRED_FLAGS = ("fired", "fired_at", "is_fired", "dismissed", "deleted")
HIDDEN_FLAGS = ("hidden", "is_hidden")
# Признаки рабочего дня сегодня (если API их отдаёт): такие сотрудники
# опрашиваются первыми, когда подходящих больше лимита запросов.
WORKING_TODAY_FLAGS = (
    "working_today",
    "works_today",
    "is_working_today",
    "is_working",
    "has_shift",
)
# Поля расписания сотрудника (запуск 12Б-6): время начала/конца смены, дата
# записи и вложенные коллекции интервалов. Названия полей в ответах API могут
# отличаться, поэтому проверяются известные варианты.
SHIFT_START_KEYS = ("time_start", "start_time", "start", "time_from", "from")
SHIFT_END_KEYS = ("time_end", "end_time", "end", "time_to", "to")
SHIFT_DATE_KEYS = ("date", "day", "dt")
# Запуск 12Б-7: живой ответ schedule — поля date, is_working и коллекция slots.
SHIFT_NESTED_KEYS = (
    "slots",
    "intervals",
    "shifts",
    "schedule",
    "times",
    "items",
)
SHIFT_WORKING_KEYS = ("is_working", "working", "is_work_day", "workday", "is_workday")
# Метка в списке полей элементов коллекций, когда элемент — строка времени.
SHIFT_SLOT_TEXT_MARK = "<строка времени>"
# Ограничения описания структуры ответа (для отчёта зонда): только типы и ключи.
STRUCTURE_MAX_DEPTH = 3
STRUCTURE_MAX_KEYS = 12
STRUCTURE_MAX_LINES = 24
STRUCTURE_KEY_MAX = 40
# Виды ошибок, по которым бот решает «данные не получены».
ERROR_KIND_TITLES = {
    "rate_limit": "лимит запросов",
    "auth": "доступ запрещён",
    "not_found": "не найдено",
    "server": "ошибка сервера",
    "http": "запрос отклонён",
    "timeout": "таймаут",
    "network": "сетевая ошибка",
    "bad_response": "некорректный ответ",
}
# Ограничение длины короткого сообщения API в тексте ошибки.
MAX_DETAIL_LENGTH = 120
# Шаблоны персональных данных для очистки текста ошибки: e-mail и телефоны.
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"\+?\d[\d\s().-]{8,}\d")
_MASK = "***"


class YClientsError(RuntimeError):
    """Ошибка YClients; ``kind`` нужен для решения «данные не получены».

    Виды: ``not_configured`` (нет токена/company_id), ``network``, ``timeout``,
    ``auth`` (401/403), ``not_found`` (404 — неверный company_id/staff_id),
    ``rate_limit`` (429 после одной повторной попытки), ``server`` (5xx после
    повторов), ``http`` (прочие 4xx), ``bad_response`` (не JSON или
    ``success=false``), ``incomplete`` (сбор слотов прерван лимитом запросов
    или бюджетом времени), ``stale_data`` (ответ старше допустимого возраста).

    Подробности диагностики — необязательные атрибуты: ``status`` (HTTP-статус),
    ``api_code`` и ``api_message`` (короткий код/текст из тела ответа API,
    очищенные от токенов и ПДн), ``retry_after`` (значение заголовка
    ``Retry-After``), ``request_number`` (номер запроса по счёту) и
    ``elapsed`` (затраченное время, секунды).
    """

    def __init__(
        self,
        message: str,
        *,
        kind: str = "api",
        status: int | None = None,
        api_code: str = "",
        api_message: str = "",
        retry_after: float | None = None,
        request_number: int | None = None,
        elapsed: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.api_code = api_code
        self.api_message = api_message
        self.retry_after = retry_after
        self.request_number = request_number
        self.elapsed = elapsed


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
    # Признаки из ответа API: уволен, скрыт, работает ли сегодня.
    fired: bool = False
    hidden: bool = False
    working_today: bool | None = None

    @property
    def active(self) -> bool:
        """Сотрудник не уволен и не скрыт (активен в филиале)."""
        return not (self.fired or self.hidden)


@dataclass(frozen=True)
class StaffShift:
    """Рабочие часы сотрудника на дату (запуск 12Б-6/12Б-7, конец смены мастера).

    ``start_minutes``/``end_minutes`` — минуты от начала суток из расписания
    YClients (``None`` — поле не найдено). ``fields`` — имена полей ответа,
    ``slot_fields`` — имена полей элементов коллекций интервалов (``slots`` и
    другие; для строковых времён — метка ``<строка времени>``), ``working`` —
    признак ``is_working`` (``False`` — мастер в этот день не работает: окон
    нет, и это не «неизвестный конец смены»), ``structure`` — описание
    структуры ответа (типы и ключи без значений, только если конец смены не
    найден), ``path`` — запрошенный путь.
    """

    day: date
    start_minutes: int | None = None
    end_minutes: int | None = None
    fields: tuple[str, ...] = ()
    path: str = ""
    slot_fields: tuple[str, ...] = ()
    working: bool | None = None
    structure: tuple[str, ...] = ()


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
    position = item.get("position")
    if isinstance(position, dict) and position.get("is_bookable") is not None:
        return _truthy(position.get("is_bookable"), default=True)
    if item.get("hidden") is not None:
        return not _truthy(item.get("hidden"), default=False)
    return True


def _marked_true(item: dict, keys: tuple[str, ...]) -> bool:
    """True, если хотя бы один признак из ``keys`` явно положительный.

    Уволенный сотрудник может прийти как ``fired: true``, как дата увольнения
    в строке или как ``1``: любое непустое значение, кроме 0/false/«нет»,
    считается признаком.
    """
    for key in keys:
        if key not in item:
            continue
        value = item[key]
        if value is None or value is False:
            continue
        if isinstance(value, bool):
            return True
        if isinstance(value, (int, float)):
            if value:
                return True
            continue
        text = str(value).strip().lower()
        if text and text not in {"0", "false", "no", "нет"}:
            return True
    return False


def _working_today_flag(item: dict) -> bool | None:
    """Признак рабочего дня сегодня из ответа API (None — признака нет)."""
    for key in WORKING_TODAY_FLAGS:
        if key in item and item[key] is not None:
            return _truthy(item[key], default=False)
    return None


def _is_timeout(exc: BaseException) -> bool:
    """Исключение — таймаут (requests.Timeout, socket.timeout, TimeoutError)."""
    if isinstance(exc, TimeoutError):
        return True
    name = exc.__class__.__name__.lower()
    return "timeout" in name


def _sanitize_detail(value: object, tokens: tuple[str, ...] = ()) -> str:
    """Короткий текст API без токенов, телефонов и e-mail (одна строка)."""
    text = " ".join(str(value if value is not None else "").split())
    if not text:
        return ""
    for token in tokens:
        token = str(token or "").strip()
        if token and token in text:
            text = text.replace(token, _MASK)
    text = _EMAIL_RE.sub(_MASK, text)
    text = _PHONE_RE.sub(_MASK, text)
    if len(text) > MAX_DETAIL_LENGTH:
        text = text[: MAX_DETAIL_LENGTH - 1].rstrip() + "…"
    return text


def _api_detail(payload: object, tokens: tuple[str, ...] = ()) -> tuple[str, str]:
    """Код и короткое сообщение из тела ответа API (``meta``/``message``/``errors``)."""
    if not isinstance(payload, dict):
        return "", ""
    code_parts: list[str] = []
    message_parts: list[str] = []
    meta = payload.get("meta")
    if isinstance(meta, dict):
        for key in ("code", "error_code", "status"):
            if meta.get(key) not in (None, ""):
                code_parts.append(str(meta.get(key)))
        for key in ("message", "error", "title"):
            if meta.get(key):
                message_parts.append(str(meta.get(key)))
    for key in ("code", "error_code"):
        if payload.get(key) not in (None, ""):
            code_parts.append(str(payload.get(key)))
    for key in ("message", "error", "title"):
        if payload.get(key):
            message_parts.append(str(payload.get(key)))
    errors = payload.get("errors")
    if isinstance(errors, dict):
        for key, value in list(errors.items())[:3]:
            if isinstance(value, (list, tuple)):
                value = "; ".join(str(item) for item in list(value)[:2])
            message_parts.append(f"{key}: {value}")
    elif isinstance(errors, (list, tuple)):
        for value in list(errors)[:3]:
            message_parts.append(str(value))
    elif errors:
        message_parts.append(str(errors))
    code = _sanitize_detail(", ".join(dict.fromkeys(code_parts)), tokens)
    message = _sanitize_detail("; ".join(dict.fromkeys(message_parts)), tokens)
    return code, message


def _safe_response_detail(response: HttpResponse, tokens: tuple[str, ...] = ()) -> tuple[str, str]:
    """Детали ошибки из тела ответа; тело может быть не JSON — тогда пусто."""
    try:
        payload = response.json()
    except Exception:  # тело не JSON или уже прочитано
        return "", ""
    return _api_detail(payload, tokens)


def _format_failure(
    *,
    kind: str,
    status: int | None,
    code: str = "",
    api_message: str = "",
    retry_after: float | None = None,
    request_number: int | None = None,
    elapsed: float | None = None,
    reason: str = "",
) -> str:
    """Единая строка ошибки: вид, статус, код/сообщение API, Retry-After, время."""
    title = ERROR_KIND_TITLES.get(kind, "ошибка запроса")
    if status is None:
        head = f"YClients: {title}"
    else:
        head = f"YClients: {title} (HTTP {status})"
    if reason:
        head = f"{head} — {reason}"
    parts: list[str] = [head]
    detail: list[str] = []
    if code:
        detail.append(f"код {code}")
    if api_message:
        detail.append(f"сообщение API: «{api_message}»")
    if detail:
        parts.append(", ".join(detail))
    text = parts[0] + ("; " + parts[1] if len(parts) > 1 else "")
    tails: list[str] = []
    if retry_after is not None:
        tails.append(f"Retry-After: {retry_after:g} с")
    if request_number is not None:
        tails.append(f"запрос #{request_number}")
    if elapsed is not None:
        tails.append(f"{elapsed:.2f} с")
    if tails:
        text = f"{text} [{', '.join(tails)}]"
    return text + "."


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


def _time_value(value: object) -> int | None:
    """Минуты времени из значения: «10:00» или «2026-12-29 10:00»."""
    if value in (None, ""):
        return None
    text = str(value).strip()
    if " " in text or "T" in text:
        text = text.replace("T", " ").split(" ")[-1]
    return parse_time_minutes(text)


def _shift_time(item: dict, keys: tuple[str, ...]) -> int | None:
    """Минуты времени из полей записи расписания («10:00» или «2026-12-28 10:00»)."""
    for key in keys:
        if key not in item:
            continue
        minutes = _time_value(item[key])
        if minutes is not None:
            return minutes
    return None


def _shift_date(item: dict) -> date | None:
    """Дата записи расписания (None — поля даты нет или она не распознана)."""
    for key in SHIFT_DATE_KEYS:
        value = item.get(key)
        if not value:
            continue
        try:
            return date.fromisoformat(str(value).strip()[:10])
        except ValueError:
            continue
    return None


def _truthy_flag(value: object) -> bool | None:
    """Флаг API (true/false, 1/0, «да»/«нет»); None — значение не распознано."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "да"}:
        return True
    if text in {"0", "false", "no", "нет"}:
        return False
    return None


def _shift_working(item: dict) -> bool | None:
    """Признак ``is_working`` записи расписания (None — поля нет)."""
    for key in SHIFT_WORKING_KEYS:
        if key in item and item[key] is not None:
            flag = _truthy_flag(item[key])
            if flag is not None:
                return flag
    return None


def _shift_days(value: object) -> list[dict]:
    """Записи дней из ``data`` ответа расписания (список или один объект)."""
    days: list[dict] = []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                days.append(item)
    elif isinstance(value, dict):
        days.append(value)
    return days


def _interval_entries(item: dict, *, depth: int = 0) -> list[object]:
    """Элементы коллекций интервалов дня (``slots`` и другие, до 3 уровней).

    Элемент коллекции может быть словарём (поля начала/конца) или строкой
    времени; вложенные коллекции обходятся рекурсивно.
    """
    found: list[object] = []
    if depth > 2:
        return found
    for key in SHIFT_NESTED_KEYS:
        nested = item.get(key)
        if isinstance(nested, list):
            for value in nested:
                found.append(value)
                if isinstance(value, dict):
                    found.extend(_interval_entries(value, depth=depth + 1))
        elif isinstance(nested, dict) and nested:
            found.append(nested)
            found.extend(_interval_entries(nested, depth=depth + 1))
    return found


def _entry_bounds(entry: object) -> tuple[int | None, int | None]:
    """Границы интервала: словарь полей начала/конца или строка времени.

    Одиночная строка времени считается границей смены: она попадает и в
    начало, и в конец, поэтому конец смены = самый поздний найденный конец.
    """
    if isinstance(entry, dict):
        return (
            _shift_time(entry, SHIFT_START_KEYS),
            _shift_time(entry, SHIFT_END_KEYS),
        )
    minutes = _time_value(entry)
    if minutes is None:
        return None, None
    return minutes, minutes


def _describe_into(value: object, path: str, depth: int, lines: list[str]) -> None:
    """Добавляет в ``lines`` тип и ключи значения (без самих значений)."""
    if len(lines) >= STRUCTURE_MAX_LINES:
        return
    if isinstance(value, dict):
        keys = sorted(str(key)[:STRUCTURE_KEY_MAX] for key in value.keys())
        lines.append(
            f"{path}: dict, поля: {', '.join(keys[:STRUCTURE_MAX_KEYS]) or 'нет'}"
        )
        if depth >= STRUCTURE_MAX_DEPTH:
            return
        ordered = sorted(value.keys(), key=str)[:STRUCTURE_MAX_KEYS]
        for key in ordered:
            _describe_into(value[key], f"{path}.{key}", depth + 1, lines)
    elif isinstance(value, list):
        lines.append(f"{path}: list, элементов: {len(value)}")
        if depth >= STRUCTURE_MAX_DEPTH or not value:
            return
        _describe_into(value[0], f"{path}[0]", depth + 1, lines)
    else:
        lines.append(f"{path}: {type(value).__name__}")


def describe_payload_structure(payload: object) -> tuple[str, ...]:
    """Структура ответа API: пути, типы и ключи без значений (для зонда).

    Значения не печатаются никогда — только типы контейнеров и имена полей:
    по отчёту видно, в какой коллекции лежат часы смены (например,
    ``data[0].slots[0]: dict, поля: from, to``), и что не распознано.
    """
    lines: list[str] = []
    _describe_into(payload, "data", 0, lines)
    return tuple(lines)


def parse_staff_shift(payload: object, *, day: date, path: str = "") -> StaffShift:
    """Ответ расписания сотрудника → ``StaffShift`` (часы смены и работа).

    Запуск 12Б-6/12Б-7: из записей дня берётся самый ранний старт и самый
    поздний конец смены. Интервалы ищутся и в самой записи дня
    (``time_start``/``time_end``), и в коллекциях ``slots``/``intervals``/... —
    их элементы могут быть словарями (``from``/``to``, ``time_start``/
    ``time_end`` и т. п.) или строками времени («10:00», «2026-12-29 10:00»).
    ``is_working = false`` означает, что мастер в этот день не работает: окон
    нет, и это не «неизвестный конец смены». Если конец смены всё равно не
    найден, заполняется ``structure`` (типы и ключи без значений).
    Персональные данные ответа не читаются и не возвращаются.
    """
    if not isinstance(payload, dict):
        return StaffShift(
            day=day, path=path, structure=describe_payload_structure(payload)
        )
    fields: set[str] = set()
    slot_fields: set[str] = set()
    starts: list[int] = []
    ends: list[int] = []
    working: bool | None = None
    for day_item in _shift_days(payload.get("data")):
        fields.update(str(key) for key in day_item.keys())
        item_day = _shift_date(day_item)
        if item_day is not None and item_day != day:
            continue
        day_working = _shift_working(day_item)
        if working is None and day_working is not None:
            working = day_working
        start, end = _entry_bounds(day_item)
        if start is not None:
            starts.append(start)
        if end is not None:
            ends.append(end)
        for entry in _interval_entries(day_item):
            if isinstance(entry, dict):
                slot_fields.update(str(key) for key in entry.keys())
            else:
                slot_fields.add(SHIFT_SLOT_TEXT_MARK)
            entry_start, entry_end = _entry_bounds(entry)
            if entry_start is not None:
                starts.append(entry_start)
            if entry_end is not None:
                ends.append(entry_end)
    end_minutes = max(ends) if ends else None
    structure: tuple[str, ...] = ()
    if end_minutes is None and working is not False:
        structure = describe_payload_structure(payload)
    return StaffShift(
        day=day,
        start_minutes=min(starts) if starts else None,
        end_minutes=end_minutes,
        fields=tuple(sorted(fields)),
        path=path,
        slot_fields=tuple(sorted(slot_fields)),
        working=working,
        structure=structure,
    )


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
        self._day_cache: dict[tuple, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self._parallel = threading.BoundedSemaphore(max(1, int(max_parallel)))
        self._last_request_at = 0.0
        self._request_counter = 0
        self.last_fetched_at: datetime | None = None
        self.last_from_cache = False

    # --- служебное -----------------------------------------------------
    def clock_now(self) -> float:
        """Текущее время по часам клиента (в тестах подменяется)."""
        return self._clock()

    def cached_day(self, key: tuple) -> Any | None:
        """Результат сбора окон на дату из кеша в памяти (None — нет/устарел).

        Ключ — ``(company_id, дата, service_ids)``: результат кешируется целиком
        на ``cache_ttl``, повторный пост в пределах TTL не обращается к API.
        """
        if self._cache_ttl <= 0:
            return None
        entry = self._day_cache.get(key)
        if entry is None:
            return None
        stored_at, value = entry
        if self._clock() - stored_at < self._cache_ttl:
            return value
        return None

    def store_day(self, key: tuple, value: Any) -> None:
        """Сохраняет результат сбора окон на дату в кеш в памяти."""
        if self._cache_ttl <= 0:
            return
        self._day_cache[key] = (self._clock(), value)

    def clear_day_cache(self) -> None:
        """Сбрасывает кеш результатов сбора по датам."""
        self._day_cache.clear()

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
        """Один GET с повторами и подробной диагностикой ошибок.

        Сообщение об ошибке: вид (лимит/доступ/не найдено/сервер/таймаут/сеть),
        HTTP-статус, код и короткое сообщение API (без токенов и ПДн),
        ``Retry-After``, номер запроса по счёту и затраченное время.
        """
        url = f"{self._base_url}/{path.lstrip('/')}"
        attempt = 0
        rate_limit_attempt = 0
        while True:
            attempt += 1
            with self._parallel:
                self._pace()
                self._request_counter += 1
                request_number = self._request_counter
                started = self._clock()
                try:
                    response = self._transport.get(
                        url,
                        params=params,
                        headers=self._headers(),
                        timeout=self._timeout,
                    )
                except Exception as exc:  # сеть/таймаут: requests и фиктивные
                    elapsed = self._clock() - started
                    kind = "timeout" if _is_timeout(exc) else "network"
                    if attempt <= self._max_retries:
                        self._sleep(self._retry_pause * attempt)
                        continue
                    raise YClientsError(
                        _format_failure(
                            kind=kind,
                            status=None,
                            request_number=request_number,
                            elapsed=elapsed,
                            reason=path,
                        ),
                        kind=kind,
                        request_number=request_number,
                        elapsed=elapsed,
                    ) from exc
            elapsed = self._clock() - started
            status = int(getattr(response, "status_code", 0) or 0)
            tokens = (self._partner_token, self._user_token)
            if status == RATE_LIMIT_STATUS:
                retry_after = _retry_after_seconds(response)
                if rate_limit_attempt < RATE_LIMIT_MAX_RETRIES:
                    rate_limit_attempt += 1
                    self._sleep(
                        retry_after
                        if retry_after is not None
                        else self._retry_pause * rate_limit_attempt
                    )
                    continue
                code, api_message = _safe_response_detail(response, tokens)
                raise YClientsError(
                    _format_failure(
                        kind="rate_limit",
                        status=status,
                        code=code,
                        api_message=api_message,
                        retry_after=retry_after,
                        request_number=request_number,
                        elapsed=elapsed,
                    ),
                    kind="rate_limit",
                    status=status,
                    api_code=code,
                    api_message=api_message,
                    retry_after=retry_after,
                    request_number=request_number,
                    elapsed=elapsed,
                )
            if status in SERVER_ERROR_STATUSES:
                if attempt <= self._max_retries:
                    self._sleep(self._retry_pause * attempt)
                    continue
                code, api_message = _safe_response_detail(response, tokens)
                raise YClientsError(
                    _format_failure(
                        kind="server",
                        status=status,
                        code=code,
                        api_message=api_message,
                        request_number=request_number,
                        elapsed=elapsed,
                    ),
                    kind="server",
                    status=status,
                    api_code=code,
                    api_message=api_message,
                    request_number=request_number,
                    elapsed=elapsed,
                )
            if status in AUTH_ERROR_STATUSES:
                code, api_message = _safe_response_detail(response, tokens)
                raise YClientsError(
                    _format_failure(
                        kind="auth",
                        status=status,
                        code=code,
                        api_message=api_message,
                        request_number=request_number,
                        elapsed=elapsed,
                    ),
                    kind="auth",
                    status=status,
                    api_code=code,
                    api_message=api_message,
                    request_number=request_number,
                    elapsed=elapsed,
                )
            if status == NOT_FOUND_STATUS:
                code, api_message = _safe_response_detail(response, tokens)
                raise YClientsError(
                    _format_failure(
                        kind="not_found",
                        status=status,
                        code=code,
                        api_message=api_message,
                        request_number=request_number,
                        elapsed=elapsed,
                        reason="проверьте company_id и staff_id",
                    ),
                    kind="not_found",
                    status=status,
                    api_code=code,
                    api_message=api_message,
                    request_number=request_number,
                    elapsed=elapsed,
                )
            if status >= 400:
                code, api_message = _safe_response_detail(response, tokens)
                raise YClientsError(
                    _format_failure(
                        kind="http",
                        status=status,
                        code=code,
                        api_message=api_message,
                        request_number=request_number,
                        elapsed=elapsed,
                    ),
                    kind="http",
                    status=status,
                    api_code=code,
                    api_message=api_message,
                    request_number=request_number,
                    elapsed=elapsed,
                )
            try:
                payload = response.json()
            except Exception as exc:  # не JSON
                raise YClientsError(
                    _format_failure(
                        kind="bad_response",
                        status=status,
                        request_number=request_number,
                        elapsed=elapsed,
                    ),
                    kind="bad_response",
                    status=status,
                    request_number=request_number,
                    elapsed=elapsed,
                ) from exc
            if isinstance(payload, dict) and payload.get("success") is False:
                code, api_message = _api_detail(payload, tokens)
                raise YClientsError(
                    _format_failure(
                        kind="bad_response",
                        status=status,
                        code=code,
                        api_message=api_message,
                        request_number=request_number,
                        elapsed=elapsed,
                    ),
                    kind="bad_response",
                    status=status,
                    api_code=code,
                    api_message=api_message,
                    request_number=request_number,
                    elapsed=elapsed,
                )
            if not isinstance(payload, dict):
                return {"success": True, "data": payload}
            return payload

    # --- методы чтения -------------------------------------------------
    def staff_field_names(self, company_id: str, day: date | None = None) -> tuple[str, ...]:
        """Имена полей объекта сотрудника из ``book_staff`` (только ключи).

        Нужно зонду (``--verbose``) и отчёту: по реальным полям видно, какие
        признаки доступности, увольнения и скрытия отдаёт API. Значения не
        возвращаются и не логируются.
        """
        params: dict[str, str] = {}
        if day is not None:
            params["date"] = day.isoformat()
        payload = self.get_json(
            STAFF_LIST_PATH.format(company_id=str(company_id).strip()), params
        )
        names: set[str] = set()
        for item in _as_list(payload.get("data")):
            if isinstance(item, dict):
                names.update(str(key) for key in item.keys())
        return tuple(sorted(names))

    def book_staff(
        self, company_id: str, day: date | None = None
    ) -> list[StaffMember]:
        """Сотрудники филиала (``book_staff``): id, имя, должность, онлайн-запись.

        Дополнительно читаются признаки «уволен», «скрыт» и «работает сегодня»
        (если API их отдаёт): book_staff возвращает всех сотрудников филиала,
        а опрашивать времена нужно только у активных и доступных онлайн-записи.
        Персональные контакты (телефон, e-mail) не читаются.
        """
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
                    fired=_marked_true(item, FIRED_FLAGS),
                    hidden=_marked_true(item, HIDDEN_FLAGS),
                    working_today=_working_today_flag(item),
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

    def staff_shift(
        self, company_id: str, staff_id: int | str, day: date
    ) -> StaffShift | None:
        """Рабочие часы сотрудника на дату (``None`` — нет пользовательского токена).

        Запуск 12Б-6: GET ``/schedule/{company_id}/{staff_id}/{start}/{end}``
        (``start = end = дата``) — расписание сотрудника на дату. Запрос идёт
        через ``get_json``: те же лимиты, повторы, кеш (ключ содержит
        company_id, staff_id и дату) и диагностика ошибок, что у ``book_times``.
        Без ``YCLIENTS_USER_TOKEN`` метод не вызывается (``None``): конец смены
        тогда неизвестен. Ошибки сети и API не скрываются.

        Запуск 12Б-7: живой ответ содержит поля ``date``, ``is_working`` и
        коллекцию ``slots`` — часы смены берутся из неё (элементы-словари с
        ``from``/``to`` и подобными полями или строки времени); при
        ``is_working = false`` мастер в этот день не работает (окон нет).
        """
        if not self._user_token:
            return None
        path = STAFF_SCHEDULE_PATH.format(
            company_id=str(company_id).strip(),
            staff_id=str(staff_id).strip(),
            start=day.isoformat(),
            end=day.isoformat(),
        )
        payload = self.get_json(path)
        return parse_staff_shift(payload, day=day, path=path)

    def positions(self, company_id: str) -> dict[int, str]:
        """Справочник должностей ``position_id → title`` (пусто — недоступен)."""
        try:
            payload = self.get_json(
                POSITIONS_PATH.format(company_id=str(company_id).strip())
            )
        except YClientsError as exc:
            if exc.kind in {"auth", "http", "not_found"}:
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


_CLIENT_CACHE: dict[tuple, YClientsClient] = {}


def clear_client_cache() -> None:
    """Забывает клиентов, созданных ``build_client`` (тесты, смена настроек)."""
    _CLIENT_CACHE.clear()


def build_client(
    *, transport: HttpTransport | None = None, **kwargs: Any
) -> YClientsClient:
    """Клиент из настроек: токены только из окружения; без токена — ошибка.

    В рантайме (без ``transport``) клиент переиспользуется: кеш ответов и кеш
    собранных окон по (company_id, дата) живут в нём и переживают повторный
    пост в пределах ``SLOTS_YCLIENTS_CACHE_SECONDS``. Тестовый транспорт или
    явные параметры дают новый экземпляр.
    """
    partner_token = config.yclients_partner_token()
    if not partner_token:
        raise YClientsNotConfigured(
            "YCLIENTS_PARTNER_TOKEN не задан — слоты YClients недоступны."
        )
    user_token = config.yclients_user_token()
    base_url = config.yclients_api_base()
    kwargs.setdefault("cache_ttl", config.slots_yclients_cache_seconds())
    kwargs.setdefault("min_interval", config.yclients_request_pause_seconds())
    use_cache = transport is None
    key = (base_url, partner_token, user_token)
    if use_cache:
        cached = _CLIENT_CACHE.get(key)
        if cached is not None:
            return cached
    client = YClientsClient(
        partner_token=partner_token,
        user_token=user_token,
        base_url=base_url,
        transport=transport,
        **kwargs,
    )
    if use_cache:
        _CLIENT_CACHE[key] = client
    return client

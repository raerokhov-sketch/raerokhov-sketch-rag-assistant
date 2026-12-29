"""Свободные окна из YClients и цепочка источников (запуск 12Б).

Порядок источников задаёт ``SLOTS_SOURCE``:

* ``yclients_then_file`` (по умолчанию) — сначала YClients, затем файл
  расписания (Google Таблица/Диск, прежний путь);
* ``yclients`` — только API, файл не читается;
* ``file`` — только файл, сетевых запросов нет.

«Данные получены» — успешный ответ API со списком сотрудников на дату по
company_id локации, даже если у всех сотрудников нет времён (тогда мест
действительно нет и файл, который может быть устаревшим, не читается).
«Данные не получены» — настройки YClients не заданы, ошибка сети/таймаут,
401/403/5xx/429 после повторов, пустой список сотрудников (признак неверного
company_id): в этих случаях бот берёт файл расписания и предупреждает
администратора.

Времена YClients — уже допустимые начала записи, поэтому ``STEP_MINUTES`` и
``MIN_SERVICE_MINUTES`` к ним не применяются: каждое время превращается в окно
``(начало, начало + MIN_SERVICE_MINUTES)``, из которого показ берёт ровно одно
начало (окно нужно только для границы «завтра до 12:00»). Прошедшее сегодня
время отбрасывается по времени проекта (Europe/Moscow), должности и имена не
меняются — только лишние пробелы убираются.

Запуск 12Б-6: время показывается, только если после него свободно не меньше
``SLOTS_MIN_GAP_MINUTES`` (30 минут) до следующей записи — следующего времени
сетки в ответе ``book_times`` — и до конца смены мастера. Конец смены берётся
из расписания сотрудника (``/schedule/{company_id}/{staff_id}/{start}/{end}``,
нужен ``YCLIENTS_USER_TOKEN``) и кэшируется по (company_id, staff_id, дата):
для мастера действует ``min(закрытие − SLOTS_MIN_SERVICE_MINUTES, конец смены −
SLOTS_MIN_GAP_MINUTES)``. Если конец смены определить нельзя (нет токена,
ошибка, пустой ответ), последнее время сетки скрывается, а администратор
получает предупреждение «Конец смены мастера не определён (YClients): последнее
время скрыто»; клиентам технические детали не показываются. Для сегодняшней
даты начала показываются не раньше «сейчас по МСК + ``SLOTS_LEAD_MINUTES``»
(60 минут, пункт 5 запуска 12Б-6).

Запуск 12Б-2 (после первой живой пробы): ``book_staff`` возвращает всех
сотрудников филиала (сотни, включая уволенных и скрытых), поэтому времена
запрашиваются только у активных и доступных онлайн-записи
(``YCLIENTS_ONLY_BOOKABLE``; при false — у всех активных). Число запросов
ограничено ``YCLIENTS_MAX_STAFF_REQUESTS``, общий бюджет времени —
``YCLIENTS_TOTAL_TIMEOUT_SECONDS``; при исчерпании результат помечается
неполным (``incomplete``) и не публикуется — бот берёт файл расписания и
предупреждает администратора «YClients: данные неполные». Результат сбора
кешируется целиком по (company_id, дата) на ``SLOTS_YCLIENTS_CACHE_SECONDS``.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .. import config, schedule
from ..config import PROJECT_TIMEZONE
from . import yclients_client as client_module
from . import yclients_export
from .free_slots_display import MIN_GAP_MINUTES, MIN_SERVICE_MINUTES
from .free_slots_schedule import (
    SOURCE_FILE,
    SOURCE_TITLES,
    SOURCE_YCLIENTS,
    ScheduleSlots,
)

logger = logging.getLogger(__name__)

# Запуск 12Б-6: конец смены мастера не определён — последнее время сетки
# скрыто (правило для администратора, клиентам технические детали не идут).
SHIFT_UNKNOWN_WARNING = (
    "Конец смены мастера не определён (YClients): последнее время скрыто."
)

YCLIENTS_FILE_FALLBACK_WARNING = "Слоты из файла: YClients недоступен."
SLOTS_UNAVAILABLE_TEXT = (
    "Свободные окна сейчас недоступны. Уточните время у администратора."
)
SLOTS_STALE_TEXT = (
    "Свободные окна сейчас недоступны: данные устарели. "
    "Уточните время у администратора."
)
ADMIN_NO_SLOTS_WARNING = (
    "Слоты не получены: ни YClients, ни файл расписания не дали данных."
)
ADMIN_FILE_STALE_WARNING = (
    "Слоты не получены / файл устарел: пост по устаревшим данным — только по "
    "подтверждению владельца."
)
ADMIN_STALE_CONFIRMED_WARNING = (
    "Пост сформирован по устаревшему файлу по подтверждению владельца."
)
SOURCE_LINE_TEMPLATE = "Источник слотов: {title}."
ADMIN_SOURCE_TEMPLATE = "Источник слотов: {title}. Данные на {clock} МСК."
SERVICE_FILTER_HINT = (
    "YClients: у всех сотрудников нет времён при непустом списке — проверьте "
    "настройку YCLIENTS_SERVICE_IDS_<LOCATION_ID> (фильтр услуги)."
)
EMPTY_STAFF_HINT = (
    "YClients: пустой список сотрудников — проверьте YCLIENTS_COMPANY_ID_"
    "<LOCATION_ID>."
)
# Запуск 12Б-2: неполный сбор (лимит запросов или бюджет времени исчерпан)
# нельзя публиковать — бот берёт файл расписания и предупреждает администратора.
YCLIENTS_INCOMPLETE_WARNING = (
    "YClients: данные неполные — опрошена только часть сотрудников, "
    "слоты взяты из файла расписания."
)
YCLIENTS_INCOMPLETE_REASONS = {
    "max_requests": "исчерпан лимит запросов к YClients (YCLIENTS_MAX_STAFF_REQUESTS)",
    "time_budget": "исчерпан бюджет времени сбора (YCLIENTS_TOTAL_TIMEOUT_SECONDS)",
    "rate_limit": "YClients ограничил частоту запросов (429)",
}
# Причина перехода к файлу расписания для администратора — коротко, без
# технических деталей (статусы и заголовки остаются в логе).
FILE_FALLBACK_REASON_TEMPLATE = "Причина перехода к файлу расписания: {reason}."
FALLBACK_REASON_TITLES = {
    "rate_limit": "лимит запросов YClients",
    "incomplete": "неполные данные YClients (лимит запросов или время)",
    "auth": "нет доступа к YClients (проверьте токены)",
    "not_found": "YClients не нашёл филиал или сотрудника (проверьте company_id)",
    "server": "ошибка на стороне YClients",
    "timeout": "превышен таймаут запроса к YClients",
    "network": "нет связи с YClients",
    "not_configured": "не заданы настройки YClients",
    "empty_staff": "YClients вернул пустой список сотрудников",
    "bad_response": "YClients вернул некорректный ответ",
    "stale_data": "данные YClients устарели",
    "http": "запрос к YClients отклонён",
}


@dataclass(frozen=True)
class YClientsDaySlots:
    """Окна YClients на дату в структурах показа (``MasterWindows``).

    ``incomplete=True`` — опрошена только часть подходящих сотрудников (лимит
    запросов или бюджет времени): такие слоты не публикуются, бот берёт файл
    расписания. ``staff_candidates`` — сколько сотрудников подходило под
    фильтр, ``staff_queried`` — по скольким запрошены времена.
    ``shift_unknown`` — мастера, у которых конец смены не определён и
    последнее время сетки скрыто (запуск 12Б-6).
    """

    day: date
    masters: tuple[schedule.MasterWindows, ...] = ()
    fetched_at: datetime | None = None
    company_id: str = ""
    staff_total: int = 0
    staff_with_times: int = 0
    service_ids: tuple[int, ...] = ()
    staff_candidates: int = 0
    staff_queried: int = 0
    incomplete: bool = False
    incomplete_reason: str = ""
    shift_unknown: tuple[str, ...] = ()


@dataclass(frozen=True)
class SlotsResolution:
    """Итог выбора источника слотов для публикации.

    ``slots=None`` — данных нет (``message`` — понятный текст клиенту).
    ``stale=True`` — файл старше ``SCHEDULE_MAX_AGE_HOURS``: клиентам не
    показываем, пост возможен только по явному подтверждению владельца.
    """

    slots: ScheduleSlots | None = None
    tomorrow_slots: ScheduleSlots | None = None
    source: str = ""
    admin_warnings: tuple[str, ...] = ()
    message: str = ""
    failure_kind: str = ""
    yclients_error: str = ""
    stale: bool = False

    @property
    def has_slots(self) -> bool:
        return self.slots is not None

    @property
    def source_title(self) -> str:
        return SOURCE_TITLES.get(self.source, "")


def _local_now(now: datetime | None) -> datetime:
    """Момент времени по Москве (единая точка времени проекта)."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo(PROJECT_TIMEZONE))


def moscow_clock(moment: datetime | None) -> str:
    """«ЧЧ:ММ» по Москве (пусто — время неизвестно)."""
    if moment is None:
        return ""
    return _local_now(moment).strftime("%H:%M")


def source_line(source: str) -> str:
    """Строка-основание «Источник слотов: YClients.» (пусто — источник неизвестен)."""
    title = SOURCE_TITLES.get(str(source or "").strip(), "")
    return SOURCE_LINE_TEMPLATE.format(title=title) if title else ""


def admin_source_line(source: str, fetched_at: datetime | None) -> str:
    """Строка администратору: источник слотов и время получения данных."""
    title = SOURCE_TITLES.get(str(source or "").strip(), "")
    if not title:
        return ""
    clock = moscow_clock(fetched_at)
    if not clock:
        return SOURCE_LINE_TEMPLATE.format(title=title)
    return ADMIN_SOURCE_TEMPLATE.format(title=title, clock=clock)


def company_id_for(location_id: str) -> str:
    """company_id локации: настройки ``YCLIENTS_COMPANY_ID_*``, затем экспорт."""
    company = config.yclients_company_id(location_id)
    if company:
        return company
    try:
        reference = yclients_export.load_export_reference()
    except Exception:  # справочник не обязателен
        return ""
    return reference.company_for_location(location_id)


def _position_for(
    staff: client_module.StaffMember,
    *,
    company_id: str,
    positions: dict[int, str],
    reference: yclients_export.ExportReference | None,
) -> str:
    """Должность сотрудника: API, справочник должностей, экспорт (без изменений)."""
    if staff.position:
        return staff.position
    if staff.position_id is not None and staff.position_id in positions:
        return positions[staff.position_id]
    if reference is not None and reference.loaded:
        found = reference.staff_for(company_id, staff.staff_id)
        if found is not None and found[1]:
            return found[1]
    return ""


def _name_for(
    staff: client_module.StaffMember,
    *,
    company_id: str,
    reference: yclients_export.ExportReference | None,
) -> str:
    """Имя сотрудника: из API, иначе из экспорта; лишние пробелы убираются."""
    if staff.name:
        return staff.name
    if reference is not None and reference.loaded:
        found = reference.staff_for(company_id, staff.staff_id)
        if found is not None:
            return found[0]
    return ""


def fallback_reason_text(kind: str) -> str:
    """Причина перехода к файлу расписания для администратора (пусто — нет)."""
    title = FALLBACK_REASON_TITLES.get(str(kind or "").strip())
    return FILE_FALLBACK_REASON_TEMPLATE.format(reason=title) if title else ""


def staff_selectable(
    staff: client_module.StaffMember,
    *,
    only_bookable: bool = True,
    company_id: str = "",
    reference: yclients_export.ExportReference | None = None,
) -> bool:
    """Нужно ли запрашивать времена этого сотрудника.

    Уволенные и скрытые не опрашиваются никогда. При ``only_bookable=True``
    (по умолчанию) нужна доступность онлайн-записи; при ``False`` опрашиваются
    все активные. Справочник экспорта (колонки «Активен», «Доступен для
    онлайн-записи») только сужает выбор: сотрудник, которого нет в API, не
    добавляется.
    """
    if staff.fired or staff.hidden:
        return False
    if only_bookable and not (staff.bookable and staff.online_booking):
        return False
    if reference is not None and reference.loaded:
        flags = reference.flags_for(company_id, staff.staff_id)
        if flags is not None:
            active, online = flags
            if active is False:
                return False
            if only_bookable and online is False:
                return False
    return True


def _ordered_for_requests(
    staff_list: list[client_module.StaffMember],
) -> list[client_module.StaffMember]:
    """Порядок опроса: сначала те, у кого сегодня рабочий день, затем прочие.

    Признак рабочего дня берётся из ответа API; если его нет, порядок ответа
    сохраняется.
    """
    indexed = list(enumerate(staff_list))
    indexed.sort(
        key=lambda pair: (0 if pair[1].working_today else 1, pair[0])
    )
    return [item for _, item in indexed]


def _allowed_starts(
    times: Sequence[int],
    *,
    shift_end: int | None = None,
    min_gap: int | None = None,
) -> tuple[tuple[int, ...], bool]:
    """Допустимые времена начала YClients и признак «последнее время скрыто».

    Запуск 12Б-6: длину окна задаёт следующее занятое место сетки (следующее
    время в ответе ``book_times``): после начала должно остаться свободно не
    меньше ``SLOTS_MIN_GAP_MINUTES`` (30 минут). Для последнего времени сетки
    длину задаёт только конец смены мастера ``shift_end``; если он неизвестен
    (``None``), время не показывается (``unknown_last=True``) — администратор
    получает предупреждение.
    """
    gap = MIN_GAP_MINUTES if min_gap is None else int(min_gap)
    ordered = sorted({int(value) for value in times})
    allowed: list[int] = []
    unknown_last = False
    for index, value in enumerate(ordered):
        following = ordered[index + 1] if index + 1 < len(ordered) else None
        if following is None:
            if shift_end is None:
                unknown_last = True
                continue
            if shift_end - value < gap:
                continue
        elif following - value < gap:
            continue
        if shift_end is not None and shift_end - value < gap:
            continue
        allowed.append(value)
    return tuple(allowed), unknown_last


def _windows_from_times(
    times: tuple[int, ...],
    *,
    day: date,
    now: datetime,
    shift_end: int | None = None,
) -> tuple[schedule.FreeWindow, ...]:
    """Времена начала YClients → окна показа (без STEP и MIN_SERVICE).

    Каждое время — готовое начало записи, поэтому окно ``(t, t + MIN_SERVICE)``
    даёт ровно один вариант начала. Прошедшее сегодня время отбрасывается.
    Запуск 12Б-6: время показывается, только если после него свободно не
    меньше ``SLOTS_MIN_GAP_MINUTES`` до следующей записи (следующего времени
    сетки) и до конца смены ``shift_end``.
    """
    allowed, _unknown_last = _allowed_starts(times, shift_end=shift_end)
    local = _local_now(now)
    floor = local.hour * 60 + local.minute if day == local.date() else None
    windows: list[schedule.FreeWindow] = []
    for value in allowed:
        if floor is not None and value <= floor:
            continue
        windows.append(
            schedule.FreeWindow(value, min(24 * 60, value + MIN_SERVICE_MINUTES))
        )
    return tuple(windows)


@dataclass(frozen=True)
class _MasterShift:
    """Расписание мастера на дату: работает ли он и до скольки (запуск 12Б-7).

    ``works = False`` — в расписании YClients ``is_working = false``: мастер в
    этот день не работает, окон нет и предупреждение «конец смены не определён»
    не нужно. ``end_minutes = None`` при ``works`` не ``False`` — конец смены
    определить нельзя (запасной вариант: последнее время сетки скрывается).
    """

    works: bool | None = None
    end_minutes: int | None = None

    @property
    def not_working(self) -> bool:
        """Мастер в этот день не работает (``is_working = false``)."""
        return self.works is False


def _master_shift(
    client: client_module.YClientsClient,
    company_id: str,
    staff_id: int,
    day: date,
) -> _MasterShift:
    """Расписание мастера на дату: работает ли и до скольки (12Б-6/12Б-7).

    Расписание сотрудника (``/schedule/{company_id}/{staff_id}/{start}/{end}``):
    ``is_working = false`` — мастер в этот день не работает (окон нет, это не
    «неизвестный конец смены»); иначе конец смены — самый поздний конец среди
    ``slots``. Любая ошибка (нет user-токена, сеть, 404, пустой ответ) не
    скрывается от лога, но и не роняет сбор окон: конец смены считается
    неизвестным, и для мастера скрывается последнее время сетки.
    """
    try:
        shift = client.staff_shift(company_id, staff_id, day)
    except client_module.YClientsError as exc:
        logger.warning(
            "YClients: расписание сотрудника id=%s на %s не получено (%s): %s",
            staff_id,
            day.isoformat(),
            exc.kind,
            exc,
        )
        return _MasterShift()
    if shift is None:
        return _MasterShift()
    if shift.working is False:
        return _MasterShift(works=False, end_minutes=None)
    if shift.end_minutes is None:
        logger.warning(
            "YClients: в расписании сотрудника id=%s на %s нет времени конца "
            "смены (поля: %s; поля элементов слотов: %s).",
            staff_id,
            day.isoformat(),
            ", ".join(shift.fields) or "нет",
            ", ".join(shift.slot_fields) or "нет",
        )
    return _MasterShift(works=shift.working, end_minutes=shift.end_minutes)


def _shift_end_for(
    client: client_module.YClientsClient,
    company_id: str,
    staff_id: int,
    day: date,
) -> int | None:
    """Конец смены мастера на дату (минуты) или ``None`` — определить нельзя.

    Обёртка над ``_master_shift`` для зонда и трассы: неработающий мастер тоже
    даёт ``None`` (окон нет).
    """
    return _master_shift(client, company_id, staff_id, day).end_minutes


def collect_yclients_day(
    location_id: str,
    day: date,
    *,
    now: datetime | None = None,
    client: client_module.YClientsClient | None = None,
) -> YClientsDaySlots:
    """Окна YClients на дату; ошибки — ``YClientsError`` (вид в ``kind``).

    Пустой список сотрудников — тоже ошибка: это признак неверного company_id.
    Сотрудники без времён пропускаются, названия должностей и имён не меняются.

    Запуск 12Б-2: времена запрашиваются только у активных сотрудников,
    доступных для онлайн-записи (``YCLIENTS_ONLY_BOOKABLE``), число запросов
    ограничено ``YCLIENTS_MAX_STAFF_REQUESTS``, общий бюджет времени —
    ``YCLIENTS_TOTAL_TIMEOUT_SECONDS``. Если опрошены не все подходящие
    сотрудники, результат помечается ``incomplete`` (бот возьмёт файл
    расписания). Готовый результат на дату кешируется целиком на
    ``SLOTS_YCLIENTS_CACHE_SECONDS``: повторный пост в пределах TTL не
    обращается к API.
    """
    moment = now or datetime.now(timezone.utc)
    company_id = company_id_for(location_id)
    if not company_id:
        raise client_module.YClientsNotConfigured(
            "YCLIENTS_COMPANY_ID_<LOCATION_ID> не задан — слоты YClients "
            "недоступны."
        )
    service_ids = config.yclients_service_ids(location_id)
    active_client = client if client is not None else client_module.build_client()
    cache_key = (company_id, day.isoformat(), service_ids)
    cached = active_client.cached_day(cache_key)
    if cached is not None:
        return cached
    reference = yclients_export.load_export_reference()
    staff_list = active_client.book_staff(company_id, day)
    if not staff_list:
        logger.warning(EMPTY_STAFF_HINT)
        raise client_module.YClientsError(
            "YClients вернул пустой список сотрудников.", kind="empty_staff"
        )
    only_bookable = config.yclients_only_bookable()
    candidates = _ordered_for_requests(
        [
            item
            for item in staff_list
            if staff_selectable(
                item,
                only_bookable=only_bookable,
                company_id=company_id,
                reference=reference,
            )
        ]
    )
    positions: dict[int, str] = {}
    if any(not item.position and item.position_id for item in candidates):
        positions = active_client.positions(company_id)
    max_requests = config.yclients_max_staff_requests()
    total_timeout = config.yclients_total_timeout_seconds()
    started = active_client.clock_now()
    masters: list[schedule.MasterWindows] = []
    staff_with_times = 0
    queried = 0
    incomplete = False
    incomplete_reason = ""
    shift_unknown: list[str] = []
    for staff in candidates:
        if queried >= max_requests:
            incomplete, incomplete_reason = True, "max_requests"
            break
        if active_client.clock_now() - started >= total_timeout:
            incomplete, incomplete_reason = True, "time_budget"
            break
        try:
            times = active_client.book_times(
                company_id, staff.staff_id, day, service_ids=service_ids
            )
        except client_module.YClientsError as exc:
            if exc.kind != "rate_limit":
                raise
            # Лимит API посреди опроса: часть сотрудников не опрошена —
            # результат неполный, публиковать его нельзя.
            logger.warning(
                "YClients: опрос сотрудников прерван лимитом запросов "
                "(опрошено %s из %s): %s",
                queried,
                len(candidates),
                exc,
            )
            incomplete, incomplete_reason = True, "rate_limit"
            break
        queried += 1
        name = _name_for(staff, company_id=company_id, reference=reference)
        if not name:
            logger.warning(
                "YClients: сотрудник id=%s без имени — пропущен.", staff.staff_id
            )
            continue
        shift_info = _master_shift(active_client, company_id, staff.staff_id, day)
        if shift_info.not_working:
            # Запуск 12Б-7: is_working = false — мастер в этот день не работает:
            # окон нет и предупреждение «конец смены не определён» не нужно.
            logger.info(
                "YClients: мастер id=%s на %s не работает (is_working=false) — "
                "пропущен.",
                staff.staff_id,
                day.isoformat(),
            )
            continue
        shift_end = shift_info.end_minutes
        _allowed, unknown_last = _allowed_starts(times, shift_end=shift_end)
        if unknown_last:
            shift_unknown.append(name)
            logger.warning(
                "YClients: конец смены мастера id=%s на %s не определён — "
                "последнее время сетки скрыто.",
                staff.staff_id,
                day.isoformat(),
            )
        windows = _windows_from_times(
            times, day=day, now=moment, shift_end=shift_end
        )
        if not windows:
            continue
        staff_with_times += 1
        masters.append(
            schedule.MasterWindows(
                master=name,
                windows=windows,
                position=_position_for(
                    staff,
                    company_id=company_id,
                    positions=positions,
                    reference=reference,
                ),
            )
        )
    if staff_with_times == 0 and not service_ids and not incomplete:
        logger.warning(SERVICE_FILTER_HINT)
    if incomplete:
        logger.warning(
            "YClients: данные неполные (%s) — опрошено %s из %s сотрудников.",
            YCLIENTS_INCOMPLETE_REASONS.get(incomplete_reason, incomplete_reason),
            queried,
            len(candidates),
        )
    fetched_at = active_client.last_fetched_at or moment
    result = YClientsDaySlots(
        day=day,
        masters=tuple(masters),
        fetched_at=fetched_at,
        company_id=company_id,
        staff_total=len(staff_list),
        staff_with_times=staff_with_times,
        service_ids=service_ids,
        staff_candidates=len(candidates),
        staff_queried=queried,
        incomplete=incomplete,
        incomplete_reason=incomplete_reason,
        shift_unknown=tuple(shift_unknown),
    )
    if not incomplete:
        # Неполный результат не кешируем: следующий пост попробует снова.
        active_client.store_day(cache_key, result)
    return result


def to_schedule_slots(day_slots: YClientsDaySlots) -> ScheduleSlots:
    """Окна YClients → та же структура, что у файла расписания (``ScheduleSlots``)."""
    return ScheduleSlots(
        day=day_slots.day,
        masters=day_slots.masters,
        fetched_at=day_slots.fetched_at,
        from_cache=False,
        source=SOURCE_YCLIENTS,
    )


def _incomplete_message(day_slots: YClientsDaySlots) -> str:
    """Текст ошибки «данные неполные» (для лога и поля ``yclients_error``)."""
    reason = YCLIENTS_INCOMPLETE_REASONS.get(
        day_slots.incomplete_reason, day_slots.incomplete_reason or "лимит"
    )
    return (
        f"YClients: данные неполные — опрошено {day_slots.staff_queried} из "
        f"{day_slots.staff_candidates} сотрудников ({reason})."
    )


def _yclients_pair(
    location_id: str,
    day: date,
    *,
    use_morning: bool,
    now: datetime,
    client: client_module.YClientsClient | None,
) -> tuple[ScheduleSlots, ScheduleSlots | None, tuple[str, ...]]:
    """Окна YClients на дату и (для поста на сегодня) на завтрашнее утро.

    Неполный сбор (лимит запросов или бюджет времени) — ошибка ``incomplete``:
    по неполным данным слоты не публикуются, бот берёт файл расписания.
    Возвращает и предупреждения администратору (запуск 12Б-6: у мастера не
    определён конец смены — последнее время сетки скрыто).
    """
    today_slots = collect_yclients_day(location_id, day, now=now, client=client)
    if today_slots.incomplete:
        raise client_module.YClientsError(
            _incomplete_message(today_slots), kind="incomplete"
        )
    warnings: list[str] = []
    if today_slots.shift_unknown:
        warnings.append(SHIFT_UNKNOWN_WARNING)
    tomorrow_slots: ScheduleSlots | None = None
    if use_morning:
        try:
            tomorrow_day = collect_yclients_day(
                location_id, day + timedelta(days=1), now=now, client=client
            )
        except client_module.YClientsError as exc:
            # Завтрашнее утро недоступно — пост строится по сегодняшним окнам.
            logger.warning("YClients: окна на завтра не получены (%s).", exc.kind)
        else:
            if tomorrow_day.incomplete:
                logger.warning(
                    "YClients: окна на завтра неполные (%s) — не показываются.",
                    tomorrow_day.incomplete_reason,
                )
            else:
                if tomorrow_day.shift_unknown:
                    warnings.append(SHIFT_UNKNOWN_WARNING)
                tomorrow_slots = to_schedule_slots(tomorrow_day)
    ttl = config.slots_yclients_cache_seconds()
    fetched_at = today_slots.fetched_at or now
    age = (_local_now(now) - _local_now(fetched_at)).total_seconds()
    if age > ttl + config.SLOTS_STALE_MARGIN_SECONDS:
        # Данные старше кеша и запаса: клиентам без обновления не показываем.
        raise client_module.YClientsError(
            "YClients: данные старше допустимого возраста.", kind="stale_data"
        )
    return to_schedule_slots(today_slots), tomorrow_slots, tuple(dict.fromkeys(warnings))


def _file_unavailable_message() -> str:
    """Понятное клиенту сообщение, когда файл расписания не дал даже строк."""
    if schedule.is_configured():
        return schedule.SCHEDULE_NO_BRANCH_TEXT
    return schedule.SCHEDULE_NOT_CONNECTED_TEXT


def _age_hours(fetched_at: datetime | None, now: datetime) -> float | None:
    """Возраст данных файла в часах (None — время получения неизвестно)."""
    if fetched_at is None:
        return None
    return (_local_now(now) - _local_now(fetched_at)).total_seconds() / 3600.0


def _resolve_file_day(
    location_id: str, day: date, file_loader
) -> tuple[ScheduleSlots | None, str]:
    """Окна файла расписания на дату; ошибка чтения не скрывается (пусто, текст)."""
    try:
        slots = file_loader(location_id, day)
    except schedule.ScheduleError as exc:
        logger.warning("Файл расписания недоступен: %s", exc)
        return None, f"file: {exc}"
    return slots, ""


@dataclass(frozen=True)
class SlotsDaysResolution:
    """Итог выбора источника для нескольких дат (запуск 12Б-4).

    ``days`` — по одной структуре ``ScheduleSlots`` на каждую запрошенную
    дату (в порядке дат); день без данных/окон остаётся пустой секцией.
    Источник и время получения — одни на весь пост.
    """

    days: tuple[ScheduleSlots, ...] = ()
    source: str = ""
    admin_warnings: tuple[str, ...] = ()
    message: str = ""
    failure_kind: str = ""
    yclients_error: str = ""
    stale: bool = False

    @property
    def has_slots(self) -> bool:
        return bool(self.days)


def resolve_slots_days(
    location_id: str,
    days: Sequence[date],
    *,
    file_loader,
    now: datetime | None = None,
    client: client_module.YClientsClient | None = None,
    allow_stale: bool = False,
    source_mode: str | None = None,
) -> SlotsDaysResolution:
    """Цепочка источников для списка дат: один источник на все даты поста.

    Сначала YClients (если режим это разрешает) — запросы и кеш по
    ``(company_id, дата)``; если хотя бы одна дата не получена (ошибка,
    неполные данные), по правилам цепочки весь пост берёт файл расписания.
    Затем файл расписания для каждой даты; день без данных остаётся пустой
    секцией «Свободных окон нет.».
    """
    moment = now or datetime.now(timezone.utc)
    dates = tuple(days)
    mode = source_mode or config.slots_source()
    admin: list[str] = []
    yclients_error = ""
    if mode in {"yclients_then_file", SOURCE_YCLIENTS}:
        try:
            collected = []
            yc_warnings: list[str] = []
            for day in dates:
                slots_day, _tomorrow, notes = _yclients_pair(
                    location_id,
                    day,
                    use_morning=False,
                    now=moment,
                    client=client,
                )
                collected.append(slots_day)
                yc_warnings.extend(notes)
        except client_module.YClientsError as exc:
            yclients_error = f"{exc.kind}: {exc}"
            logger.warning("YClients недоступен (%s): %s", exc.kind, exc)
            if mode == SOURCE_YCLIENTS:
                return SlotsDaysResolution(
                    admin_warnings=(ADMIN_NO_SLOTS_WARNING,),
                    message=SLOTS_UNAVAILABLE_TEXT,
                    failure_kind=exc.kind,
                    yclients_error=yclients_error,
                )
            admin.append(YCLIENTS_FILE_FALLBACK_WARNING)
            if exc.kind == "incomplete":
                admin.append(YCLIENTS_INCOMPLETE_WARNING)
            reason = fallback_reason_text(exc.kind)
            if reason:
                admin.append(reason)
        else:
            return SlotsDaysResolution(
                days=tuple(collected),
                source=SOURCE_YCLIENTS,
                admin_warnings=tuple(dict.fromkeys(yc_warnings)),
                message=(
                    ""
                    if any(day.visible for day in collected)
                    else schedule.SCHEDULE_NO_WINDOWS_TEXT
                ),
            )
    loaded: list[ScheduleSlots | None] = []
    fetched_at: datetime | None = None
    from_cache = False
    for day in dates:
        slots, error = _resolve_file_day(location_id, day, file_loader)
        if error:
            yclients_error = yclients_error or error
        loaded.append(slots)
        if slots is None:
            continue
        fetched_at = fetched_at or slots.fetched_at
        from_cache = from_cache or bool(getattr(slots, "from_cache", False))
    found_any = any(slots is not None for slots in loaded)
    if not found_any:
        logger.warning(
            "Слоты не получены: файл расписания не дал строк (YClients: %s).",
            yclients_error or "нет",
        )
        return SlotsDaysResolution(
            admin_warnings=(*admin, ADMIN_NO_SLOTS_WARNING),
            message=_file_unavailable_message(),
            failure_kind="file_unavailable",
            yclients_error=yclients_error,
        )
    first = next(slots for slots in loaded if slots is not None)
    source = str(getattr(first, "source", "") or SOURCE_FILE) or SOURCE_FILE
    max_age = config.schedule_max_age_hours()
    age = _age_hours(fetched_at, moment)
    # Как и для одного дня: правило 6 часов относится к сохранённой копии.
    if from_cache and age is not None and age > max_age:
        logger.warning(
            "Файл расписания старше %.0f ч (%.1f ч): клиентам не показываем.",
            max_age,
            age,
        )
        if not allow_stale:
            return SlotsDaysResolution(
                days=tuple(slots for slots in loaded if slots is not None),
                source=source,
                admin_warnings=(*admin, ADMIN_FILE_STALE_WARNING),
                message=SLOTS_STALE_TEXT,
                failure_kind="stale",
                yclients_error=yclients_error,
                stale=True,
            )
        admin.append(ADMIN_STALE_CONFIRMED_WARNING)
    result: list[ScheduleSlots] = []
    for day, slots in zip(dates, loaded):
        if slots is None:
            # День без данных остаётся секцией «Свободных окон нет.».
            slots = ScheduleSlots(
                day=day,
                masters=(),
                fetched_at=fetched_at or moment,
                from_cache=from_cache,
                source=source,
            )
        result.append(slots)
    return SlotsDaysResolution(
        days=tuple(result),
        source=source,
        admin_warnings=tuple(admin),
        message=(
            ""
            if any(day.has_rows for day in result)
            else schedule.SCHEDULE_NO_DATA_TEXT
        ),
        yclients_error=yclients_error,
    )


def resolve_slots(
    location_id: str,
    day: date,
    *,
    file_loader,
    use_morning: bool = False,
    now: datetime | None = None,
    client: client_module.YClientsClient | None = None,
    allow_stale: bool = False,
    source_mode: str | None = None,
) -> SlotsResolution:
    """Цепочка источников: YClients → файл расписания (или один из режимов).

    ``file_loader(location_id, day)`` — существующий путь файла расписания
    (``collect_schedule_slots``); возвращает ``ScheduleSlots`` или ``None``.
    Ошибки YClients не скрываются: причина пишется в лог (без токенов),
    администратор получает предупреждение, клиент — понятное сообщение.
    """
    moment = now or datetime.now(timezone.utc)
    mode = source_mode or config.slots_source()
    admin: list[str] = []
    yclients_error = ""
    if mode in {"yclients_then_file", SOURCE_YCLIENTS}:
        try:
            yc_slots, yc_tomorrow, yc_warnings = _yclients_pair(
                location_id,
                day,
                use_morning=use_morning,
                now=moment,
                client=client,
            )
        except client_module.YClientsError as exc:
            yclients_error = f"{exc.kind}: {exc}"
            logger.warning("YClients недоступен (%s): %s", exc.kind, exc)
            if mode == SOURCE_YCLIENTS:
                return SlotsResolution(
                    admin_warnings=(ADMIN_NO_SLOTS_WARNING,),
                    message=SLOTS_UNAVAILABLE_TEXT,
                    failure_kind=exc.kind,
                    yclients_error=yclients_error,
                )
            admin.append(YCLIENTS_FILE_FALLBACK_WARNING)
            if exc.kind == "incomplete":
                # Неполные данные не публикуем: администратор видит причину.
                admin.append(YCLIENTS_INCOMPLETE_WARNING)
            reason = fallback_reason_text(exc.kind)
            if reason:
                admin.append(reason)
        else:
            return SlotsResolution(
                slots=yc_slots,
                tomorrow_slots=yc_tomorrow,
                source=SOURCE_YCLIENTS,
                admin_warnings=tuple(dict.fromkeys(yc_warnings)),
                message=(
                    ""
                    if yc_slots.visible
                    else schedule.SCHEDULE_NO_WINDOWS_TEXT
                ),
            )

    try:
        slots = file_loader(location_id, day)
    except schedule.ScheduleError as exc:
        logger.warning("Файл расписания недоступен: %s", exc)
        yclients_error = yclients_error or f"file: {exc}"
        slots = None
    if slots is None:
        logger.warning(
            "Слоты не получены: файл расписания не дал строк (YClients: %s).",
            yclients_error or "нет",
        )
        return SlotsResolution(
            admin_warnings=(*admin, ADMIN_NO_SLOTS_WARNING),
            message=_file_unavailable_message(),
            failure_kind="file_unavailable",
            yclients_error=yclients_error,
        )
    source = str(getattr(slots, "source", "") or SOURCE_FILE) or SOURCE_FILE
    max_age = config.schedule_max_age_hours()
    age = _age_hours(slots.fetched_at, moment)
    # Свежий файл скачивается в момент запроса (возраст ≈ 0), поэтому правило
    # 6 часов относится к сохранённой копии: ``load_schedule`` помечает её
    # ``from_cache=True``, когда сеть недоступна и взята прошлая загрузка.
    if getattr(slots, "from_cache", False) and age is not None and age > max_age:
        logger.warning(
            "Файл расписания старше %.0f ч (%.1f ч): клиентам не показываем.",
            max_age,
            age,
        )
        if not allow_stale:
            return SlotsResolution(
                slots=slots,
                source=source,
                admin_warnings=(*admin, ADMIN_FILE_STALE_WARNING),
                message=SLOTS_STALE_TEXT,
                failure_kind="stale",
                yclients_error=yclients_error,
                stale=True,
            )
        admin.append(ADMIN_STALE_CONFIRMED_WARNING)
    tomorrow_slots: ScheduleSlots | None = None
    if use_morning:
        try:
            tomorrow_slots = file_loader(location_id, day + timedelta(days=1))
        except schedule.ScheduleError as exc:
            logger.warning("Файл расписания: окна на завтра не получены (%s).", exc)
            tomorrow_slots = None
    return SlotsResolution(
        slots=slots,
        tomorrow_slots=tomorrow_slots,
        source=source,
        admin_warnings=tuple(admin),
        message="" if slots.has_rows else schedule.SCHEDULE_NO_DATA_TEXT,
        failure_kind="" if slots.has_rows else "no_rows",
        yclients_error=yclients_error,
    )

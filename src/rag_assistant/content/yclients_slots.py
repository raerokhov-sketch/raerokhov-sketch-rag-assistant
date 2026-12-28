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
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .. import config, schedule
from ..config import PROJECT_TIMEZONE
from . import yclients_client as client_module
from . import yclients_export
from .free_slots_display import MIN_SERVICE_MINUTES
from .free_slots_schedule import (
    SOURCE_FILE,
    SOURCE_TITLES,
    SOURCE_YCLIENTS,
    ScheduleSlots,
)

logger = logging.getLogger(__name__)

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


@dataclass(frozen=True)
class YClientsDaySlots:
    """Окна YClients на дату в структурах показа (``MasterWindows``)."""

    day: date
    masters: tuple[schedule.MasterWindows, ...] = ()
    fetched_at: datetime | None = None
    company_id: str = ""
    staff_total: int = 0
    staff_with_times: int = 0
    service_ids: tuple[int, ...] = ()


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


def _windows_from_times(
    times: tuple[int, ...],
    *,
    day: date,
    now: datetime,
) -> tuple[schedule.FreeWindow, ...]:
    """Времена начала YClients → окна показа (без STEP и MIN_SERVICE).

    Каждое время — готовое начало записи, поэтому окно ``(t, t + MIN_SERVICE)``
    даёт ровно один вариант начала. Прошедшее сегодня время отбрасывается.
    """
    local = _local_now(now)
    floor = local.hour * 60 + local.minute if day == local.date() else None
    windows: list[schedule.FreeWindow] = []
    for value in times:
        if floor is not None and value <= floor:
            continue
        windows.append(
            schedule.FreeWindow(value, min(24 * 60, value + MIN_SERVICE_MINUTES))
        )
    return tuple(windows)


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
    reference = yclients_export.load_export_reference()
    staff_list = active_client.book_staff(company_id, day)
    if not staff_list:
        logger.warning(EMPTY_STAFF_HINT)
        raise client_module.YClientsError(
            "YClients вернул пустой список сотрудников.", kind="empty_staff"
        )
    positions: dict[int, str] = {}
    if any(not item.position and item.position_id for item in staff_list):
        positions = active_client.positions(company_id)
    masters: list[schedule.MasterWindows] = []
    staff_with_times = 0
    for staff in staff_list:
        if not staff.bookable or not staff.online_booking:
            continue
        times = active_client.book_times(
            company_id, staff.staff_id, day, service_ids=service_ids
        )
        name = _name_for(staff, company_id=company_id, reference=reference)
        if not name:
            logger.warning(
                "YClients: сотрудник id=%s без имени — пропущен.", staff.staff_id
            )
            continue
        windows = _windows_from_times(times, day=day, now=moment)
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
    if staff_with_times == 0 and not service_ids:
        logger.warning(SERVICE_FILTER_HINT)
    fetched_at = active_client.last_fetched_at or moment
    return YClientsDaySlots(
        day=day,
        masters=tuple(masters),
        fetched_at=fetched_at,
        company_id=company_id,
        staff_total=len(staff_list),
        staff_with_times=staff_with_times,
        service_ids=service_ids,
    )


def to_schedule_slots(day_slots: YClientsDaySlots) -> ScheduleSlots:
    """Окна YClients → та же структура, что у файла расписания (``ScheduleSlots``)."""
    return ScheduleSlots(
        day=day_slots.day,
        masters=day_slots.masters,
        fetched_at=day_slots.fetched_at,
        from_cache=False,
        source=SOURCE_YCLIENTS,
    )


def _yclients_pair(
    location_id: str,
    day: date,
    *,
    use_morning: bool,
    now: datetime,
    client: client_module.YClientsClient | None,
) -> tuple[ScheduleSlots, ScheduleSlots | None]:
    """Окна YClients на дату и (для поста на сегодня) на завтрашнее утро."""
    today_slots = collect_yclients_day(location_id, day, now=now, client=client)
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
            tomorrow_slots = to_schedule_slots(tomorrow_day)
    ttl = config.slots_yclients_cache_seconds()
    fetched_at = today_slots.fetched_at or now
    age = (_local_now(now) - _local_now(fetched_at)).total_seconds()
    if age > ttl + config.SLOTS_STALE_MARGIN_SECONDS:
        # Данные старше кеша и запаса: клиентам без обновления не показываем.
        raise client_module.YClientsError(
            "YClients: данные старше допустимого возраста.", kind="stale_data"
        )
    return to_schedule_slots(today_slots), tomorrow_slots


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
            yc_slots, yc_tomorrow = _yclients_pair(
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
        else:
            return SlotsResolution(
                slots=yc_slots,
                tomorrow_slots=yc_tomorrow,
                source=SOURCE_YCLIENTS,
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

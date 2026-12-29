"""Зондирующий скрипт YClients: запрос сотрудников и времён на дату.

Запускает владелец вручную::

    .\\.venv\\Scripts\\python.exe scripts\\yclients_probe.py --location TK_BB --verbose --limit 20

Настройки берутся только из окружения (``.env``): ``YCLIENTS_PARTNER_TOKEN``,
необязательный ``YCLIENTS_USER_TOKEN``, ``YCLIENTS_COMPANY_ID_<LOCATION_ID>``,
необязательный ``YCLIENTS_SERVICE_IDS_<LOCATION_ID>``. Скрипт делает один
запрос ``book_staff`` и до ``--limit`` запросов ``book_times`` (по умолчанию
20, только по сотрудникам, доступным для онлайн-записи) и печатает
МАСКИРОВАННУЮ сводку: сколько сотрудников, должности, количество времён у
каждого, первые три времени. Токены и полные ответы не печатаются, имена
сотрудников маскируются («Ан***»).

Диагностика (запуск 12Б-2): при ошибке печатаются вид ошибки, HTTP-статус,
код и короткое сообщение API (очищенные от токенов и ПДн), ``Retry-After``,
номер запроса и затраченное время; ``--verbose`` печатает имена полей
объекта сотрудника из ``book_staff`` (только ключи, без значений).

Диагностика (запуск 12Б-3): ``--all-times`` печатает ВСЕ времена каждого
сотрудника, а не первые три (остальной вывод не меняется). ``--trace``
проводит те же данные по всему пути до поста и печатает по каждому
сотруднику числа на каждом этапе: (а) получено от API; (б) после отбрасывания
прошедших сегодня времён; (в) после границы «сегодня + завтра до 12:00»;
(г) после лимитов показа на пост и карточку; (д) что реально попадёт в текст
поста и на карточку. Для каждого отсечённого времени называется правило или
константа, которая его отсекла. Логика не дублируется: используются те же
функции, что у бота (``_windows_from_times``, ``clip_morning``,
``slots_sections``, ``windows_block``, ``card_lines``). Публикации нет, сеть —
только обычные ``book_staff``, ``book_times`` и расписание сотрудника
(``/schedule/...`` — конец смены). Имена мастеров маскируются, токены не
печатаются.

Исследование (запуск 12Б-6): ``--compare-services`` для одного сотрудника
(``--staff-index``) и одной даты печатает времена ``book_times`` без фильтра
услуг и с фильтром ``YCLIENTS_SERVICE_IDS_<LOCATION_ID>``, а также конец смены
и поля ответа расписания сотрудника. Так видно, исчезает ли «19:00», которое
без фильтра API отдаёт по сетке, не проверяя, помещается ли услуга до
следующей записи. Данные клиентов не печатаются.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta, timezone

from rag_assistant import config, schedule
from rag_assistant.content import (
    free_slots_display,
    free_slots_schedule,
    slots_card,
    yclients_client,
    yclients_export,
    yclients_slots,
)
from rag_assistant.knowledge.locations import canonical_location_id

DEFAULT_LOCATION = "TK_BB"
DEFAULT_LIMIT = 20
PREVIEW_TIMES = 3
# «Без лимита» на промежуточном шаге трассы: так видно, что отсекает лимит на
# мастера (SLOTS_MAX_WINDOWS), а что — лимит на весь пост
# (SLOTS_MAX_WINDOWS_TOTAL).
TRACE_NO_LIMIT = 10**6


def mask_name(value: str) -> str:
    """Маска имени: первые три символа и «***» (персональные данные)."""
    text = " ".join(str(value or "").split())
    if not text:
        return "***"
    return f"{text[:3]}***"


def format_minutes(minutes: int) -> str:
    """Минуты от начала суток → «ЧЧ:ММ»."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _now() -> datetime:
    """Текущий момент (UTC); в тестах подменяется фиксированным временем."""
    return datetime.now(timezone.utc)


def _project_today(moment: datetime | None = None) -> date:
    """Сегодняшняя дата проекта (Europe/Moscow); в тестах подменяется."""
    from rag_assistant.content.post_source import project_today

    return project_today(moment)


class _TraceEntry:
    """Времена одного сотрудника по этапам пути до поста (трасса)."""

    __slots__ = (
        "member",
        "name",
        "position",
        "day_api",
        "day_windows",
        "morning_api",
        "morning_windows",
    )

    def __init__(
        self,
        member: yclients_client.StaffMember,
        *,
        name: str = "",
        position: str = "",
        day_api: tuple[int, ...] = (),
        day_windows: tuple[schedule.FreeWindow, ...] = (),
        morning_api: tuple[int, ...] = (),
        morning_windows: tuple[schedule.FreeWindow, ...] = (),
    ) -> None:
        self.member = member
        self.name = name
        self.position = position
        self.day_api = day_api
        self.day_windows = day_windows
        self.morning_api = morning_api
        self.morning_windows = morning_windows


def _window_starts(windows) -> tuple[int, ...]:
    """Времена начала окон (минуты от начала суток)."""
    return tuple(int(window.start_minute) for window in windows)


def _drop_text(values) -> str:
    """Отсечённые времена «ЧЧ:ММ, ЧЧ:ММ»; «—» — ничего не отсечено."""
    ordered = sorted({int(value) for value in values})
    return ", ".join(format_minutes(value) for value in ordered) if ordered else "—"


def _row_key(
    section_key: str, position: str, name: str
) -> tuple[str, str, str]:
    """Ключ строки публикации: (секция, должность, имя как в посте)."""
    shown = (
        free_slots_schedule._first_name(name)
        if free_slots_schedule.SLOTS_POST_SHOW_MASTERS
        else ""
    )
    return (section_key, free_slots_display.position_title(position), shown)


def _section_rows(sections) -> dict[tuple[str, str, str], tuple[int, ...]]:
    """Времена начала строк публикации: (секция, должность, имя) → времена."""
    rows: dict[tuple[str, str, str], tuple[int, ...]] = {}
    for section in sections:
        for group in section.groups:
            for master in group.masters:
                rows[(section.key, group.title, master.name)] = master.starts
    return rows


def _mask_text(text: str, names) -> str:
    """Текст поста/карточки с маскированными именами мастеров (как в зонде)."""
    masked = str(text or "")
    for full in sorted({str(name) for name in names if name}, key=len, reverse=True):
        first = free_slots_schedule._first_name(full)
        if first:
            masked = masked.replace(first, mask_name(full))
    return masked


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Сводка YClients по сотрудникам и свободным временам."
    )
    parser.add_argument(
        "--location",
        default=DEFAULT_LOCATION,
        help=f"код локации бота (по умолчанию {DEFAULT_LOCATION})",
    )
    parser.add_argument(
        "--date",
        default="",
        help="дата ГГГГ-ММ-ДД (по умолчанию сегодня по Москве)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"сколько сотрудников опрашивать (по умолчанию {DEFAULT_LIMIT})",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="напечатать имена полей объекта сотрудника из book_staff",
    )
    parser.add_argument(
        "--all-times",
        action="store_true",
        help="печатать все времена каждого сотрудника, не только первые три",
    )
    parser.add_argument(
        "--trace",
        action="store_true",
        help=(
            "показать путь времён до текста поста и карточки по этапам "
            "(прошедшие, «завтра до 12:00», лимиты показа)"
        ),
    )
    parser.add_argument(
        "--compare-services",
        action="store_true",
        help=(
            "для одного сотрудника (--staff-index) и одной даты напечатать "
            "времена book_times без фильтра услуг и с фильтром "
            "YCLIENTS_SERVICE_IDS_<LOCATION_ID>, а также конец смены"
        ),
    )
    parser.add_argument(
        "--staff-index",
        type=int,
        default=1,
        help="номер сотрудника из подходящих под фильтр (по умолчанию 1)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    location_id = str(args.location or DEFAULT_LOCATION).strip().upper()
    company_id = yclients_slots.company_id_for(location_id)
    service_ids = config.yclients_service_ids(location_id)
    if not config.yclients_partner_token():
        print(
            "YClients: не задан YCLIENTS_PARTNER_TOKEN в .env — запрос невозможен."
        )
        return 2
    if not company_id:
        print(
            f"YClients: не задан YCLIENTS_COMPANY_ID_{canonical_location_id(location_id)}"
            " в .env — запрос невозможен."
        )
        return 2
    moment = _now()
    if args.date:
        try:
            day = date.fromisoformat(str(args.date).strip())
        except ValueError:
            print(f"Некорректная дата: {args.date!r}. Ожидается ГГГГ-ММ-ДД.")
            return 2
    else:
        day = _project_today(moment)

    print(f"Локация: {location_id}, филиал: {company_id}, дата: {day:%d.%m.%Y}")
    print(
        "Фильтр услуг: "
        + (", ".join(str(value) for value in service_ids) if service_ids else "нет")
    )
    limit = max(0, int(args.limit if args.limit is not None else DEFAULT_LIMIT))
    try:
        client = yclients_client.build_client()
        staff = client.book_staff(company_id, day)
    except yclients_client.YClientsError as exc:
        print(f"YClients: запрос сотрудников не выполнен — {exc}")
        return 1
    if args.verbose:
        try:
            fields = client.staff_field_names(company_id, day)
        except yclients_client.YClientsError as exc:
            print(f"YClients: поля сотрудника не получены — {exc}")
            fields = ()
        if fields:
            print("Поля сотрудника (book_staff): " + ", ".join(fields))
    if not staff:
        print(
            "YClients: список сотрудников пуст — проверьте "
            f"YCLIENTS_COMPANY_ID_{canonical_location_id(location_id)}."
        )
        return 1
    only_bookable = config.yclients_only_bookable()
    reference = yclients_export.load_export_reference()
    candidates = [
        member
        for member in staff
        if yclients_slots.staff_selectable(
            member,
            only_bookable=only_bookable,
            company_id=company_id,
            reference=reference,
        )
    ]
    print(f"Сотрудников в ответе: {len(staff)}")
    print(
        f"Подходящих под фильтр (онлайн-запись: "
        f"{'да' if only_bookable else 'не важна'}): {len(candidates)}"
    )
    if args.compare_services:
        compare_services(
            client=client,
            company_id=company_id,
            day=day,
            service_ids=service_ids,
            candidates=candidates,
            staff_index=args.staff_index,
        )
        return 0
    probe_limit = min(limit, len(candidates))
    if probe_limit < len(candidates):
        print(
            f"Будет опрошено: {probe_limit} из {len(candidates)} "
            f"(--limit {limit}); по остальным времена не запрашиваются."
        )
    with_times = 0
    collected: list[tuple[yclients_client.StaffMember, tuple[int, ...]]] = []
    try:
        for index, member in enumerate(candidates[:probe_limit], start=1):
            print(
                f"  {index}. {mask_name(member.name)} · "
                f"{member.position or 'должность не указана'} · "
                f"онлайн-запись: {'да' if member.online_booking else 'нет'} · "
                f"активен: {'да' if member.active else 'нет'}"
            )
            times = client.book_times(
                company_id, member.staff_id, day, service_ids=service_ids
            )
            collected.append((member, times))
            if times:
                with_times += 1
            shown = times if args.all_times else times[:PREVIEW_TIMES]
            preview = ", ".join(format_minutes(value) for value in shown)
            label = "все" if args.all_times else "первые"
            print(
                f"     времён: {len(times)}"
                + (f" · {label}: {preview}" if preview else "")
            )
    except yclients_client.YClientsError as exc:
        print(f"YClients: запрос времён не выполнен — {exc}")
        if exc.kind == "rate_limit":
            print(
                "Подсказка: лимит запросов API — уменьшите --limit или "
                "увеличьте паузу YCLIENTS_REQUEST_PAUSE_SECONDS."
            )
        return 1
    print(
        f"Сотрудников со свободными временами: {with_times} из {probe_limit} "
        f"(всего в ответе {len(staff)})"
    )
    if not with_times and not service_ids:
        print(
            "Подсказка: пусто у всех при непустом списке — проверьте "
            "YCLIENTS_SERVICE_IDS_<LOCATION_ID>."
        )
    if args.trace:
        trace_post(
            client=client,
            company_id=company_id,
            day=day,
            service_ids=service_ids,
            collected=collected,
            reference=reference,
            now=moment,
        )
    return 0


def compare_services(
    *,
    client: yclients_client.YClientsClient,
    company_id: str,
    day: date,
    service_ids: tuple[int, ...],
    candidates: list[yclients_client.StaffMember],
    staff_index: int = 1,
) -> None:
    """Сравнение времён ``book_times`` без фильтра услуг и с фильтром (12Б-6).

    Для одного сотрудника (``--staff-index``) и одной даты печатаются два
    списка времён: без фильтра услуг и с фильтром услуг локации
    (``YCLIENTS_SERVICE_IDS_<LOCATION_ID>``). Так видно, исчезает ли «19:00»:
    без фильтра ``book_times`` отдаёт времена по сетке и не проверяет,
    помещается ли услуга до следующей записи. Имена сотрудников маскируются,
    токены и данные клиентов не печатаются.
    """
    if not candidates:
        print("Сотрудников, подходящих под фильтр, нет — сравнивать нечего.")
        return
    index = min(max(1, int(staff_index)), len(candidates))
    member = candidates[index - 1]
    print(
        f"Сравнение услуг: сотрудник №{index} из {len(candidates)} · "
        f"{mask_name(member.name)} · "
        f"{member.position or 'должность не указана'}"
    )
    try:
        free_times = client.book_times(company_id, member.staff_id, day)
    except yclients_client.YClientsError as exc:
        print(f"  YClients: времена без фильтра услуг не получены — {exc}")
        free_times = ()
    print(
        f"  без фильтра услуг: {len(free_times)} · "
        f"{', '.join(format_minutes(value) for value in free_times) or '—'}"
    )
    if not service_ids:
        print(
            "  фильтр услуг не задан (YCLIENTS_SERVICE_IDS_<LOCATION_ID>): "
            "времена с фильтром не запрашиваются."
        )
        print(
            "  Как подобрать service_id по должности без данных клиентов: "
            "GET /services/{company_id} (услуги филиала) и "
            "GET /staff/{company_id} (сотрудники и должности) — оставить "
            "услуги нужной должности и записать их ID через запятую в "
            "YCLIENTS_SERVICE_IDS_<LOCATION_ID>."
        )
    else:
        try:
            filtered = client.book_times(
                company_id, member.staff_id, day, service_ids=service_ids
            )
        except yclients_client.YClientsError as exc:
            print(f"  YClients: времена с фильтром услуг не получены — {exc}")
            filtered = ()
        print(
            f"  с фильтром услуг ({', '.join(str(v) for v in service_ids)}): "
            f"{len(filtered)} · "
            f"{', '.join(format_minutes(value) for value in filtered) or '—'}"
        )
        dropped = sorted(set(free_times) - set(filtered))
        print(
            "  исчезли с фильтром: "
            f"{', '.join(format_minutes(value) for value in dropped) or '—'}"
        )
    try:
        shift = client.staff_shift(company_id, member.staff_id, day)
    except yclients_client.YClientsError as exc:
        print(f"  расписание сотрудника не получено — {exc}")
        shift = None
    if shift is None:
        print(
            "  конец смены: не определён (нет YCLIENTS_USER_TOKEN или метод "
            "недоступен) — последнее время сетки скрывается."
        )
        return
    print(
        f"  расписание сотрудника: путь {shift.path} · поля: "
        f"{', '.join(shift.fields) or 'нет'}"
    )
    print(
        "  поля элементов slots: "
        f"{', '.join(shift.slot_fields) or 'нет'}"
    )
    if shift.working is False:
        print(
            "  мастер в этот день не работает (is_working=false): окон нет, "
            "предупреждение о неизвестном конце смены не нужно."
        )
        return
    if shift.end_minutes is None:
        print("  конец смены: в ответе не найдено поле времени окончания.")
        if shift.structure:
            print("  структура ответа (типы и ключи, без значений):")
            for line in shift.structure:
                print(f"    {line}")
    else:
        print(f"  конец смены: {format_minutes(shift.end_minutes)}")


def trace_post(
    *,
    client: yclients_client.YClientsClient,
    company_id: str,
    day: date,
    service_ids: tuple[int, ...],
    collected: list[tuple[yclients_client.StaffMember, tuple[int, ...]]],
    reference: yclients_export.ExportReference | None,
    now: datetime,
) -> None:
    """Путь до поста по этапам теми же функциями, что у бота.

    Сеть — только ``book_times`` на завтрашнее утро (для поста на сегодня);
    публикации нет, имена мастеров маскируются как в остальном выводе зонда.
    """
    today = _project_today(now)
    morning_day = day + timedelta(days=1) if day == today else None
    clock = yclients_slots.moscow_clock(now)
    print("Трасса пути до поста (те же функции, что у бота; публикации нет):")
    print(
        "  Лимиты: SLOTS_MAX_WINDOWS={} (на мастера), "
        "SLOTS_MAX_WINDOWS_TOTAL={} (на пост), MIN_MASTER_WINDOWS={}; "
        "SLOTS_POST_SHOW_MASTERS={}, MAX_START_TIMES={}.".format(
            free_slots_display.MAX_WINDOWS,
            free_slots_display.MAX_WINDOWS_TOTAL,
            free_slots_display.MIN_MASTER_WINDOWS,
            "да" if free_slots_schedule.SLOTS_POST_SHOW_MASTERS else "нет",
            free_slots_schedule.MAX_START_TIMES,
        )
    )
    print(
        "  Правила: прошедшие сегодня времена (сейчас {} МСК); "
        "отступ сегодня SLOTS_LEAD_MINUTES={} (начала не раньше «сейчас + "
        "отступ»); минимальное окно после начала SLOTS_MIN_GAP_MINUTES={}; "
        "«завтра до 12:00» — MORNING_END_MINUTES={} как «начало ≤ 12:00»; "
        "правило закрытия — закрытие минус SLOTS_MIN_SERVICE_MINUTES={}.".format(
            clock,
            free_slots_display.LEAD_MINUTES,
            free_slots_display.MIN_GAP_MINUTES,
            free_slots_display.MORNING_END_MINUTES,
            free_slots_display.MIN_SERVICE_MINUTES,
        )
    )
    if morning_day is None:
        print(
            f"  Пост на {day:%d.%m.%Y}: только «Сегодня» — завтрашнее утро "
            "добавляется лишь к посту на сегодняшнюю дату."
        )
    else:
        print(
            f"  Пост на {day:%d.%m.%Y}: «Сегодня» и «Завтра утром» "
            f"({morning_day:%d.%m.%Y}); на завтра опрашиваются те же сотрудники."
        )
    entries: list[_TraceEntry] = []
    for member, times in collected:
        name = yclients_slots._name_for(
            member, company_id=company_id, reference=reference
        )
        position = yclients_slots._position_for(
            member, company_id=company_id, positions={}, reference=reference
        )
        day_shift = yclients_slots._master_shift(
            client, company_id, member.staff_id, day
        )
        day_windows = (
            ()
            if day_shift.not_working
            else yclients_slots._windows_from_times(
                times, day=day, now=now, shift_end=day_shift.end_minutes
            )
        )
        morning_api: tuple[int, ...] = ()
        morning_windows: tuple[schedule.FreeWindow, ...] = ()
        if morning_day is not None:
            try:
                morning_api = client.book_times(
                    company_id,
                    member.staff_id,
                    morning_day,
                    service_ids=service_ids,
                )
            except yclients_client.YClientsError as exc:
                print(f"  YClients: времена на завтра не получены — {exc}")
            else:
                morning_shift = yclients_slots._master_shift(
                    client, company_id, member.staff_id, morning_day
                )
                morning_windows = (
                    ()
                    if morning_shift.not_working
                    else yclients_slots._windows_from_times(
                        morning_api,
                        day=morning_day,
                        now=now,
                        shift_end=morning_shift.end_minutes,
                    )
                )
        entries.append(
            _TraceEntry(
                member=member,
                name=name,
                position=position,
                day_api=times,
                day_windows=day_windows,
                morning_api=morning_api,
                morning_windows=morning_windows,
            )
        )
    slots = free_slots_schedule.ScheduleSlots(
        day=day,
        masters=tuple(
            schedule.MasterWindows(
                master=entry.name,
                windows=entry.day_windows,
                position=entry.position,
            )
            for entry in entries
            if entry.name and entry.day_windows
        ),
        fetched_at=now,
        source=free_slots_schedule.SOURCE_YCLIENTS,
    )
    tomorrow_slots = None
    if morning_day is not None:
        tomorrow_slots = free_slots_schedule.ScheduleSlots(
            day=morning_day,
            masters=tuple(
                schedule.MasterWindows(
                    master=entry.name,
                    windows=entry.morning_windows,
                    position=entry.position,
                )
                for entry in entries
                if entry.name and entry.morning_windows
            ),
            fetched_at=now,
            source=free_slots_schedule.SOURCE_YCLIENTS,
        )
    # Те же вызовы, что у бота: текст поста и карточка строятся из секций.
    sections = free_slots_schedule.slots_sections(
        slots, tomorrow_slots=tomorrow_slots, today=today, now=now
    )
    # Промежуточный шаг «только лимит на мастера»: лимит на пост отключён,
    # поэтому видно, какое время отсекает каждый лимит.
    after_master = free_slots_schedule.slots_sections(
        slots,
        tomorrow_slots=tomorrow_slots,
        today=today,
        limit_total=TRACE_NO_LIMIT,
        now=now,
    )
    final_rows = _section_rows(sections)
    master_rows = _section_rows(after_master)
    row_counts: dict[tuple[str, str], int] = {}
    for entry in entries:
        if not entry.name:
            continue
        key = _row_key(
            free_slots_display.SECTION_TODAY, entry.position, entry.name
        )[1:]
        row_counts[key] = row_counts.get(key, 0) + 1
    merged_post = not any(
        group.has_title for section in sections for group in section.groups
    ) and not free_slots_display.has_master_names(sections)
    for index, entry in enumerate(entries, start=1):
        day_starts = _window_starts(entry.day_windows)
        morning_past = _window_starts(entry.morning_windows)
        morning_clipped = tuple(
            window.start_minute
            for window in entry.morning_windows
            if free_slots_display.clip_morning(
                (window.start_minute, window.end_minute)
            )
            is not None
        )
        dropped_past = {
            value for value in entry.day_api if value not in set(day_starts)
        }
        dropped_past_morning = {
            value for value in entry.morning_api if value not in set(morning_past)
        }
        dropped_morning = set(morning_past) - set(morning_clipped)
        print(
            f"  {index}. {mask_name(entry.name)} · "
            f"{entry.position or 'должность не указана'}"
        )
        print(
            f"     (а) получено от API: "
            f"{len(entry.day_api) + len(entry.morning_api)} · сегодня "
            f"{len(entry.day_api)}, завтра {len(entry.morning_api)}"
        )
        if dropped_past or dropped_past_morning:
            past_note = f"прошедшее сегодня время (сейчас {clock} МСК)"
        else:
            past_note = "правило не сработало"
        print(
            f"     (б) после прошедших сегодня: "
            f"{len(day_starts) + len(morning_past)} · отсечено: "
            f"{_drop_text((*dropped_past, *dropped_past_morning))} ({past_note})"
        )
        if morning_day is None:
            print(
                f"     (в) после границы «сегодня + завтра до 12:00»: "
                f"{len(day_starts)} · граница не применяется (пост не на сегодня)"
            )
        else:
            print(
                f"     (в) после границы «сегодня + завтра до 12:00»: "
                f"{len(day_starts) + len(morning_clipped)} · отсечено: "
                f"{_drop_text(dropped_morning)} (граница «завтра до 12:00»: "
                f"MORNING_END_MINUTES={free_slots_display.MORNING_END_MINUTES}, "
                f"SLOTS_MIN_SERVICE_MINUTES="
                f"{free_slots_display.MIN_SERVICE_MINUTES})"
            )
        if not entry.name:
            print("     (г) лимиты: сотрудник без имени пропускается (_name_for)")
            print("     (д) в тексте поста: 0 · на карточке: 0")
            continue
        day_key = _row_key(
            free_slots_display.SECTION_TODAY, entry.position, entry.name
        )
        morning_key = _row_key(
            free_slots_display.SECTION_TOMORROW, entry.position, entry.name
        )
        day_before = set(day_starts)
        morning_before = set(morning_clipped)
        day_master = set(master_rows.get(day_key, ()))
        morning_master = set(master_rows.get(morning_key, ()))
        day_final = set(final_rows.get(day_key, ()))
        morning_final = set(final_rows.get(morning_key, ()))
        dropped_by_master = (day_before - day_master) | (
            morning_before - morning_master
        )
        dropped_by_total = (day_master - day_final) | (
            morning_master - morning_final
        )
        final_count = len(day_final) + len(morning_final)
        shared = row_counts.get((day_key[1], day_key[2]), 0) > 1
        shared_note = (
            " · строка общая: имена скрыты или совпадают" if shared else ""
        )
        removed = bool(day_master or morning_master) and not final_count
        removed_note = " · строка мастера убрана целиком" if removed else ""
        print(
            f"     (г) после лимитов на пост и карточку: {final_count}"
            f" · отсечено: {_drop_text(dropped_by_master)} "
            f"(SLOTS_MAX_WINDOWS={free_slots_display.MAX_WINDOWS} на мастера); "
            f"{_drop_text(dropped_by_total)} "
            f"(SLOTS_MAX_WINDOWS_TOTAL="
            f"{free_slots_display.MAX_WINDOWS_TOTAL} на пост, сначала "
            f"сокращение до MIN_MASTER_WINDOWS="
            f"{free_slots_display.MIN_MASTER_WINDOWS})"
            f"{shared_note}{removed_note}"
        )
        if morning_day is None:
            times_text = f"сегодня: {_drop_text(day_final)}"
        else:
            times_text = (
                f"сегодня: {_drop_text(day_final)}; завтра: "
                f"{_drop_text(morning_final)}"
            )
        post_part = (
            f"общий список без имён (MAX_START_TIMES="
            f"{free_slots_schedule.MAX_START_TIMES})"
            if merged_post
            else str(final_count)
        )
        print(
            f"     (д) в тексте поста: {post_part} · на карточке: "
            f"{final_count} · {times_text}"
        )
    names = [entry.name for entry in entries if entry.name]
    post_block = free_slots_schedule.windows_block(
        slots, tomorrow_slots=tomorrow_slots, today=today, now=now
    )
    print("  Текст поста (блок окон; имена замаскированы):")
    for line in (post_block or "—").splitlines():
        print(f"    {_mask_text(line, names)}")
    if merged_post:
        print(
            "     Замечание: пост — общий список без имён и должностей "
            f"(MAX_START_TIMES={free_slots_schedule.MAX_START_TIMES}), разбивка "
            "по сотрудникам в тексте не выводится."
        )
    print("  Карточка (строки; имена замаскированы):")
    for line in slots_card.card_lines(sections) or ("—",):
        print(f"    {_mask_text(line, names)}")
    print(
        "  Показ времён: YClients — каждое время начала как есть "
        "(«20:00, 21:30»), интервалы не объединяются (build_section "
        "exact_starts=True). Файл расписания — варианты внутри интервала через "
        f"SLOTS_STEP_MINUTES={free_slots_display.STEP_MINUTES} (последнее начало "
        "= конец − SLOTS_MIN_SERVICE_MINUTES="
        f"{free_slots_display.MIN_SERVICE_MINUTES}, например 14:20 → 17:20 → "
        "20:20) и MIN_VISIBLE_WINDOW_MINUTES="
        f"{schedule.MIN_VISIBLE_WINDOW_MINUTES} скрывает короткие окна."
    )
    print(
        "  Карточка строится из тех же секций, что текст поста (те же лимиты); "
        "render_slots_card сокращает времена только при нехватке места в панели."
    )


if __name__ == "__main__":
    sys.exit(main())




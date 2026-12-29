"""Свободные окошки 12Б-6: минимальное окно, отступ сегодня, конец смены.

Проверяется по реальным замечаниям владельца:

* окно, начинающееся за минуту до записи (19:00 при записи на 19:01), не
  показывается: после начала должно остаться свободно не меньше
  ``SLOTS_MIN_GAP_MINUTES`` (30 минут — стрижка норма);
* конец смены мастера берётся из расписания сотрудника YClients: смена до
  21:00 даёт последнее начало 20:30, смена до 22:00 — 21:00 (21:30 нельзя);
* если конец смены определить нельзя, последнее время сетки скрывается и
  администратор получает предупреждение (клиентам технические детали не идут);
* для сегодняшней даты действует отступ ``SLOTS_LEAD_MINUTES`` = 60 минут
  (в 12:00 первые слоты с 13:00), на другие даты он не распространяется;
* «завтра до 12:00» — это «начало ≤ 12:00»: 11:30 и 12:00 допустимы, 12:30 нет;
* выбор времён не всегда ранний (якоря 11:00 / 14:30 / 18:30) и мастера одной
  должности не повторяют времена, пока есть альтернативы;
* правило закрытия, диапазоны дат (12Б-4), части дня (12Б-5) и согласованность
  карточки с текстом поста остаются в силе.

HTTP, время и окружение подменены: реальных запросов и обращений к модели нет.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from rag_assistant import schedule as schedule_module
from rag_assistant.content import free_slots_display as display
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content import slots_card
from rag_assistant.content import yclients_client, yclients_export, yclients_slots
from rag_assistant.knowledge.locations import LOCATION_TK_BB

PARTNER_TOKEN = "partner-token-12b6"
USER_TOKEN = "user-token-12b6"
COMPANY = "183947"
API_BASE = "https://api.yclients.com/api/v1"
# 28.12.2026, 09:00 МСК — «сегодня» и время получения данных.
TODAY = date(2026, 12, 28)
TOMORROW = date(2026, 12, 29)
DAY_AFTER = date(2026, 12, 30)
NOW = datetime(2026, 12, 28, 9, 0, tzinfo=timezone(timedelta(hours=3)))
CLOSE_MINUTES = 22 * 60
POSITION = "Мастер маникюра"
NOON = datetime(2026, 12, 28, 12, 0, tzinfo=timezone(timedelta(hours=3)))


class FakeResponse:
    """Ответ HTTP для подмены сетевого слоя."""

    def __init__(self, status_code: int = 200, payload=None):
        self.status_code = int(status_code)
        self._payload = {} if payload is None else payload
        self.headers: dict = {}

    def json(self):
        return self._payload


class FakeTransport:
    """Фиктивный HTTP-транспорт: очереди ответов по префиксу пути."""

    def __init__(self, routes=None):
        self.calls: list[str] = []
        self.routes = {key: list(value) for key, value in (routes or {}).items()}

    def get(self, url, params=None, headers=None, timeout=None):
        path = url.split("/api/v1", 1)[-1]
        self.calls.append(path)
        for key in sorted(self.routes, key=len, reverse=True):
            if path.startswith(key):
                queue = self.routes[key]
                item = queue[0] if len(queue) == 1 else queue.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
        raise AssertionError(f"нет заготовленного ответа для {path}")


def staff_payload(*items) -> FakeResponse:
    """Ответ ``book_staff``: пары (id, имя, должность, онлайн-запись)."""
    return FakeResponse(
        200,
        {
            "success": True,
            "data": [
                {
                    "id": staff_id,
                    "name": name,
                    "position": {"title": position},
                    "bookable": True,
                    "is_online": online,
                }
                for staff_id, name, position, online in items
            ],
        },
    )


def times_payload(*times: str) -> FakeResponse:
    """Ответ ``book_times``: времена начала записи."""
    return FakeResponse(
        200, {"success": True, "data": [{"time": value} for value in times]}
    )


def shift_payload(end: str = "22:00", start: str = "10:00") -> FakeResponse:
    """Ответ расписания сотрудника: рабочие часы на дату."""
    return FakeResponse(
        200,
        {"success": True, "data": [{"time_start": start, "time_end": end}]},
    )


def make_client(transport: FakeTransport, *, now: datetime = NOW):
    """Клиент YClients с фиктивным транспортом: без сети, паузы и кеша."""
    return yclients_client.YClientsClient(
        partner_token=PARTNER_TOKEN,
        user_token=USER_TOKEN,
        base_url=API_BASE,
        transport=transport,
        min_interval=0,
        retry_pause=0,
        cache_ttl=0,
        now=lambda: now,
        sleep=lambda _seconds: None,
        clock=lambda: 0.0,
    )


def configure_yclients(monkeypatch) -> None:
    """Фиктивные токены и company_id в окружении (значения не настоящие)."""
    monkeypatch.setenv("YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    monkeypatch.setenv("YCLIENTS_USER_TOKEN", USER_TOKEN)
    monkeypatch.setenv("YCLIENTS_COMPANY_ID_TK_BB", COMPANY)


@pytest.fixture(autouse=True)
def gap_lead_limits(monkeypatch):
    """Явные значения настроек: тест не зависит от локального .env."""
    for name in (
        "SLOTS_SOURCE",
        "YCLIENTS_SERVICE_IDS_TK_BB",
        "YCLIENTS_EXPORT_DIR",
        "SLOTS_YCLIENTS_CACHE_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(display, "MAX_WINDOWS", 4)
    monkeypatch.setattr(display, "MAX_WINDOWS_TOTAL", 8)
    monkeypatch.setattr(display, "MAX_TEXT_WINDOWS_TOTAL", 16)
    monkeypatch.setattr(display, "MIN_SERVICE_MINUTES", 60)
    monkeypatch.setattr(display, "STEP_MINUTES", 180)
    monkeypatch.setattr(display, "MIN_GAP_MINUTES", 30)
    monkeypatch.setattr(display, "LEAD_MINUTES", 60)
    monkeypatch.setattr(yclients_slots, "MIN_GAP_MINUTES", 30)
    monkeypatch.setattr(slots_post, "SLOTS_POST_SHOW_MASTERS", True)
    yclients_export.clear_export_cache()
    yield
    yclients_export.clear_export_cache()


def _clocks(values) -> list[str]:
    return [display.clock_text(value) for value in values]


def _one_master_day(
    monkeypatch,
    *,
    day: date = TODAY,
    now: datetime = NOW,
    times: tuple[str, ...] = (),
    shift_end: str | None = "22:00",
    name: str = "Карина",
):
    """Окна YClients одного мастера на дату (сеть подменена)."""
    configure_yclients(monkeypatch)
    routes = {
        "/book_staff": [staff_payload((11, name, POSITION, True))],
        "/book_times": [times_payload(*times)],
    }
    if shift_end is not None:
        routes["/schedule"] = [shift_payload(shift_end)]
    client = make_client(FakeTransport(routes), now=now)
    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, day, now=now, client=client
    )
    return yclients_slots.to_schedule_slots(day_slots), day_slots


def _section_starts(day_slots) -> list[str]:
    """Времена начала, которые реально покажет пост (секция «Сегодня»)."""
    slots = yclients_slots.to_schedule_slots(day_slots)
    sections = slots_post.slots_sections(
        slots, today=slots.day, close_minutes=CLOSE_MINUTES
    )
    return _clocks(sections[0].starts) if sections else []


def _rows(*masters):
    """Строки секции: ``(имя, [(начало, конец), ...])`` одной должности."""
    return [
        (POSITION, name, [(start, start + 30) for start in starts])
        for name, starts in masters
    ]


def _times(*clocks: str) -> tuple[int, ...]:
    result: list[int] = []
    for value in clocks:
        hour, minute = value.split(":")
        result.append(int(hour) * 60 + int(minute))
    return tuple(result)


# --- минимальное окно 30 минут -------------------------------------------------


def test_1900_not_shown_when_next_time_is_1901(monkeypatch):
    """19:00 при следующем времени сетки 19:01 не показывается: 1 минута < 30."""
    _slots, day_slots = _one_master_day(
        monkeypatch,
        day=TOMORROW,
        times=("18:00", "19:00", "19:01", "20:00"),
        shift_end="22:00",
    )

    starts = _clocks(
        window.start_minute for window in day_slots.masters[0].windows
    )

    assert "19:00" not in starts
    assert starts == ["18:00", "19:01", "20:00"]


def test_thirty_minute_window_is_shown_in_file_and_yclients(monkeypatch):
    """Окно ровно 30 минут — норма (стрижка): время начала показывается."""
    # YClients: следующее время сетки ровно через 30 минут, смена до 22:00.
    _slots, day_slots = _one_master_day(
        monkeypatch,
        day=TOMORROW,
        times=("10:00", "10:30"),
        shift_end="22:00",
    )
    starts = _clocks(window.start_minute for window in day_slots.masters[0].windows)
    assert starts == ["10:00", "10:30"]

    # Файл расписания: интервал 10:00–10:30 даёт одно время начала.
    section = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        [(POSITION, "Карина", [(10 * 60, 10 * 60 + 30)])],
        close_minutes=CLOSE_MINUTES,
    )
    assert _clocks(section.groups[0].masters[0].starts) == ["10:00"]
    # Интервал короче 30 минут времени начала не даёт.
    short = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        [(POSITION, "Карина", [(10 * 60, 10 * 60 + 29)])],
        close_minutes=CLOSE_MINUTES,
    )
    assert short.groups == ()


# --- конец смены мастера ------------------------------------------------------


def test_shift_end_2100_gives_last_start_2030(monkeypatch):
    """Смена до 21:00: последнее начало 20:30, «21:00» не показывается."""
    _slots, day_slots = _one_master_day(
        monkeypatch,
        day=TOMORROW,
        times=("18:00", "20:00", "20:30", "21:00"),
        shift_end="21:00",
    )

    starts = _section_starts(day_slots)

    assert "20:30" in starts
    assert "21:00" not in starts
    assert starts == ["18:00", "20:00", "20:30"]


def test_shift_end_2200_allows_2100_and_hides_2130(monkeypatch):
    """Смена до 22:00: 21:00 допустимо, 21:30 — нет (правило закрытия 22:00)."""
    _slots, day_slots = _one_master_day(
        monkeypatch,
        day=TOMORROW,
        times=("19:00", "20:00", "21:00", "21:30"),
        shift_end="22:00",
    )

    starts = _section_starts(day_slots)

    assert "21:00" in starts
    assert "21:30" not in starts
    assert starts == ["19:00", "20:00", "21:00"]

    # Без правила закрытия салона 21:30 тоже не проходит: до конца смены 30 минут
    # есть, но правило закрытия (22:00 − 60) оставляет 21:00 последним началом.
    late = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        [(POSITION, "Карина", [(21 * 60, 21 * 60 + 30), (21 * 60 + 30, 22 * 60)])],
        exact_starts=True,
        close_minutes=CLOSE_MINUTES,
    )
    assert _clocks(late.groups[0].masters[0].starts) == ["21:00"]


def test_unknown_shift_end_hides_last_time_and_warns_admin(monkeypatch):
    """Конец смены не определён: последнее время сетки скрыто, админу сигнал."""
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", POSITION, True))],
            "/book_times": [times_payload("10:00", "12:00", "21:00")],
            # Расписания сотрудника нет: запрос /schedule вернёт ошибку.
        }
    )
    client = make_client(transport)

    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    starts = _clocks(window.start_minute for window in day_slots.masters[0].windows)
    assert "21:00" not in starts
    assert starts == ["10:00", "12:00"]
    assert day_slots.shift_unknown == ("Карина",)

    resolution = yclients_slots.resolve_slots(
        LOCATION_TK_BB,
        TODAY,
        file_loader=lambda location_id, day: None,
        now=NOW,
        client=client,
    )
    assert resolution.source == yclients_slots.SOURCE_YCLIENTS
    assert yclients_slots.SHIFT_UNKNOWN_WARNING in resolution.admin_warnings
    assert "Конец смены мастера не определён" in yclients_slots.SHIFT_UNKNOWN_WARNING

# --- отступ от текущего времени для сегодняшней даты --------------------------


def test_today_lead_is_sixty_and_tomorrow_has_no_lead(monkeypatch):
    """В 12:00 сегодня начала с 13:00; на завтра отступ не применяется."""
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", POSITION, True))],
            "/book_times": [
                times_payload("12:00", "12:30", "13:00", "14:00"),  # сегодня
                times_payload("10:00", "11:00", "12:00"),  # завтра
            ],
            "/schedule": [shift_payload("22:00"), shift_payload("22:00")],
        }
    )
    client = make_client(transport, now=NOON)
    today_slots = yclients_slots.to_schedule_slots(
        yclients_slots.collect_yclients_day(
            LOCATION_TK_BB, TODAY, now=NOON, client=client
        )
    )
    tomorrow_slots = yclients_slots.to_schedule_slots(
        yclients_slots.collect_yclients_day(
            LOCATION_TK_BB, TOMORROW, now=NOON, client=client
        )
    )

    sections = slots_post.slots_sections(
        today_slots,
        tomorrow_slots=tomorrow_slots,
        today=TODAY,
        close_minutes=CLOSE_MINUTES,
    )

    today_starts = _clocks(sections[0].starts)
    morning_starts = _clocks(sections[1].starts)
    assert "12:00" not in today_starts and "12:30" not in today_starts
    assert today_starts == ["13:00", "14:00"]
    assert "10:00" in morning_starts, "на завтра отступ сегодняшнего дня не действует"
    assert morning_starts == ["10:00", "11:00", "12:00"]


# --- «завтра утром»: начало ≤ 12:00 ------------------------------------------


def test_tomorrow_morning_takes_1130_and_1200_not_1230(monkeypatch):
    """«Завтра до 12:00» — начало ≤ 12:00: 11:30 и 12:00 есть, 12:30 нет."""
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", POSITION, True))],
            "/book_times": [
                times_payload("10:00", "11:00"),
                times_payload("10:00", "11:00", "11:30", "12:00", "12:30"),
            ],
            "/schedule": [shift_payload("22:00"), shift_payload("22:00")],
        }
    )
    client = make_client(transport)
    today_slots = yclients_slots.to_schedule_slots(
        yclients_slots.collect_yclients_day(
            LOCATION_TK_BB, TODAY, now=NOW, client=client
        )
    )
    tomorrow_slots = yclients_slots.to_schedule_slots(
        yclients_slots.collect_yclients_day(
            LOCATION_TK_BB, TOMORROW, now=NOW, client=client
        )
    )

    sections = slots_post.slots_sections(
        today_slots,
        tomorrow_slots=tomorrow_slots,
        today=TODAY,
        close_minutes=CLOSE_MINUTES,
    )

    morning_starts = _clocks(sections[1].starts)
    assert "11:30" in morning_starts
    assert "12:00" in morning_starts
    assert "12:30" not in morning_starts
    assert morning_starts == ["10:00", "11:00", "11:30", "12:00"]


def test_tomorrow_1200_hidden_when_less_than_thirty_minutes_left(monkeypatch):
    """12:00 не показывается, если после него меньше 30 минут до записи/смены."""
    # (а) до следующего времени сетки 10 минут: 12:00 -> 12:10.
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", POSITION, True))],
            "/book_times": [
                times_payload("10:00", "11:00"),
                times_payload("10:00", "11:00", "12:00", "12:10"),
            ],
            "/schedule": [shift_payload("22:00"), shift_payload("22:00")],
        }
    )
    client = make_client(transport)
    today_slots = yclients_slots.to_schedule_slots(
        yclients_slots.collect_yclients_day(
            LOCATION_TK_BB, TODAY, now=NOW, client=client
        )
    )
    tomorrow_slots = yclients_slots.to_schedule_slots(
        yclients_slots.collect_yclients_day(
            LOCATION_TK_BB, TOMORROW, now=NOW, client=client
        )
    )
    sections = slots_post.slots_sections(
        today_slots,
        tomorrow_slots=tomorrow_slots,
        today=TODAY,
        close_minutes=CLOSE_MINUTES,
    )
    morning = _clocks(sections[1].starts)
    assert "12:00" not in morning
    assert morning == ["10:00", "11:00"]

    # (б) до конца смены 15 минут: смена до 12:15.
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((12, "Людмила", POSITION, True))],
            "/book_times": [
                times_payload("10:00", "11:00"),
                times_payload("10:00", "11:00", "12:00"),
            ],
            "/schedule": [shift_payload("22:00"), shift_payload("12:15")],
        }
    )
    client = make_client(transport)
    today_slots = yclients_slots.to_schedule_slots(
        yclients_slots.collect_yclients_day(
            LOCATION_TK_BB, TODAY, now=NOW, client=client
        )
    )
    tomorrow_slots = yclients_slots.to_schedule_slots(
        yclients_slots.collect_yclients_day(
            LOCATION_TK_BB, TOMORROW, now=NOW, client=client
        )
    )
    sections = slots_post.slots_sections(
        today_slots,
        tomorrow_slots=tomorrow_slots,
        today=TODAY,
        close_minutes=CLOSE_MINUTES,
    )
    morning = _clocks(sections[1].starts)
    assert "12:00" not in morning
    assert morning == ["10:00", "11:00"]

# --- выбор времён и разведение мастеров ---------------------------------------


def test_pick_is_not_always_the_earliest_time():
    """Самое раннее время не сохраняется: утро — 11:00, день — 14:30, вечер — 18:30."""
    starts = tuple(range(10 * 60, 21 * 60 + 1, 30))

    section = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        _rows(("Карина", starts)),
        limit_windows=4,
        limit_total=100,
        exact_starts=True,
        close_minutes=CLOSE_MINUTES,
    )

    picked = _clocks(section.groups[0].masters[0].starts)
    assert picked == ["11:00", "14:30", "18:30", "21:00"]
    assert "10:00" not in picked


def test_masters_of_one_position_do_not_repeat_times():
    """Мастера одной должности не повторяют времена, пока есть альтернативы."""
    starts = tuple(range(10 * 60, 21 * 60 + 1, 30))

    section = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        _rows(("Карина", starts), ("Людмила", starts)),
        limit_windows=4,
        limit_total=100,
        exact_starts=True,
        close_minutes=CLOSE_MINUTES,
    )

    masters = section.groups[0].masters
    assert _clocks(masters[0].starts) == ["11:00", "14:30", "18:30", "21:00"]
    assert _clocks(masters[1].starts) == ["10:30", "14:00", "18:00", "20:30"]
    assert set(masters[0].starts).isdisjoint(set(masters[1].starts))



def test_closing_hour_and_day_parts_stay_green():
    """Правило закрытия (12Б-4) и выбор по частям дня (12Б-5) остаются в силе."""
    closed = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        [
            (
                POSITION,
                "Карина",
                [
                    (21 * 60, 21 * 60 + 30),
                    (21 * 60 + 30, 22 * 60),
                    (22 * 60, 22 * 60 + 30),
                ],
            )
        ],
        exact_starts=True,
        close_minutes=CLOSE_MINUTES,
    )
    assert _clocks(closed.groups[0].masters[0].starts) == ["21:00"]

    day_parts = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        _rows(("Карина", _times(*[f"{hour:02d}:00" for hour in range(10, 22)]))),
        limit_windows=4,
        limit_total=100,
        exact_starts=True,
        close_minutes=CLOSE_MINUTES,
    )
    picked = day_parts.groups[0].masters[0].starts
    assert any(value < 12 * 60 for value in picked), "утро"
    assert any(12 * 60 <= value < 17 * 60 for value in picked), "день"
    assert any(value >= 17 * 60 for value in picked), "вечер"


def test_card_is_subset_of_post_text_and_days_keep_labels():
    """Карточка показывает подмножество времён текста, метки дней не изменились."""
    eight = (
        "10:00",
        "11:00",
        "12:00",
        "13:00",
        "15:00",
        "17:00",
        "19:00",
        "21:00",
    )
    starts = _times(*eight)

    def slots(day: date):
        return slots_post.ScheduleSlots(
            day=day,
            masters=tuple(
                schedule_module.MasterWindows(
                    master=name,
                    position=POSITION,
                    windows=tuple(
                        schedule_module.FreeWindow(value, value + 30)
                        for value in starts
                    ),
                )
                for name in ("Карина", "Людмила", "Марина")
            ),
            fetched_at=NOW,
            source=slots_post.SOURCE_FILE,
        )

    days = [slots(TOMORROW), slots(DAY_AFTER)]
    text_sections = slots_post.date_sections(
        days,
        today=TODAY,
        limit_total=display.MAX_TEXT_WINDOWS_TOTAL,
        close_minutes=CLOSE_MINUTES,
    )
    card_sections = slots_post.date_sections(
        days, today=TODAY, close_minutes=CLOSE_MINUTES
    )

    for text_section, card_section in zip(text_sections, card_sections):
        text_by_master = {
            master.name: set(master.starts)
            for group in text_section.groups
            for master in group.masters
        }
        for group in card_section.groups:
            for master in group.masters:
                assert set(master.starts) <= text_by_master[master.name]

    assert [section.label for section in text_sections] == [
        "Завтра, 29 декабря",
        "Послезавтра, 30 декабря",
    ]
    card_lines = "\n".join(slots_card.card_lines(card_sections))
    assert "Завтра, 29 декабря" in card_lines
    assert "Послезавтра, 30 декабря" in card_lines


def test_env_example_documents_gap_and_lead():
    """Умолчания 12Б-6 описаны в .env.example: 30 минут и 60 минут отступа."""
    from pathlib import Path

    example = (Path(__file__).resolve().parents[1] / ".env.example").read_text(
        encoding="utf-8"
    )
    assert "SLOTS_MIN_GAP_MINUTES=30" in example
    assert "SLOTS_LEAD_MINUTES=60" in example


def _load_probe():
    """Модуль scripts/yclients_probe.py без запуска main."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "yclients_probe.py"
    spec = importlib.util.spec_from_file_location("yclients_probe_12b6", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_compare_services_prints_filtered_and_unfiltered(monkeypatch, capsys):
    """--compare-services: времена без фильтра услуг и с фильтром, конец смены."""
    probe = _load_probe()
    configure_yclients(monkeypatch)
    member = yclients_client.StaffMember(
        staff_id=11, name="Карина", position=POSITION, bookable=True
    )
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", POSITION, True))],
            "/book_times": [
                times_payload("10:00", "19:00", "19:30"),  # без фильтра услуг
                times_payload("10:00", "19:30"),  # с фильтром услуг
            ],
            "/schedule": [shift_payload("21:00")],
        }
    )
    client = make_client(transport)

    probe.compare_services(
        client=client,
        company_id=COMPANY,
        day=TOMORROW,
        service_ids=(123, 456),
        candidates=[member],
        staff_index=1,
    )
    output = capsys.readouterr().out

    assert "без фильтра услуг: 3" in output
    assert "с фильтром услуг (123, 456): 2" in output
    assert "исчезли с фильтром: 19:00" in output
    assert "конец смены: 21:00" in output
    assert "/schedule/183947/11/" in output
    assert "time_end" in output
    assert "Карина" not in output, "имя мастера маскируется"

    # Без фильтра услуг печатается подсказка, как подобрать service_id.
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", POSITION, True))],
            "/book_times": [times_payload("10:00", "19:00", "19:30")],
            "/schedule": [shift_payload("21:00")],
        }
    )
    probe.compare_services(
        client=make_client(transport),
        company_id=COMPANY,
        day=TOMORROW,
        service_ids=(),
        candidates=[member],
        staff_index=1,
    )
    no_filter = capsys.readouterr().out
    assert "без фильтра услуг: 3" in no_filter
    assert "YCLIENTS_SERVICE_IDS_<LOCATION_ID>" in no_filter
    assert "/services/{company_id}" in no_filter



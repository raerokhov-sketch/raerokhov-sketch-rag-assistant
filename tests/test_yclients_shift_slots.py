"""Расписание сотрудника YClients: коллекция ``slots`` и ``is_working`` (12Б-7).

Живой ответ ``GET /schedule/99817/6020673/2026-12-29/2026-12-29`` содержит
поля ``date``, ``is_working`` и коллекцию ``slots``; часы смены лежат в
``slots``. Проверяется:

* элементы ``slots`` — словари с ``from``/``to`` (и другими именами полей) или
  строки времени («10:00», «2026-12-29 10:00»);
* конец смены = самый поздний найденный конец среди ``slots`` на дату;
* ``is_working = false`` (или ``0``) — мастер в этот день не работает: окон нет
  и предупреждение «конец смены не определён» не показывается;
* пустой ``slots`` при ``is_working = true`` — конец смены неизвестен: работает
  запасной вариант (последнее время сетки скрыто) и предупреждение админу;
* Айя: смена до 21:00 и времена до 21:00 — последнее показываемое 20:30;
* зонд ``--compare-services`` печатает поля элементов ``slots``, а если конец
  смены не найден — структуру ответа (типы и ключи без значений).

HTTP и время подменены: реальных запросов нет.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content import yclients_client, yclients_export, yclients_slots
from rag_assistant.knowledge.locations import LOCATION_TK_BB

PARTNER_TOKEN = "partner-token-12b7"
USER_TOKEN = "user-token-12b7"
COMPANY = "183947"
API_BASE = "https://api.yclients.com/api/v1"
TODAY = date(2026, 12, 28)
TOMORROW = date(2026, 12, 29)
NOW = datetime(2026, 12, 28, 9, 0, tzinfo=timezone(timedelta(hours=3)))
CLOSE_MINUTES = 22 * 60
POSITION = "Мастер парикмахер"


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


def schedule_payload(
    *,
    day: date = TOMORROW,
    working: object = True,
    slots: object = None,
) -> FakeResponse:
    """Ответ расписания сотрудника: ``date``, ``is_working`` и ``slots``."""
    payload = {"date": day.isoformat(), "is_working": working, "slots": slots or []}
    return FakeResponse(200, {"success": True, "data": [payload]})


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
def shift_slots_env(monkeypatch):
    """Изоляция от окружения: настройки задаются только тестами."""
    for name in (
        "SLOTS_SOURCE",
        "YCLIENTS_SERVICE_IDS_TK_BB",
        "YCLIENTS_EXPORT_DIR",
        "SLOTS_YCLIENTS_CACHE_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    from rag_assistant.content import free_slots_display as display

    monkeypatch.setattr(display, "MAX_WINDOWS", 4)
    monkeypatch.setattr(display, "MAX_WINDOWS_TOTAL", 8)
    monkeypatch.setattr(display, "MIN_SERVICE_MINUTES", 60)
    monkeypatch.setattr(display, "MIN_GAP_MINUTES", 30)
    monkeypatch.setattr(display, "LEAD_MINUTES", 60)
    monkeypatch.setattr(yclients_slots, "MIN_GAP_MINUTES", 30)
    monkeypatch.setattr(slots_post, "SLOTS_POST_SHOW_MASTERS", True)
    yclients_export.clear_export_cache()
    yield
    yclients_export.clear_export_cache()


def _clocks(values) -> list[str]:
    from rag_assistant.content import free_slots_display as display

    return [display.clock_text(value) for value in values]


def _shift(monkeypatch, schedule: FakeResponse, *, day: date = TOMORROW):
    """Расписание сотрудника через клиент: ``StaffShift`` по фиктивному ответу."""
    configure_yclients(monkeypatch)
    transport = FakeTransport({"/schedule": [schedule]})
    client = make_client(transport, now=NOW)
    shift = client.staff_shift(COMPANY, 6020673, day)
    assert shift is not None
    return shift


def _collect(monkeypatch, *, times: tuple[str, ...], schedule: FakeResponse):
    """Сбор окон одного мастера: ``YClientsDaySlots`` + предупреждения."""
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((6020673, "Айя", POSITION, True))],
            "/book_times": [times_payload(*times)],
            "/schedule": [schedule],
        }
    )
    client = make_client(transport, now=NOW)
    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TOMORROW, now=NOW, client=client
    )
    resolution = yclients_slots.resolve_slots(
        LOCATION_TK_BB,
        TOMORROW,
        file_loader=lambda location_id, day: None,
        now=NOW,
        client=client,
    )
    return day_slots, resolution


# --- slots: словари, несколько элементов, строки времени ----------------------


def test_shift_slots_dict_from_to_gives_2100(monkeypatch):
    """slots со словарями ``from``/``to`` → конец смены 21:00."""
    shift = _shift(
        monkeypatch,
        schedule_payload(working=True, slots=[{"from": "10:00", "to": "21:00"}]),
    )

    assert shift.end_minutes == 21 * 60
    assert shift.start_minutes == 10 * 60
    assert shift.working is True
    assert shift.slot_fields == ("from", "to")
    assert "is_working" in shift.fields and "slots" in shift.fields
    assert shift.structure == ()
    assert shift.path == f"/schedule/{COMPANY}/6020673/2026-12-29/2026-12-29"


def test_shift_slots_several_entries_keep_latest_end(monkeypatch):
    """Несколько элементов slots → берётся самый поздний конец смены."""
    shift = _shift(
        monkeypatch,
        schedule_payload(
            slots=[
                {"from": "10:00", "to": "14:00"},
                {"time_start": "15:00", "time_end": "21:00"},
                {"from": "16:00", "to": "18:00"},
            ]
        ),
    )

    assert shift.end_minutes == 21 * 60
    assert shift.start_minutes == 10 * 60
    assert set(shift.slot_fields) == {"from", "to", "time_start", "time_end"}


def test_shift_slots_string_times_are_supported(monkeypatch):
    """Строки времени в slots: «10:00» и «2026-12-29 10:00»."""
    short = _shift(monkeypatch, schedule_payload(slots=["10:00", "21:00"]))
    assert short.end_minutes == 21 * 60
    assert short.start_minutes == 10 * 60
    assert yclients_client.SHIFT_SLOT_TEXT_MARK in short.slot_fields

    full = _shift(
        monkeypatch,
        schedule_payload(slots=["2026-12-29 10:00", "2026-12-29 21:00"]),
    )
    assert full.end_minutes == 21 * 60
    assert full.start_minutes == 10 * 60


# --- is_working = false --------------------------------------------------------


def test_is_working_false_means_no_windows_and_no_warning(monkeypatch):
    """is_working = false: мастер не работает — окон нет, предупреждения нет."""
    day_slots, resolution = _collect(
        monkeypatch,
        times=("10:00", "12:00", "21:00"),
        schedule=schedule_payload(working=False, slots=[]),
    )

    assert day_slots.masters == ()
    assert day_slots.shift_unknown == ()
    assert day_slots.staff_with_times == 0
    assert yclients_slots.SHIFT_UNKNOWN_WARNING not in resolution.admin_warnings


def test_is_working_zero_also_means_no_windows(monkeypatch):
    """is_working = 0 (число) трактуется так же, как false."""
    day_slots, resolution = _collect(
        monkeypatch,
        times=("10:00", "12:00", "21:00"),
        schedule=schedule_payload(working=0, slots=[]),
    )

    assert day_slots.masters == ()
    assert day_slots.shift_unknown == ()
    assert yclients_slots.SHIFT_UNKNOWN_WARNING not in resolution.admin_warnings


# --- пустой slots при is_working = true ---------------------------------------


def test_empty_slots_when_working_gives_fallback_and_warning(monkeypatch):
    """is_working = true и пустой slots: конец неизвестен — запасной вариант."""
    day_slots, resolution = _collect(
        monkeypatch,
        times=("10:00", "12:00", "21:00"),
        schedule=schedule_payload(working=True, slots=[]),
    )

    starts = _clocks(window.start_minute for window in day_slots.masters[0].windows)
    assert "21:00" not in starts
    assert starts == ["10:00", "12:00"]
    assert day_slots.shift_unknown == ("Айя",)
    assert yclients_slots.SHIFT_UNKNOWN_WARNING in resolution.admin_warnings


# --- пример Айи ----------------------------------------------------------------


def test_aya_shift_until_2100_hides_2100_and_keeps_2030(monkeypatch):
    """Айя: смена до 21:00 и времена до 21:00 → последнее показываемое 20:30."""
    day_slots, resolution = _collect(
        monkeypatch,
        times=("18:00", "20:00", "20:30", "21:00"),
        schedule=schedule_payload(
            working=True, slots=[{"from": "10:00", "to": "21:00"}]
        ),
    )

    slots = yclients_slots.to_schedule_slots(day_slots)
    sections = slots_post.slots_sections(
        slots, today=slots.day, close_minutes=CLOSE_MINUTES
    )
    starts = _clocks(sections[0].starts)

    assert "21:00" not in starts
    assert "20:30" in starts
    assert starts == ["18:00", "20:00", "20:30"]
    assert day_slots.shift_unknown == ()
    assert yclients_slots.SHIFT_UNKNOWN_WARNING not in resolution.admin_warnings


# --- зонд --compare-services ---------------------------------------------------


def _load_probe():
    """Модуль scripts/yclients_probe.py без запуска main."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "yclients_probe.py"
    spec = importlib.util.spec_from_file_location("yclients_probe_12b7", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_compare_services_prints_slot_fields_and_shift_end(monkeypatch, capsys):
    """Зонд печатает поля элементов slots и найденный конец смены."""
    probe = _load_probe()
    member = yclients_client.StaffMember(
        staff_id=6020673, name="Айя", position=POSITION, bookable=True
    )

    def run(schedule: FakeResponse) -> str:
        configure_yclients(monkeypatch)
        transport = FakeTransport(
            {
                "/book_staff": [staff_payload((6020673, "Айя", POSITION, True))],
                "/book_times": [times_payload("10:00", "19:00")],
                "/schedule": [schedule],
            }
        )
        client = make_client(transport, now=NOW)
        probe.compare_services(
            client=client,
            company_id=COMPANY,
            day=TOMORROW,
            service_ids=(123,),
            candidates=[member],
            staff_index=1,
        )
        return capsys.readouterr().out

    found = run(
        schedule_payload(working=True, slots=[{"from": "10:00", "to": "21:00"}])
    )
    assert "поля элементов slots: from, to" in found
    assert "конец смены: 21:00" in found
    assert "is_working=false" not in found

    # Пустой slots при is_working = true: печатается структура ответа (только
    # типы и ключи, без значений).
    empty = run(schedule_payload(working=True, slots=[]))
    assert "конец смены: в ответе не найдено поле времени окончания." in empty
    assert "структура ответа (типы и ключи, без значений):" in empty
    assert "data[0]: dict, поля: date, is_working, slots" in empty
    assert "data[0].slots: list, элементов: 0" in empty
    assert "10:00" not in empty.split("структура ответа")[1]

    # is_working = false: окна не показываются, конец смены не ищется.
    off = run(schedule_payload(working=False, slots=[]))
    assert "мастер в этот день не работает (is_working=false): окон нет" in off
    assert "конец смены:" not in off




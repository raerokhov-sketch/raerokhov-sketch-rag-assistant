"""Устойчивость получения слотов YClients (запуск 12Б-2).

HTTP подменён фиктивным транспортом: реальных сетевых запросов нет. Токены в
тестах только фиктивные, настройки задаются через ``monkeypatch``.
"""

from __future__ import annotations

import importlib.util
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from openpyxl import Workbook

from rag_assistant import config, schedule as schedule_module
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content import yclients_client, yclients_export, yclients_slots
from rag_assistant.knowledge.locations import LOCATION_TK_BB

PARTNER_TOKEN = "partner-secret-robust-123"
USER_TOKEN = "user-secret-robust-456"
COMPANY_BB = "183947"
TODAY = date(2026, 12, 24)
NOW = datetime(2026, 12, 24, 8, 0, tzinfo=timezone(timedelta(hours=3)))
API_BASE = "https://api.yclients.com/api/v1"
PROBE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "yclients_probe.py"


class FakeResponse:
    """Ответ HTTP для подмены сетевого слоя."""

    def __init__(self, status_code: int = 200, payload=None, headers=None):
        self.status_code = int(status_code)
        self._payload = {} if payload is None else payload
        self.headers = dict(headers or {})

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeTimeout(Exception):
    """Исключение с именем «timeout» (как requests.Timeout)."""


class FakeTransport:
    """Фиктивный HTTP-транспорт: очереди ответов по префиксу пути."""

    def __init__(self, routes=None, default=None, on_call=None):
        self.calls: list[dict] = []
        self.routes = {key: list(value) for key, value in (routes or {}).items()}
        self.default = default
        self.on_call = on_call

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "params": dict(params or {}),
                "headers": dict(headers or {}),
            }
        )
        if self.on_call is not None:
            self.on_call(url)
        path = url.split("/api/v1", 1)[-1]
        queue = None
        for key in sorted(self.routes, key=len, reverse=True):
            if path.startswith(key):
                queue = self.routes[key]
                break
        item = None
        if queue:
            item = queue[0] if len(queue) == 1 else queue.pop(0)
        elif self.default is not None:
            item = self.default
        elif path.startswith("/schedule"):
            # Запуск 12Б-6: расписание сотрудника (конец смены мастера).
            # По умолчанию смена до 22:00 — как часы работы салона.
            return FakeResponse(
                200,
                {
                    "success": True,
                    "data": [{"time_start": "10:00", "time_end": "22:00"}],
                },
            )
        if item is None:
            raise AssertionError(f"нет заготовленного ответа для {path}")
        if isinstance(item, Exception):
            raise item
        return item

    @property
    def paths(self) -> list[str]:
        return [call["url"].split("/api/v1", 1)[-1] for call in self.calls]

    def times_paths(self) -> list[str]:
        """Пути запросов ``book_times`` (по ним видно, кого опрашивали)."""
        return [path for path in self.paths if path.startswith("/book_times")]



def staff_response(*items) -> FakeResponse:
    """Ответ ``book_staff`` из готовых словарей сотрудников."""
    return FakeResponse(200, {"success": True, "data": list(items)})


def staff_item(
    staff_id: int,
    name: str,
    *,
    position: str = "Мастер",
    bookable: bool = True,
    is_online: bool = True,
    fired: bool = False,
    hidden: bool = False,
    working_today: bool | None = None,
) -> dict:
    """Словарь сотрудника в формате ответа ``book_staff``."""
    item = {
        "id": staff_id,
        "name": name,
        "position": {"title": position},
        "bookable": bookable,
        "is_online": is_online,
        "fired": fired,
        "hidden": hidden,
    }
    if working_today is not None:
        item["working_today"] = working_today
    return item


def times_payload(*times: str) -> FakeResponse:
    """Ответ ``book_times``: времена начала записи."""
    return FakeResponse(
        200, {"success": True, "data": [{"time": value} for value in times]}
    )


def make_client(
    transport: FakeTransport,
    *,
    cache_ttl: float = 0,
    now=NOW,
    sleep=None,
    clock=None,
) -> yclients_client.YClientsClient:
    """Клиент с фиктивным транспортом: без паузы, без сети, без реального сна."""
    return yclients_client.YClientsClient(
        partner_token=PARTNER_TOKEN,
        user_token=USER_TOKEN,
        base_url=API_BASE,
        transport=transport,
        min_interval=0,
        retry_pause=0,
        cache_ttl=cache_ttl,
        now=lambda: now,
        sleep=sleep or (lambda _seconds: None),
        clock=clock or (lambda: 0.0),
    )


def configure_yclients(monkeypatch, *, bb: str = COMPANY_BB) -> None:
    """Токены и company_id в окружении (значения фиктивные)."""
    monkeypatch.setenv("YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    monkeypatch.setenv("YCLIENTS_USER_TOKEN", USER_TOKEN)
    if bb:
        monkeypatch.setenv("YCLIENTS_COMPANY_ID_TK_BB", bb)


class FileLoader:
    """Файл расписания-заглушка: считает чтения и отдаёт заданные окна."""

    def __init__(self, slots=None):
        self.calls: list[tuple[str, date]] = []
        self.slots = slots

    def __call__(self, location_id: str, day: date):
        self.calls.append((location_id, day))
        return self.slots

    @property
    def count(self) -> int:
        return len(self.calls)


def file_slots():
    """Окна файла расписания в той же структуре, что возвращает файл."""
    return slots_post.ScheduleSlots(
        day=TODAY,
        masters=(
            schedule_module.MasterWindows(
                master="Из файла",
                position="Мастер",
                windows=(schedule_module.FreeWindow(600, 660),),
            ),
        ),
        fetched_at=NOW,
        from_cache=False,
        source=slots_post.SOURCE_FILE,
    )


def resolve(monkeypatch, loader: FileLoader, *, client=None):
    """Цепочка источников (YClients → файл) с явным «сейчас»."""
    return yclients_slots.resolve_slots(
        LOCATION_TK_BB,
        TODAY,
        file_loader=loader,
        now=NOW,
        client=client,
    )


@pytest.fixture(autouse=True)
def _isolated_robust_env(monkeypatch):
    """Изоляция от .env: настройки YClients задаются только в тестах."""
    for name in (
        "SLOTS_SOURCE",
        "YCLIENTS_PARTNER_TOKEN",
        "YCLIENTS_USER_TOKEN",
        "YCLIENTS_API_BASE",
        "YCLIENTS_COMPANY_ID_TK_BB",
        "YCLIENTS_COMPANY_ID_TK_BL",
        "YCLIENTS_COMPANY_ID_TK",
        "YCLIENTS_SERVICE_IDS_TK_BB",
        "YCLIENTS_SERVICE_IDS_TK_BL",
        "YCLIENTS_EXPORT_DIR",
        "YCLIENTS_ONLY_BOOKABLE",
        "YCLIENTS_MAX_STAFF_REQUESTS",
        "YCLIENTS_TOTAL_TIMEOUT_SECONDS",
        "YCLIENTS_REQUEST_PAUSE_SECONDS",
        "SLOTS_YCLIENTS_CACHE_SECONDS",
        "SCHEDULE_MAX_AGE_HOURS",
    ):
        monkeypatch.delenv(name, raising=False)
    yclients_export.clear_export_cache()
    yclients_client.clear_client_cache()
    yield
    yclients_export.clear_export_cache()


def test_filter_queries_only_active_and_bookable_staff(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    staff_item(11, "Карина"),
                    staff_item(12, "Закрытая", bookable=False),
                    staff_item(13, "Без онлайна", is_online=False),
                    staff_item(14, "Уволенная", fired=True),
                    staff_item(15, "Скрытая", hidden=True),
                )
            ],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)

    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    assert day_slots.staff_total == 5
    assert day_slots.staff_candidates == 1
    assert day_slots.staff_queried == 1
    assert day_slots.incomplete is False
    assert transport.times_paths() == [
        f"/book_times/{COMPANY_BB}/11/{TODAY.isoformat()}"
    ]
    assert [master.master for master in day_slots.masters] == ["Карина"]


def test_only_bookable_false_queries_all_active_but_not_fired_or_hidden(monkeypatch):
    configure_yclients(monkeypatch)
    monkeypatch.setenv("YCLIENTS_ONLY_BOOKABLE", "false")
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    staff_item(11, "Карина"),
                    staff_item(12, "Закрытая", bookable=False),
                    staff_item(13, "Без онлайна", is_online=False),
                    staff_item(14, "Уволенная", fired=True),
                    staff_item(15, "Скрытая", hidden=True),
                )
            ],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)

    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    assert day_slots.staff_candidates == 3
    assert day_slots.staff_queried == 3
    assert [path.split("/")[3] for path in transport.times_paths()] == [
        "11",
        "12",
        "13",
    ]


def test_staff_limit_marks_result_incomplete(monkeypatch):
    configure_yclients(monkeypatch)
    monkeypatch.setenv("YCLIENTS_MAX_STAFF_REQUESTS", "2")
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    *[staff_item(index, f"Мастер {index}") for index in range(1, 6)]
                )
            ],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)

    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    assert day_slots.staff_candidates == 5
    assert day_slots.staff_queried == 2
    assert day_slots.incomplete is True
    assert day_slots.incomplete_reason == "max_requests"
    assert len(transport.times_paths()) == 2



def test_incomplete_result_is_not_published_and_file_is_used(monkeypatch):
    configure_yclients(monkeypatch)
    monkeypatch.setenv("YCLIENTS_MAX_STAFF_REQUESTS", "2")
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    *[staff_item(index, f"Мастер {index}") for index in range(1, 6)]
                )
            ],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)
    loader = FileLoader(file_slots())

    resolution = resolve(monkeypatch, loader, client=client)

    assert resolution.source == slots_post.SOURCE_FILE
    assert loader.count == 1
    assert yclients_slots.YCLIENTS_FILE_FALLBACK_WARNING in resolution.admin_warnings
    assert yclients_slots.YCLIENTS_INCOMPLETE_WARNING in resolution.admin_warnings
    assert any(
        "YClients: данные неполные" in note for note in resolution.admin_warnings
    )
    reasons = [
        note
        for note in resolution.admin_warnings
        if "Причина перехода к файлу" in note
    ]
    assert reasons, resolution.admin_warnings
    assert "неполные данные" in reasons[0]
    assert "429" not in reasons[0] and "HTTP" not in reasons[0]
    assert resolution.slots.masters[0].master == "Из файла"


def test_total_time_budget_marks_result_incomplete(monkeypatch):
    configure_yclients(monkeypatch)
    # Запуск 12Б-6: на сотрудника приходится два запроса (book_times и
    # расписание /schedule), поэтому бюджет 8 секунд покрывает ровно двух
    # сотрудников из трёх (по 3 секунды на запрос) — третий не опрашивается.
    monkeypatch.setenv("YCLIENTS_TOTAL_TIMEOUT_SECONDS", "8")
    state = {"now": 0.0}

    def advance(_url: str) -> None:
        state["now"] += 3.0

    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    staff_item(11, "Карина"),
                    staff_item(12, "Людмила"),
                    staff_item(13, "Марина"),
                )
            ],
            "/book_times": [times_payload("10:00")],
        },
        on_call=advance,
    )
    client = make_client(transport, clock=lambda: state["now"])

    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    assert day_slots.staff_candidates == 3
    assert day_slots.staff_queried == 2
    assert day_slots.incomplete is True
    assert day_slots.incomplete_reason == "time_budget"


def test_working_today_staff_is_queried_first_when_limit_is_small(monkeypatch):
    configure_yclients(monkeypatch)
    monkeypatch.setenv("YCLIENTS_MAX_STAFF_REQUESTS", "1")
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    staff_item(11, "Карина", working_today=False),
                    staff_item(12, "Сегодня"),
                    staff_item(13, "Людмила", working_today=True),
                )
            ],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)

    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    assert day_slots.incomplete is True
    assert transport.times_paths() == [
        f"/book_times/{COMPANY_BB}/13/{TODAY.isoformat()}"
    ]
    assert [master.master for master in day_slots.masters] == ["Людмила"]


def test_rate_limit_during_staff_loop_makes_result_incomplete(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    staff_item(11, "Карина"),
                    staff_item(12, "Людмила"),
                    staff_item(13, "Марина"),
                )
            ],
            f"/book_times/{COMPANY_BB}/11/": [times_payload("10:00")],
            f"/book_times/{COMPANY_BB}/12/": [
                FakeResponse(
                    429,
                    {"success": False, "meta": {"message": "Слишком много запросов"}},
                    {"Retry-After": "1"},
                )
            ],
        }
    )
    client = make_client(transport, sleep=lambda _seconds: None)

    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    assert day_slots.incomplete is True
    assert day_slots.incomplete_reason == "rate_limit"
    assert day_slots.staff_queried == 1
    assert [master.master for master in day_slots.masters] == ["Карина"]



def test_429_is_retried_once_with_retry_after_and_then_succeeds(monkeypatch):
    configure_yclients(monkeypatch)
    sleeps: list[float] = []
    transport = FakeTransport(
        {
            "/book_staff": [
                FakeResponse(
                    429,
                    {"success": False, "meta": {"code": 429, "message": "Лимит"}},
                    {"Retry-After": "4"},
                ),
                staff_response(staff_item(11, "Карина")),
            ]
        }
    )
    client = make_client(transport, sleep=sleeps.append)

    staff = client.book_staff(COMPANY_BB, TODAY)

    assert [member.name for member in staff] == ["Карина"]
    assert sleeps == [4.0]
    assert len(transport.calls) == 2


def test_429_after_single_retry_reports_status_and_request_number(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        default=FakeResponse(
            429,
            {
                "success": False,
                "meta": {"code": 429, "message": "Лимит: 5 запросов в секунду"},
            },
            {"Retry-After": "7"},
        )
    )
    client = make_client(transport, sleep=lambda _seconds: None)

    with pytest.raises(yclients_client.YClientsError) as excinfo:
        client.book_staff(COMPANY_BB, TODAY)

    error = excinfo.value
    message = str(error)
    assert error.kind == "rate_limit"
    assert error.status == 429
    assert error.retry_after == 7.0
    # Одна повторная попытка: два запроса по счёту.
    assert len(transport.calls) == 2
    assert error.request_number == 2
    assert "HTTP 429" in message
    assert "Retry-After: 7" in message
    assert "запрос #2" in message
    assert "Лимит: 5 запросов в секунду" in message
    assert PARTNER_TOKEN not in message
    assert USER_TOKEN not in message


def test_404_error_message_is_cleaned_from_tokens_and_personal_data(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        default=FakeResponse(
            404,
            {
                "success": False,
                "meta": {
                    "code": 404,
                    "message": (
                        "Сотрудник не найден: тел. +79991234567, "
                        f"e-mail client@example.com, токен {PARTNER_TOKEN}"
                    ),
                },
            },
        )
    )
    client = make_client(transport)

    with pytest.raises(yclients_client.YClientsError) as excinfo:
        client.book_times(COMPANY_BB, 999, TODAY)

    error = excinfo.value
    message = str(error)
    assert error.kind == "not_found"
    assert error.status == 404
    assert "HTTP 404" in message
    assert "Сотрудник не найден" in message
    assert "company_id" in message and "staff_id" in message
    for secret in (PARTNER_TOKEN, USER_TOKEN, "+79991234567", "client@example.com"):
        assert secret not in message


@pytest.mark.parametrize(
    ("title", "response", "kind", "titles"),
    [
        ("timeout", FakeTimeout("read timed out"), "timeout", ("таймаут",)),
        ("network", OSError("сеть недоступна"), "network", ("сетевая ошибка",)),
        ("5xx", FakeResponse(503, {"message": "Сервис недоступен"}), "server", ("ошибка сервера", "HTTP 503")),
        (
            "403",
            FakeResponse(403, {"meta": {"message": "Доступ запрещён"}}),
            "auth",
            ("доступ запрещён", "HTTP 403"),
        ),
        (
            "400",
            FakeResponse(400, {"success": False, "message": "Некорректный запрос"}),
            "http",
            ("запрос отклонён", "HTTP 400", "Некорректный запрос"),
        ),
    ],
)
def test_error_kinds_are_distinguishable_and_never_generic_http(
    monkeypatch, title, response, kind, titles
):
    configure_yclients(monkeypatch)
    transport = FakeTransport(default=response)
    client = make_client(transport, sleep=lambda _seconds: None)

    with pytest.raises(yclients_client.YClientsError) as excinfo:
        client.book_staff(COMPANY_BB, TODAY)

    error = excinfo.value
    message = str(error)
    assert error.kind == kind, title
    assert "запрос #" in message
    for part in titles:
        assert part in message, (title, message)
    assert message.strip() != "YClients вернул HTTP 400."
    assert PARTNER_TOKEN not in message
    assert USER_TOKEN not in message



def test_day_cache_by_company_and_day_skips_api_within_ttl(monkeypatch):
    configure_yclients(monkeypatch)
    state = {"now": 0.0}
    transport = FakeTransport(
        {
            "/book_staff": [staff_response(staff_item(11, "Карина"))],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport, cache_ttl=300, clock=lambda: state["now"])

    first = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )
    calls_after_first = len(transport.calls)

    state["now"] = 120.0
    second = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    assert len(transport.calls) == calls_after_first, "в пределах TTL запросов нет"
    assert second == first
    assert second.fetched_at == first.fetched_at

    state["now"] = 301.0
    yclients_slots.collect_yclients_day(LOCATION_TK_BB, TODAY, now=NOW, client=client)
    assert len(transport.calls) > calls_after_first, "после TTL данные обновляются"


def _staff_xlsx_with_flags(path: Path, rows) -> None:
    """Файл экспорта сотрудников: ID, ФИО, должность, контакты и признаки."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Сотрудники"
    sheet.append(
        [
            "ID сотрудника",
            "ФИО",
            "Должность / специализация",
            "Телефон",
            "E-mail",
            "Активен",
            "Доступен для онлайн-записи",
        ]
    )
    for staff_id, name, position, phone, email, active, online in rows:
        sheet.append([staff_id, name, position, phone, email, active, online])
    workbook.save(path)



def test_export_flags_only_narrow_selection_and_keep_personal_data_out(
    tmp_path, monkeypatch, caplog
):
    folder = tmp_path / "Экспорт YCLIENTS 12Б-2"
    folder.mkdir()
    phones = ["+79990000011", "+79990000012", "+79990000013", "+79990000014"]
    emails = [
        "karina@example.com",
        "ludmila@example.com",
        "marina@example.com",
        "file-only@example.com",
    ]
    _staff_xlsx_with_flags(
        folder / "yclients_183947_staff_services_price.xlsx",
        [
            (11, "Карина", "Мастер маникюра", phones[0], emails[0], "нет", "да"),
            (12, "Людмила", "Мастер парикмахер", phones[1], emails[1], "да", "нет"),
            (13, "Марина", "Мастер", phones[2], emails[2], "да", "да"),
            (14, "Только в файле", "Мастер", phones[3], emails[3], "да", "да"),
        ],
    )
    monkeypatch.setenv("YCLIENTS_EXPORT_DIR", str(folder))
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    staff_item(11, "Карина"),
                    staff_item(12, "Людмила"),
                    staff_item(13, "Марина"),
                )
            ],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)

    with caplog.at_level(logging.WARNING):
        day_slots = yclients_slots.collect_yclients_day(
            LOCATION_TK_BB, TODAY, now=NOW, client=client
        )

    # Экспорт только сужает выбор: 11 отсеян как неактивный, 12 — как не
    # доступный онлайн-записи, 14 (нет в API) не добавляется.
    assert [path.split("/")[3] for path in transport.times_paths()] == ["13"]
    assert [master.master for master in day_slots.masters] == ["Марина"]
    assert day_slots.staff_total == 3
    assert day_slots.staff_candidates == 1

    reference = yclients_export.load_export_reference()
    assert reference.flags_for(COMPANY_BB, 11) == (False, True)
    assert reference.flags_for(COMPANY_BB, 14) == (True, True)
    dumped = repr(reference) + caplog.text
    for secret in (*phones, *emails):
        assert secret not in dumped

    yclients_client.clear_client_cache()



def _load_probe_module():
    """Модуль scripts/yclients_probe.py (скрипт, не пакет)."""
    spec = importlib.util.spec_from_file_location(
        "yclients_probe_under_test", PROBE_SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_probe_prints_staff_fields_and_respects_limit(monkeypatch, capsys):
    configure_yclients(monkeypatch)
    probe = _load_probe_module()
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    staff_item(11, "Карина"),
                    staff_item(12, "Людмила"),
                    staff_item(13, "Марина"),
                )
            ],
            "/book_times": [times_payload("10:00", "12:00")],
        }
    )
    client = make_client(transport)
    monkeypatch.setattr(yclients_client, "build_client", lambda **kwargs: client)

    code = probe.main(
        [
            "--location",
            "TK_BB",
            "--date",
            "2026-12-24",
            "--verbose",
            "--limit",
            "2",
        ]
    )
    output = capsys.readouterr().out

    assert code == 0
    assert "Поля сотрудника (book_staff):" in output
    assert "bookable" in output and "is_online" in output
    assert len(transport.times_paths()) == 2, "--limit ограничивает опрос"
    assert "Кар***" in output
    assert "Карина" not in output, "имена сотрудников маскируются"
    assert PARTNER_TOKEN not in output


def test_probe_prints_status_and_api_message_on_error(monkeypatch, capsys):
    configure_yclients(monkeypatch)
    probe = _load_probe_module()
    transport = FakeTransport(
        default=FakeResponse(
            429,
            {
                "success": False,
                "meta": {"code": 429, "message": "Слишком много запросов"},
            },
            {"Retry-After": "5"},
        )
    )
    client = make_client(transport, sleep=lambda _seconds: None)
    monkeypatch.setattr(yclients_client, "build_client", lambda **kwargs: client)

    code = probe.main(["--location", "TK_BB", "--date", "2026-12-24"])
    output = capsys.readouterr().out

    assert code == 1
    assert "HTTP 429" in output
    assert "Слишком много запросов" in output
    assert "Retry-After: 5" in output
    assert PARTNER_TOKEN not in output
    assert USER_TOKEN not in output


def test_bot_takes_file_and_warns_when_yclients_data_is_incomplete(monkeypatch):
    """Бот не публикует неполные данные: берёт файл и предупреждает админа."""
    from test_yclients_slots import (
        FileLoader as BotFileLoader,
        _bot,
        _enter,
        _file_slots,
        _master,
        _msg,
        _session,
        _texts,
    )

    configure_yclients(monkeypatch)
    monkeypatch.setenv("YCLIENTS_MAX_STAFF_REQUESTS", "2")
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    *[staff_item(index, f"Мастер {index}") for index in range(1, 6)]
                )
            ],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)
    loader = BotFileLoader(
        _file_slots(masters=(_master("Из файла", "Мастер", [(600, 660)]),))
    )
    bot = _bot(monkeypatch, loader, client=client)
    _enter(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на сегодня"))
    texts = _texts(messages)

    assert "YClients: данные неполные" in texts
    assert yclients_slots.YCLIENTS_INCOMPLETE_WARNING in texts
    assert loader.count >= 1, "файл расписания используется вместо неполных данных"
    draft = _session(bot).pending_post
    assert draft is not None
    assert "Из: 10:00" in draft.text


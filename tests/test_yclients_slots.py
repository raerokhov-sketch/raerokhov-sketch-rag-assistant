"""Свободные окна из YClients и цепочка «YClients → файл» (запуск 12Б).

Все настройки задаются через ``monkeypatch``, HTTP-клиент подменён фиктивным
транспортом: реальных сетевых запросов нет. Токены в тестах только фиктивные.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

from rag_assistant import config, schedule as schedule_module
from rag_assistant.bot import handlers as handlers_module
from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content import free_slots_display as display
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content import yclients_client, yclients_export, yclients_slots
from rag_assistant.content.facts import Facts
from rag_assistant.knowledge.locations import LOCATION_TK_BB, LOCATION_TK_BL

PARTNER_TOKEN = "partner-secret-123"
USER_TOKEN = "user-secret-456"
COMPANY_BB = "183947"
COMPANY_BL = "99817"
TODAY = date(2026, 12, 24)
TOMORROW = date(2026, 12, 25)
NOW = datetime(2026, 12, 24, 8, 0, tzinfo=timezone(timedelta(hours=3)))
CHAT_ID = 777
USER_ID = 42
API_BASE = "https://api.yclients.com/api/v1"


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


class FakeTransport:
    """Фиктивный HTTP-транспорт: очереди ответов по префиксу пути."""

    def __init__(self, routes=None, default=None):
        self.calls: list[dict] = []
        self.routes = {
            key: list(value) for key, value in (routes or {}).items()
        }
        self.default = default

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "params": dict(params or {}),
                "headers": dict(headers or {}),
            }
        )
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


def staff_payload(*items) -> FakeResponse:
    """Ответ ``book_staff``: пары (id, имя, должность, онлайн-запись)."""
    data = [
        {
            "id": staff_id,
            "name": name,
            "position": {"title": position},
            "bookable": True,
            "is_online": online,
        }
        for staff_id, name, position, online in items
    ]
    return FakeResponse(200, {"success": True, "data": data})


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
    """Клиент с фиктивным транспортом: без паузы и без сети."""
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


@pytest.fixture(autouse=True)
def _isolated_yclients_env(monkeypatch):
    """Изоляция от .env: настройки YClients задаются только в тестах."""
    for name in (
        "SLOTS_SOURCE",
        "YCLIENTS_PARTNER_TOKEN",
        "YCLIENTS_USER_TOKEN",
        "YCLIENTS_COMPANY_ID_TK_BB",
        "YCLIENTS_COMPANY_ID_TK_BL",
        "YCLIENTS_COMPANY_ID_TK",
        "YCLIENTS_SERVICE_IDS_TK_BB",
        "YCLIENTS_SERVICE_IDS_TK_BL",
        "YCLIENTS_EXPORT_DIR",
        "SLOTS_YCLIENTS_CACHE_SECONDS",
        "SCHEDULE_MAX_AGE_HOURS",
    ):
        monkeypatch.delenv(name, raising=False)
    yclients_export.clear_export_cache()
    yield
    yclients_export.clear_export_cache()


def _facts() -> Facts:
    return Facts(
        location_id=LOCATION_TK_BB,
        profile={
            "address": "Москва, ул. Менжинского, 27",
            "hours": "10:00–22:00",
            "phone": 9853330869.0,
            "telegram": "@tochkamenzhinskogo",
            "booking_url": "https://n1411846.yclients.ru",
        },
        cta=("Запишитесь в Telegram",),
        hashtags=(("#Москва", "TK_SHARED"),),
        season_note="Дата: 24.12.2026, сезон: зима.",
    )


def _master(name: str, position: str, windows):
    """Строка мастера в формате расписания: окна ``(начало, конец)``."""
    return schedule_module.MasterWindows(
        master=name,
        position=position,
        windows=tuple(
            schedule_module.FreeWindow(start, end) for start, end in windows
        ),
    )


def _file_slots(
    day: date = TODAY,
    masters=(),
    *,
    fetched_at: datetime = NOW,
    from_cache: bool = False,
) -> slots_post.ScheduleSlots:
    """Окна файла расписания в той же структуре, что возвращает файл."""
    return slots_post.ScheduleSlots(
        day=day,
        masters=tuple(masters),
        fetched_at=fetched_at,
        from_cache=from_cache,
        source=slots_post.SOURCE_FILE,
    )


class FileLoader:
    """Счётчик чтений файла расписания (сколько раз и по каким датам)."""

    def __init__(self, slots=None, *, slots_by_day=None):
        self.calls: list[tuple[str, date]] = []
        self.slots = slots
        self.slots_by_day = dict(slots_by_day or {})

    def __call__(self, location_id: str, day: date):
        self.calls.append((location_id, day))
        if self.slots_by_day:
            return self.slots_by_day.get(day)
        return self.slots

    @property
    def count(self) -> int:
        return len(self.calls)


def resolve(
    monkeypatch,
    loader: FileLoader,
    *,
    client=None,
    source: str | None = None,
    location_id: str = LOCATION_TK_BB,
    day: date = TODAY,
    now: datetime = NOW,
    use_morning: bool = False,
    allow_stale: bool = False,
):
    """Цепочка источников с явным «сейчас» и без реальной сети."""
    if source is not None:
        monkeypatch.setenv("SLOTS_SOURCE", source)
    return yclients_slots.resolve_slots(
        location_id,
        day,
        file_loader=loader,
        use_morning=use_morning,
        now=now,
        client=client,
        allow_stale=allow_stale,
    )


def configure_yclients(monkeypatch, *, bb: str = COMPANY_BB, bl: str = COMPANY_BL):
    """Токены и company_id в окружении (значения фиктивные)."""
    monkeypatch.setenv("YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    monkeypatch.setenv("YCLIENTS_USER_TOKEN", USER_TOKEN)
    if bb:
        monkeypatch.setenv("YCLIENTS_COMPANY_ID_TK_BB", bb)
    if bl:
        monkeypatch.setenv("YCLIENTS_COMPANY_ID_TK_BL", bl)


def test_yclients_success_does_not_read_file(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_payload(
                    (11, "Карина", "Мастер маникюра и педикюра", True),
                    (12, "Людмила", "Мастер парикмахер", True),
                )
            ],
            "/book_times": [times_payload("10:00", "13:00")],
        }
    )
    client = make_client(transport)
    monkeypatch.setattr(yclients_client, "build_client", lambda **kwargs: client)
    loader = FileLoader()

    resolution = resolve(monkeypatch, loader)

    assert loader.count == 0, "при успешном ответе API файл читаться не должен"
    assert resolution.source == yclients_slots.SOURCE_YCLIENTS
    assert resolution.admin_warnings == ()
    masters = {item.master: item for item in resolution.slots.masters}
    assert set(masters) == {"Карина", "Людмила"}
    assert masters["Карина"].position == "Мастер маникюра и педикюра"
    starts = [window.start_minute for window in masters["Карина"].windows]
    assert starts == [10 * 60, 13 * 60]


def test_yclients_no_times_means_no_places_and_no_file(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер", True))],
            "/book_times": [times_payload()],
        }
    )
    client = make_client(transport)
    loader = FileLoader(
        _file_slots(masters=(_master("Из файла", "Мастер", [(600, 660)]),))
    )

    resolution = resolve(monkeypatch, loader, client=client)

    # Данные получены: сотрудники есть, времён нет — мест действительно нет.
    assert loader.count == 0
    assert resolution.source == yclients_slots.SOURCE_YCLIENTS
    assert resolution.slots.visible == ()
    assert resolution.message == schedule_module.SCHEDULE_NO_WINDOWS_TEXT
    assert slots_post.windows_block(resolution.slots) == ""


@pytest.mark.parametrize(
    ("title", "transport"),
    [
        ("network", FakeTransport(default=OSError("сеть недоступна"))),
        ("5xx", FakeTransport(default=FakeResponse(503))),
        ("401", FakeTransport(default=FakeResponse(401))),
        ("403", FakeTransport(default=FakeResponse(403))),
        (
            "429",
            FakeTransport(
                default=FakeResponse(429, {"success": False}, {"Retry-After": "1"})
            ),
        ),
        (
            "empty_staff",
            FakeTransport(default=FakeResponse(200, {"success": True, "data": []})),
        ),
    ],
)
def test_api_failures_fall_back_to_file_with_admin_warning(
    monkeypatch, title, transport
):
    configure_yclients(monkeypatch)
    client = make_client(transport)
    loader = FileLoader(
        _file_slots(masters=(_master("Карина", "Мастер", [(600, 660)]),))
    )

    resolution = resolve(monkeypatch, loader, client=client)

    assert resolution.source == yclients_slots.SOURCE_FILE
    assert loader.count == 1
    assert yclients_slots.YCLIENTS_FILE_FALLBACK_WARNING in resolution.admin_warnings
    assert resolution.yclients_error
    assert resolution.slots.masters[0].master == "Карина"


def test_no_settings_falls_back_to_file(monkeypatch):
    loader = FileLoader(
        _file_slots(masters=(_master("Карина", "Мастер", [(600, 660)]),))
    )

    resolution = resolve(monkeypatch, loader)

    assert resolution.source == yclients_slots.SOURCE_FILE
    assert loader.count == 1
    assert yclients_slots.YCLIENTS_FILE_FALLBACK_WARNING in resolution.admin_warnings
    assert resolution.slots.masters[0].master == "Карина"


def test_file_unavailable_gives_clear_message_and_warning(monkeypatch):
    resolution = resolve(monkeypatch, FileLoader(None))

    assert resolution.slots is None
    assert resolution.message in {
        schedule_module.SCHEDULE_NO_BRANCH_TEXT,
        schedule_module.SCHEDULE_NOT_CONNECTED_TEXT,
    }
    assert yclients_slots.ADMIN_NO_SLOTS_WARNING in resolution.admin_warnings


def test_stale_file_requires_owner_confirmation(monkeypatch):
    old = NOW.replace(hour=1)
    loader = FileLoader(
        _file_slots(
            masters=(_master("Карина", "Мастер", [(600, 660)]),),
            fetched_at=old,
            from_cache=True,
        )
    )

    resolution = resolve(monkeypatch, loader)

    assert resolution.stale is True
    assert resolution.message == yclients_slots.SLOTS_STALE_TEXT
    assert yclients_slots.ADMIN_FILE_STALE_WARNING in resolution.admin_warnings

    confirmed = resolve(monkeypatch, loader, allow_stale=True)

    assert confirmed.stale is False
    assert confirmed.slots is not None
    assert yclients_slots.ADMIN_STALE_CONFIRMED_WARNING in confirmed.admin_warnings


def test_yclients_only_without_settings_is_clear_error(monkeypatch):
    loader = FileLoader(
        _file_slots(masters=(_master("Карина", "Мастер", [(600, 660)]),))
    )

    resolution = resolve(monkeypatch, loader, source="yclients")

    assert resolution.slots is None
    assert resolution.failure_kind == "not_configured"
    assert resolution.message == yclients_slots.SLOTS_UNAVAILABLE_TEXT
    assert loader.count == 0, "режим yclients не читает файл"


def test_file_mode_makes_no_network_requests(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(default=FakeResponse(500))
    client = make_client(transport)
    monkeypatch.setattr(yclients_client, "build_client", lambda **kwargs: client)
    loader = FileLoader(
        _file_slots(masters=(_master("Карина", "Мастер", [(600, 660)]),))
    )

    resolution = resolve(monkeypatch, loader, source="file")

    assert resolution.source == yclients_slots.SOURCE_FILE
    assert transport.calls == []
    assert loader.count == 1


def test_cache_prevents_repeat_requests_within_ttl(monkeypatch):
    configure_yclients(monkeypatch)
    state = {"now": 0.0}
    transport = FakeTransport(
        {"/book_staff": [staff_payload((11, "Карина", "Мастер", True))]}
    )
    client = make_client(
        transport, cache_ttl=300, clock=lambda: state["now"]
    )

    client.book_staff(COMPANY_BB, TODAY)
    state["now"] = 120.0
    client.book_staff(COMPANY_BB, TODAY)
    assert len(transport.calls) == 1
    assert client.last_from_cache is True

    state["now"] = 301.0
    client.book_staff(COMPANY_BB, TODAY)
    assert len(transport.calls) == 2


def test_429_retry_after_and_network_error_are_retried(monkeypatch):
    configure_yclients(monkeypatch)
    sleeps: list[float] = []
    transport = FakeTransport(
        {
            "/book_staff": [
                FakeResponse(429, {"success": False}, {"Retry-After": "2"}),
                OSError("сеть недоступна"),
                staff_payload((11, "Карина", "Мастер", True)),
            ]
        }
    )
    client = make_client(transport, sleep=sleeps.append)

    staff = client.book_staff(COMPANY_BB, TODAY)

    assert [member.name for member in staff] == ["Карина"]
    assert sleeps == [2.0, 0.0]
    assert len(transport.calls) == 3


def test_failed_request_is_one_clear_error_without_tokens(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(default=FakeResponse(403))
    client = make_client(transport)

    with pytest.raises(yclients_client.YClientsError) as excinfo:
        client.book_staff(COMPANY_BB, TODAY)

    message = str(excinfo.value)
    assert excinfo.value.kind == "auth"
    assert PARTNER_TOKEN not in message
    assert USER_TOKEN not in message


def test_branches_use_their_own_company_id_and_do_not_mix(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            f"/book_staff/{COMPANY_BB}": [
                staff_payload((11, "Карина", "Мастер маникюра", True))
            ],
            f"/book_times/{COMPANY_BB}": [times_payload("10:00")],
            f"/book_staff/{COMPANY_BL}": [
                staff_payload((21, "Тина", "Мастер парикмахер", True))
            ],
            f"/book_times/{COMPANY_BL}": [times_payload("11:00")],
        }
    )
    client = make_client(transport)

    babushkinskaya = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )
    belyaevo = yclients_slots.collect_yclients_day(
        LOCATION_TK_BL, TODAY, now=NOW, client=client
    )

    assert babushkinskaya.company_id == COMPANY_BB
    assert belyaevo.company_id == COMPANY_BL
    assert [item.master for item in babushkinskaya.masters] == ["Карина"]
    assert [item.master for item in belyaevo.masters] == ["Тина"]
    assert f"/book_staff/{COMPANY_BB}" in transport.paths
    assert f"/book_staff/{COMPANY_BL}" in transport.paths


def test_staff_without_times_are_skipped(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_payload(
                    (11, "Карина", "Мастер маникюра", True),
                    (12, "Свободная", "Мастер маникюра", True),
                )
            ],
            f"/book_times/{COMPANY_BB}/11/": [times_payload("10:00")],
            f"/book_times/{COMPANY_BB}/12/": [times_payload()],
        }
    )
    client = make_client(transport)

    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    assert day_slots.staff_total == 2
    assert day_slots.staff_with_times == 1
    assert [item.master for item in day_slots.masters] == ["Карина"]


def test_times_and_positions_fit_existing_structures_with_limits(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_payload(
                    (11, "Карина", "Мастер маникюра и педикюра", True),
                    (12, "Людмила", "Мастер парикмахер", True),
                )
            ],
            "/book_times": [
                times_payload(
                    "10:00", "11:00", "12:00", "13:00", "14:00", "15:00", "16:00"
                )
            ],
        }
    )
    client = make_client(transport)
    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )
    slots = yclients_slots.to_schedule_slots(day_slots)

    section = slots_post.slots_sections(slots)[0]
    titles = [group.title for group in section.groups]
    assert titles == ["Мастер маникюра и педикюра", "Мастер парикмахер"]
    for group in section.groups:
        for master in group.masters:
            # YClients уже отдал допустимые начала: лимит на мастера, без шага.
            assert len(master.starts) <= display.MAX_WINDOWS
    block = slots_post.windows_block(slots)
    assert "10:00" in block
    assert "–" not in block, "интервалы в публикацию не попадают"


def test_past_times_today_are_dropped(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер", True))],
            "/book_times": [times_payload("10:00", "12:30", "13:00")],
        }
    )
    late_now = NOW.replace(hour=12, minute=10)
    client = make_client(transport, now=late_now)

    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=late_now, client=client
    )

    starts = [window.start_minute for window in day_slots.masters[0].windows]
    assert starts == [12 * 60 + 30, 13 * 60]


def test_tomorrow_morning_boundary_is_kept(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер", True))],
            "/book_times": [
                times_payload("10:00", "11:00", "11:30", "12:00", "12:30")
            ],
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

    text = slots_post.build_schedule_slots_text(
        today_slots, tomorrow_slots=tomorrow_slots, today=TODAY
    )

    assert "Завтра утром" in text
    morning = text.split("Завтра утром", 1)[1]
    # Запуск 12Б-6: «завтра до 12:00» — это «начало ≤ 12:00»: 11:30 и 12:00
    # допустимы (после каждого минимум 30 минут до следующего времени сетки и
    # конец смены 22:00), а 12:30 — уже позже границы утра.
    assert "11:00" in morning
    assert "11:30" in morning
    assert "12:00" in morning
    assert "12:30" not in morning


def test_tokens_and_personal_data_stay_out_of_logs_and_messages(
    monkeypatch, caplog
):
    configure_yclients(monkeypatch)
    transport = FakeTransport(default=FakeResponse(401))
    client = make_client(transport)
    loader = FileLoader(
        _file_slots(masters=(_master("Секретова Анна", "Мастер", [(600, 660)]),))
    )

    with caplog.at_level(logging.WARNING):
        resolution = resolve(monkeypatch, loader, client=client)

    assert resolution.source == yclients_slots.SOURCE_FILE
    log_text = caplog.text
    assert PARTNER_TOKEN not in log_text
    assert USER_TOKEN not in log_text
    assert "Секретова Анна" not in log_text
    for note in resolution.admin_warnings:
        assert PARTNER_TOKEN not in note
        assert USER_TOKEN not in note
    assert PARTNER_TOKEN not in str(resolution.yclients_error)


def _staff_xlsx(path: Path, rows) -> None:
    """Файл экспорта сотрудников: только ID, ФИО и должность."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Сотрудники"
    sheet.append(["ID сотрудника", "ФИО", "Должность / специализация", "Телефон"])
    for staff_id, name, position in rows:
        sheet.append([staff_id, name, position, ""])
    workbook.save(path)


def test_export_dir_with_cyrillic_and_spaces_is_read(tmp_path, monkeypatch):
    folder = tmp_path / "Экспорт YCLIENTS 12Б"
    (folder / "config" / "branches").mkdir(parents=True)
    (folder / "config" / "branches" / "183947.yaml").write_text(
        "address: 'Москва, ул. Менжинского, 27'\n", encoding="utf-8"
    )
    (folder / "config" / "locations.yaml").write_text(
        "TK_BB: '183947'\nTK_BL: '99817'\n", encoding="utf-8"
    )
    _staff_xlsx(
        folder / "yclients_183947_staff_services_price.xlsx",
        [(11, "Карина", "Мастер маникюра и педикюра")],
    )
    monkeypatch.setenv("YCLIENTS_EXPORT_DIR", str(folder))

    reference = yclients_export.load_export_reference()

    assert reference.loaded is True
    assert "183947" in reference.company_ids
    assert reference.staff_for("183947", 11) == (
        "Карина",
        "Мастер маникюра и педикюра",
    )
    assert reference.company_for_location(LOCATION_TK_BB) == "183947"
    # Файлы экспорта остаются на месте и в репозиторий не копируются.
    assert (folder / "yclients_183947_staff_services_price.xlsx").is_file()
    assert not (Path.cwd() / "yclients_183947_staff_services_price.xlsx").exists()


def test_export_env_file_is_reported_but_not_read(tmp_path, monkeypatch):
    folder = tmp_path / "Экспорт YCLIENTS"
    folder.mkdir()
    (folder / ".env").write_text(
        "YCLIENTS_PARTNER_TOKEN=fake-token-value\n", encoding="utf-8"
    )
    monkeypatch.setenv("YCLIENTS_EXPORT_DIR", str(folder))

    reference = yclients_export.load_export_reference()

    assert reference.loaded is True
    assert any(".env" in warning for warning in reference.warnings)
    assert not any(
        "fake-token-value" in warning for warning in reference.warnings
    )


def test_export_absent_or_unavailable_works_without_reference(tmp_path, monkeypatch):
    missing = yclients_export.load_export_reference(tmp_path / "нет папки")
    assert missing.loaded is False
    assert missing.warnings

    monkeypatch.delenv("YCLIENTS_EXPORT_DIR", raising=False)
    unset = yclients_export.load_export_reference()
    assert unset.loaded is False


def test_export_fills_missing_name_and_position(monkeypatch, tmp_path):
    folder = tmp_path / "Экспорт YCLIENTS"
    folder.mkdir()
    _staff_xlsx(
        folder / "yclients_183947_staff_services_price.xlsx",
        [(11, "Карина", "Мастер маникюра и педикюра")],
    )
    monkeypatch.setenv("YCLIENTS_EXPORT_DIR", str(folder))
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [
                FakeResponse(
                    200,
                    {
                        "success": True,
                        "data": [
                            {"id": 11, "name": "", "position": {}, "bookable": True}
                        ],
                    },
                )
            ],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)

    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    assert day_slots.masters[0].master == "Карина"
    assert day_slots.masters[0].position == "Мастер маникюра и педикюра"


def test_historical_tk_uses_tk_bb_company_id(monkeypatch):
    monkeypatch.setenv("YCLIENTS_COMPANY_ID_TK_BB", COMPANY_BB)
    monkeypatch.delenv("YCLIENTS_COMPANY_ID_TK", raising=False)

    assert config.yclients_company_id("TK_BB") == COMPANY_BB
    assert config.yclients_company_id("TK") == COMPANY_BB


def test_service_ids_filter_is_passed_to_api(monkeypatch):
    configure_yclients(monkeypatch)
    monkeypatch.setenv("YCLIENTS_SERVICE_IDS_TK_BB", "101, 202")
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер", True))],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)

    yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )

    times_call = next(
        call for call in transport.calls if "/book_times" in call["url"]
    )
    assert times_call["params"]["service_ids"] == "101,202"


def test_empty_times_suggest_service_filter_in_log(monkeypatch, caplog):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер", True))],
            "/book_times": [times_payload()],
        }
    )
    client = make_client(transport)

    with caplog.at_level(logging.WARNING):
        yclients_slots.collect_yclients_day(
            LOCATION_TK_BB, TODAY, now=NOW, client=client
        )

    assert "YCLIENTS_SERVICE_IDS" in caplog.text


def test_stale_yclients_data_is_not_shown(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер", True))],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)
    loader = FileLoader(
        _file_slots(masters=(_master("Из файла", "Мастер", [(600, 660)]),))
    )
    later = NOW + timedelta(minutes=10)

    resolution = resolve(monkeypatch, loader, client=client, now=later)

    # Ответ кеша старше SLOTS_YCLIENTS_CACHE_SECONDS + запас не показываем.
    assert resolution.source == yclients_slots.SOURCE_FILE
    assert "stale_data" in resolution.yclients_error
    assert yclients_slots.YCLIENTS_FILE_FALLBACK_WARNING in resolution.admin_warnings


def test_cqg_confirms_yclients_times_like_file_times(monkeypatch):
    from quality_fixtures import facts_tk

    from rag_assistant.content.quality_gate import validate_post_draft

    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер маникюра", True))],
            "/book_times": [times_payload("10:00", "13:00")],
        }
    )
    client = make_client(transport)
    day_slots = yclients_slots.collect_yclients_day(
        LOCATION_TK_BB, TODAY, now=NOW, client=client
    )
    slots = yclients_slots.to_schedule_slots(day_slots)
    draft = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BB, today=TODAY, slots=slots, facts=facts_tk()
    )
    plan_row = slots_post.build_schedule_slots_plan_row(
        LOCATION_TK_BB, today=TODAY, slots=slots
    )

    report = validate_post_draft(
        draft,
        plan_row=plan_row,
        facts=facts_tk(),
        today=TODAY,
        with_judge=False,
    )

    assert plan_row["slots_source"] == "yclients"
    assert report.decision == "approve", [
        f"{issue.code}: {issue.message}" for issue in report.issues
    ]


def test_cqg_free_slots_confirmation_records_yclients_source():
    from rag_assistant.content.post_source import build_free_slots_row
    from rag_assistant.content.quality_gate import confirm_free_slots_claims
    from rag_assistant.content.quality_models import ClaimCheck

    claim = ClaimCheck(
        claim_type="hours",
        value="10:00",
        source_text="Карина: 10:00",
        confirmed=False,
    )
    plan_row = build_free_slots_row(
        LOCATION_TK_BB,
        date_value=TODAY,
        free_slots_text="Карина: 10:00",
        source_label="YClients",
        source_key="yclients",
    )

    confirmed = confirm_free_slots_claims([claim], plan_row)

    assert confirmed[0].confirmed is True
    assert confirmed[0].evidence.startswith("free_slots:yclients:")
    assert "Источник слотов: YClients." in plan_row["idea"]


class _Writer:
    client = None

    def read_plans(self):
        return []

    def read_publications(self):
        return []

    def find_plan_row(self, *args, **kwargs):
        return None

    def update_plan_link(self, *args, **kwargs):
        return True


def _bot(monkeypatch, loader: FileLoader, *, client=None, source=None):
    """Бот с фиктивным расписанием, часами и CQG: без сети и записи."""
    monkeypatch.setattr(handlers_module, "project_today", lambda now=None: TODAY)
    monkeypatch.setattr(handlers_module.TelegramBot, "_slots_now", lambda self: NOW)
    monkeypatch.setattr(handlers_module, "collect_schedule_slots", loader)
    monkeypatch.setattr(
        handlers_module,
        "validate_post_draft",
        lambda *args, **kwargs: SimpleNamespace(
            decision="approve", score=95.0, issues=[]
        ),
    )
    monkeypatch.setattr(
        handlers_module, "save_validation_report", lambda *args, **kwargs: "report.json"
    )
    monkeypatch.setattr(
        handlers_module, "save_post_draft", lambda *args, **kwargs: None
    )
    if client is not None:
        monkeypatch.setattr(yclients_client, "build_client", lambda **kwargs: client)
    if source is not None:
        monkeypatch.setenv("SLOTS_SOURCE", source)
    return TelegramBot(
        writer_factory=lambda: _Writer(),
        facts_factory=lambda location_id, platform="Telegram": _facts(),
        visual_gate=False,
        allowed_user_ids=(USER_ID,),
    )


def _msg(text: str) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "text": text,
        }
    }


def _cb(data: str) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _enter(bot: TelegramBot, location_id: str = LOCATION_TK_BB) -> None:
    bot.handle(_cb("mode:post"))
    bot.handle(_cb(f"loc:{location_id}"))


def _texts(messages) -> str:
    return "\n".join(getattr(message, "text", "") or "" for message in messages)


def _session(bot: TelegramBot):
    return bot._sessions.get(CHAT_ID)


def test_bot_yclients_post_marks_source_and_fetch_time(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_payload((11, "Карина", "Мастер маникюра и педикюра", True))
            ],
            "/book_times": [times_payload("10:00", "13:00")],
        }
    )
    client = make_client(transport)
    loader = FileLoader(None)
    bot = _bot(monkeypatch, loader, client=client)
    _enter(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на сегодня"))
    texts = _texts(messages)

    assert loader.count == 0, "файл расписания читаться не должен"
    draft = _session(bot).pending_post
    assert draft is not None
    assert "Карина: 10:00, 13:00" in draft.text
    assert "По данным на 08:00" in draft.text
    assert "Источник слотов: YClients. Данные на 08:00 МСК." in texts
    plan_row = _session(bot).pending_post_plan
    assert plan_row["slots_source"] == "yclients"
    assert "Источник слотов: YClients." in plan_row["idea"]


def test_bot_yclients_card_freshness_line_uses_fetch_time(monkeypatch):
    from rag_assistant.content import slots_card

    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер", True))],
            "/book_times": [times_payload("10:00")],
        }
    )
    client = make_client(transport)
    bot = _bot(monkeypatch, FileLoader(None), client=client)
    _enter(bot)

    bot.handle(_msg("Сделай свободные окошки на сегодня"))

    slots, _tomorrow, _target = _session(bot).slots_context
    assert slots_post.moscow_clock(slots.fetched_at) == "08:00"
    notes = slots_card.freshness_note_lines(prepared_at=slots.fetched_at)
    assert notes[0] == "Свободные окна сформированы на 08:00 МСК"


def test_bot_yclients_without_times_reports_no_places(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер", True))],
            "/book_times": [times_payload()],
        }
    )
    client = make_client(transport)
    loader = FileLoader(
        _file_slots(masters=(_master("Из файла", "Мастер", [(600, 660)]),))
    )
    bot = _bot(monkeypatch, loader, client=client)
    _enter(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на сегодня"))

    assert messages[0].text == schedule_module.SCHEDULE_NO_WINDOWS_TEXT
    assert loader.count == 0
    assert _session(bot).pending_post is None


def test_bot_falls_back_to_file_with_admin_warning(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(default=FakeResponse(403))
    client = make_client(transport)
    loader = FileLoader(
        _file_slots(masters=(_master("Из файла", "Мастер", [(600, 660)]),))
    )
    bot = _bot(monkeypatch, loader, client=client)
    _enter(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на сегодня"))
    texts = _texts(messages)

    assert yclients_slots.YCLIENTS_FILE_FALLBACK_WARNING in texts
    assert "Источник слотов: файл расписания. Данные на 08:00 МСК." in texts
    assert loader.count >= 1
    draft = _session(bot).pending_post
    assert draft is not None
    assert "Из: 10:00" in draft.text


def test_bot_without_any_source_gives_clear_message_and_warning(monkeypatch):
    bot = _bot(monkeypatch, FileLoader(None))
    _enter(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на сегодня"))
    texts = _texts(messages)

    assert messages[0].text in {
        schedule_module.SCHEDULE_NO_BRANCH_TEXT,
        schedule_module.SCHEDULE_NOT_CONNECTED_TEXT,
    }
    assert yclients_slots.ADMIN_NO_SLOTS_WARNING in texts
    assert _session(bot).pending_post is None


def test_bot_stale_file_needs_confirmation_callback(monkeypatch):
    old = NOW - timedelta(hours=10)
    loader = FileLoader(
        _file_slots(
            masters=(_master("Из файла", "Мастер", [(600, 660)]),),
            fetched_at=old,
            from_cache=True,
        )
    )
    bot = _bot(monkeypatch, loader)
    _enter(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на сегодня"))
    texts = _texts(messages)

    assert messages[0].text == yclients_slots.SLOTS_STALE_TEXT
    assert yclients_slots.ADMIN_FILE_STALE_WARNING in texts
    assert _session(bot).pending_post is None
    assert _session(bot).pending_stale_slots
    buttons = [
        button["callback_data"]
        for row in messages[0].reply_markup["inline_keyboard"]
        for button in row
    ]
    assert "slots:stale" in buttons

    # Явное подтверждение владельца: пост по устаревшим данным формируется.
    second = bot.handle(_cb("slots:stale"))

    assert _session(bot).pending_post is not None
    assert "Черновик поста" in _texts(second)


def test_bot_yclients_only_without_settings_is_clear_error(monkeypatch):
    loader = FileLoader(
        _file_slots(masters=(_master("Из файла", "Мастер", [(600, 660)]),))
    )
    bot = _bot(monkeypatch, loader, source="yclients")
    _enter(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на сегодня"))

    assert messages[0].text == yclients_slots.SLOTS_UNAVAILABLE_TEXT
    assert loader.count == 0
    assert _session(bot).pending_post is None


def test_bot_file_mode_does_not_touch_network(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(default=FakeResponse(500))
    client = make_client(transport)
    monkeypatch.setattr(yclients_client, "build_client", lambda **kwargs: client)
    loader = FileLoader(
        _file_slots(masters=(_master("Из файла", "Мастер", [(600, 660)]),))
    )
    bot = _bot(monkeypatch, loader, source="file")
    _enter(bot)

    bot.handle(_msg("Сделай свободные окошки на сегодня"))

    assert transport.calls == []
    assert _session(bot).pending_post is not None


def test_bot_belyaevo_uses_its_own_company_id(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            f"/book_staff/{COMPANY_BB}": [
                staff_payload((11, "Карина", "Мастер маникюра", True))
            ],
            f"/book_times/{COMPANY_BB}": [times_payload("10:00")],
            f"/book_staff/{COMPANY_BL}": [
                staff_payload((21, "Тина", "Мастер парикмахер", True))
            ],
            f"/book_times/{COMPANY_BL}": [times_payload("12:00")],
        }
    )
    client = make_client(transport)
    bot = _bot(monkeypatch, FileLoader(None), client=client)
    _enter(bot, LOCATION_TK_BL)

    bot.handle(_msg("Сделай свободные окошки на сегодня"))

    draft = _session(bot).pending_post
    assert draft is not None
    assert draft.location_id == LOCATION_TK_BL
    assert "Тина" in draft.text
    assert "Карина" not in draft.text
    staff_paths = [path for path in transport.paths if path.startswith("/book_staff")]
    assert staff_paths and all(COMPANY_BL in path for path in staff_paths)

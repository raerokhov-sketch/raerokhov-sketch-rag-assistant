"""Диагностика зонда YClients: ``--all-times`` и ``--trace`` (запуск 12Б-3).

HTTP подменён фиктивным транспортом: реальных сетевых запросов нет, токены в
тестах только фиктивные, имена мастеров в выводе маскируются. Проверяется,
что трасса показывает числа на каждом этапе пути до поста, называет правило
или константу, отсекшую время, и что публикации/лишних запросов нет.
"""

from __future__ import annotations

import importlib.util
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from rag_assistant.content import free_slots_display as display
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content import yclients_client, yclients_export

PROBE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "yclients_probe.py"
PARTNER_TOKEN = "partner-secret-diag-123"
USER_TOKEN = "user-secret-diag-456"
COMPANY_BB = "183947"
API_BASE = "https://api.yclients.com/api/v1"
TODAY = date(2026, 12, 24)
# 09:45 по Москве: времена до 09:45 включительно считаются прошедшими.
NOW = datetime(2026, 12, 24, 9, 45, tzinfo=timezone(timedelta(hours=3)))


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
        self.routes = {key: list(value) for key, value in (routes or {}).items()}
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

    def times_paths(self) -> list[str]:
        """Пути запросов ``book_times`` (кого и на какую дату опрашивали)."""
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
) -> dict:
    """Словарь сотрудника в формате ответа ``book_staff``."""
    return {
        "id": staff_id,
        "name": name,
        "position": {"title": position},
        "bookable": bookable,
        "is_online": is_online,
    }


def times_payload(*times: str) -> FakeResponse:
    """Ответ ``book_times``: времена начала записи."""
    return FakeResponse(
        200, {"success": True, "data": [{"time": value} for value in times]}
    )


def make_client(transport: FakeTransport) -> yclients_client.YClientsClient:
    """Клиент с фиктивным транспортом: без паузы, без сети, без реального сна."""
    return yclients_client.YClientsClient(
        partner_token=PARTNER_TOKEN,
        user_token=USER_TOKEN,
        base_url=API_BASE,
        transport=transport,
        min_interval=0,
        retry_pause=0,
        cache_ttl=0,
        now=lambda: NOW,
        sleep=lambda _seconds: None,
        clock=lambda: 0.0,
    )


def configure_yclients(monkeypatch) -> None:
    """Фиктивные токены и company_id в окружении (значения не настоящие)."""
    monkeypatch.setenv("YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    monkeypatch.setenv("YCLIENTS_USER_TOKEN", USER_TOKEN)
    monkeypatch.setenv("YCLIENTS_COMPANY_ID_TK_BB", COMPANY_BB)
    monkeypatch.delenv("YCLIENTS_SERVICE_IDS_TK_BB", raising=False)
    monkeypatch.delenv("YCLIENTS_EXPORT_DIR", raising=False)
    yclients_export.clear_export_cache()


@pytest.fixture
def diag_limits(monkeypatch):
    """Явные значения лимитов показа: тест не зависит от локального .env."""
    monkeypatch.setattr(display, "MAX_WINDOWS", 4)
    monkeypatch.setattr(display, "MAX_WINDOWS_TOTAL", 8)
    monkeypatch.setattr(display, "MIN_SERVICE_MINUTES", 60)
    monkeypatch.setattr(display, "STEP_MINUTES", 180)
    monkeypatch.setattr(slots_post, "SLOTS_POST_SHOW_MASTERS", True)
    yclients_export.clear_export_cache()
    yield
    yclients_export.clear_export_cache()


def _load_probe():
    """Модуль scripts/yclients_probe.py (скрипт, не пакет)."""
    spec = importlib.util.spec_from_file_location(
        "yclients_probe_diag_under_test", PROBE_SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _blocks(output: str) -> dict[str, str]:
    """Абзацы сотрудников из трассы: маска имени → текст до следующего."""
    tail = output.split("Трасса пути до поста", 1)[-1]
    blocks: dict[str, str] = {}
    current = ""
    for line in tail.splitlines():
        match = re.match(r"^  \d+\. (\S+) · ", line)
        if match:
            current = match.group(1)
            blocks[current] = line
        elif current:
            blocks[current] += "\n" + line
    return blocks


def test_all_times_prints_every_time(monkeypatch, capsys):
    configure_yclients(monkeypatch)
    probe = _load_probe()
    transport = FakeTransport(
        {
            "/book_staff": [staff_response(staff_item(11, "Карина"))],
            "/book_times": [
                times_payload("10:00", "11:00", "12:00", "13:00", "14:00")
            ],
        }
    )
    client = make_client(transport)
    monkeypatch.setattr(yclients_client, "build_client", lambda **kwargs: client)

    code = probe.main(["--location", "TK_BB", "--date", "2026-12-24", "--limit", "1"])
    preview = capsys.readouterr().out
    code_all = probe.main(
        [
            "--location",
            "TK_BB",
            "--date",
            "2026-12-24",
            "--limit",
            "1",
            "--all-times",
        ]
    )
    full = capsys.readouterr().out

    assert code == 0 and code_all == 0
    assert "     времён: 5 · первые: 10:00, 11:00, 12:00" in preview
    assert "13:00" not in preview and "14:00" not in preview
    assert "     времён: 5 · все: 10:00, 11:00, 12:00, 13:00, 14:00" in full
    assert "Кар***" in full and "Карина" not in full


def test_trace_shows_stages_limits_and_masked_post(
    monkeypatch, capsys, diag_limits
):
    configure_yclients(monkeypatch)
    probe = _load_probe()
    monkeypatch.setattr(probe, "_now", lambda: NOW)
    monkeypatch.setattr(probe, "_project_today", lambda moment=None: TODAY)
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    staff_item(11, "Карина", position="Мастер маникюра"),
                    staff_item(12, "Людмила", position="Мастер маникюра"),
                    staff_item(13, "Марина", position="Мастер парикмахер"),
                )
            ],
            "/book_times": [
                # сегодня: по 4-6 времён, часть уже прошла (сейчас 09:45 МСК)
                times_payload("09:00", "10:00", "11:00", "12:00", "13:00"),
                times_payload(
                    "10:00", "11:00", "12:00", "13:00", "14:00", "15:00"
                ),
                times_payload("16:00", "17:00", "18:00", "19:00"),
                # завтра утром: часть позже границы «до 12:00»
                times_payload("10:00", "11:00", "11:30", "12:00"),
                times_payload("10:30", "12:00"),
                times_payload(),
            ],
        }
    )
    client = make_client(transport)
    monkeypatch.setattr(yclients_client, "build_client", lambda **kwargs: client)

    code = probe.main(["--location", "TK_BB", "--date", "2026-12-24", "--trace"])
    output = capsys.readouterr().out
    blocks = _blocks(output)
    karina = blocks["Кар***"]
    lyudmila = blocks["Люд***"]
    marina = blocks["Мар***"]

    assert code == 0
    assert "SLOTS_MAX_WINDOWS=4" in output
    assert "SLOTS_MAX_WINDOWS_TOTAL=8" in output
    assert "MIN_MASTER_WINDOWS=2" in output
    assert "MORNING_END_MINUTES=720" in output
    assert "SLOTS_MIN_SERVICE_MINUTES=60" in output
    assert "SLOTS_LEAD_MINUTES=60" in output
    assert "SLOTS_MIN_GAP_MINUTES=30" in output

    assert "(а) получено от API: 9 · сегодня 5, завтра 4" in karina
    assert (
        "(б) после прошедших сегодня: 8 · отсечено: 09:00 "
        "(прошедшее сегодня время (сейчас 09:45 МСК))"
    ) in karina
    # Запуск 12Б-6: «завтра до 12:00» — это «начало ≤ 12:00», поэтому все
    # завтрашние времена (10:00, 11:00, 11:30, 12:00) остаются.
    assert (
        "(в) после границы «сегодня + завтра до 12:00»: 8 · "
        "отсечено: — (граница «завтра до 12:00»: "
        "MORNING_END_MINUTES=720, SLOTS_MIN_SERVICE_MINUTES=60)"
    ) in karina
    assert (
        "(г) после лимитов на пост и карточку: 6 · отсечено: 10:00 "
        "(SLOTS_MAX_WINDOWS=4 на мастера); 12:00 "
        "(SLOTS_MAX_WINDOWS_TOTAL=8 на пост"
    ) in karina
    assert (
        "(д) в тексте поста: 6 · на карточке: 6 · "
        "сегодня: 11:00, 13:00; завтра: 10:00, 11:00, 11:30, 12:00"
    ) in karina

    assert "(а) получено от API: 8 · сегодня 6, завтра 2" in lyudmila
    assert (
        "(б) после прошедших сегодня: 8 · отсечено: — (правило не сработало)"
    ) in lyudmila
    assert (
        "(в) после границы «сегодня + завтра до 12:00»: 8 · отсечено: — "
        "(граница «завтра до 12:00»: MORNING_END_MINUTES=720, "
        "SLOTS_MIN_SERVICE_MINUTES=60)"
    ) in lyudmila
    assert (
        "отсечено: 10:00, 13:00 (SLOTS_MAX_WINDOWS=4 на мастера); "
        "12:00 (SLOTS_MAX_WINDOWS_TOTAL=8"
    ) in lyudmila
    assert (
        "(д) в тексте поста: 5 · на карточке: 5 · "
        "сегодня: 11:00, 14:00, 15:00; завтра: 10:30, 12:00"
    ) in lyudmila

    assert "(а) получено от API: 4 · сегодня 4, завтра 0" in marina
    assert (
        "отсечено: — (SLOTS_MAX_WINDOWS=4 на мастера); 17:00 "
        "(SLOTS_MAX_WINDOWS_TOTAL=8"
    ) in marina
    assert (
        "(д) в тексте поста: 3 · на карточке: 3 · "
        "сегодня: 16:00, 18:00, 19:00; завтра: —"
    ) in marina

    # Текст поста и карточка: времена начала как есть, имена замаскированы.
    assert "Кар***: 11:00, 13:00" in output
    assert "Люд***: 11:00, 14:00, 15:00" in output
    assert "Мар***: 16:00, 18:00, 19:00" in output
    assert "Завтра утром, 25 декабря:" in output
    assert "Кар***: 10:00, 11:00, 11:30, 12:00" in output
    assert "Люд***: 10:30, 12:00" in output
    assert "Свободные окошки" in output
    for name in ("Карина", "Людмила", "Марина"):
        assert name not in output, "имена мастеров маскируются"
    assert PARTNER_TOKEN not in output and USER_TOKEN not in output
    assert all(
        path.startswith(("/book_staff", "/book_times", "/schedule"))
        for path in transport.paths
    ), "сеть — только book_staff, book_times и расписание сотрудника"
    assert len(transport.times_paths()) == 6, "3 сотрудника: сегодня и завтра"


def test_trace_without_morning_for_other_date(monkeypatch, capsys, diag_limits):
    configure_yclients(monkeypatch)
    probe = _load_probe()
    monkeypatch.setattr(probe, "_now", lambda: NOW)
    monkeypatch.setattr(probe, "_project_today", lambda moment=None: TODAY)
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_response(
                    staff_item(11, "Карина", position="Мастер маникюра"),
                    staff_item(12, "Людмила", position="Мастер маникюра"),
                )
            ],
            "/book_times": [times_payload("10:00", "12:00")],
        }
    )
    client = make_client(transport)
    monkeypatch.setattr(yclients_client, "build_client", lambda **kwargs: client)

    code = probe.main(["--location", "TK_BB", "--date", "2026-12-26", "--trace"])
    output = capsys.readouterr().out

    assert code == 0
    assert "только «Сегодня»" in output
    assert "граница не применяется" in output
    assert len(transport.times_paths()) == 2, "на завтра времена не запрашиваются"
    assert "сегодня: 10:00, 12:00" in output
    assert "Завтра утром" not in output

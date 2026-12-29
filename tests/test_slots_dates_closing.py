"""Диапазоны дат, метки секций, правило закрытия и лимиты (запуск 12Б-4).

Проверяется реальный сценарий «завтра-послезавтра»: несколько секций по датам,
метки «Сегодня/Завтра/Послезавтра/дата», день без окон остаётся секцией,
правило «последнее начало не позже закрытия минус SLOTS_MIN_SERVICE_MINUTES»
для YClients и файла, выбор времён при лимите, согласованность карточки и
текста поста, один источник и одно «По данным на HH:MM» на все секции.
HTTP и время подменены: реальных запросов и обращений к модели нет.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from rag_assistant import schedule as schedule_module
from rag_assistant.bot import handlers as handlers_module
from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content import free_slots_display as display
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content import slots_card, yclients_client, yclients_export
from rag_assistant.content.dates import resolve_dates
from rag_assistant.content.facts import Facts
from rag_assistant.knowledge.locations import LOCATION_TK_BB, LOCATION_TK_BL

PARTNER_TOKEN = "partner-secret-closing-123"
USER_TOKEN = "user-secret-closing-456"
COMPANY_BB = "183947"
API_BASE = "https://api.yclients.com/api/v1"
# 28.12.2026, 09:00 МСК — «сегодня» бота и время получения данных.
TODAY = date(2026, 12, 28)
TOMORROW = date(2026, 12, 29)
DAY_AFTER = date(2026, 12, 30)
NOW = datetime(2026, 12, 28, 9, 0, tzinfo=timezone(timedelta(hours=3)))
CHAT_ID = 901
USER_ID = 902
CONTACTS = (
    "Адрес: Москва, ул. Менжинского, д.27",
    "Телефон: +7 (985) 333-08-69",
    "Telegram: @Tochka_babushkinskaya",
    "Онлайн-запись: https://n1411846.yclients.ru",
    "Часы работы: 10:00–22:00",
)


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


def make_client(transport: FakeTransport) -> yclients_client.YClientsClient:
    """Клиент с фиктивным транспортом: без паузы, без сети, без сна."""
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


def configure_yclients(monkeypatch, *, bb: str = COMPANY_BB) -> None:
    """Фиктивные токены и company_id в окружении (значения не настоящие)."""
    monkeypatch.setenv("YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    monkeypatch.setenv("YCLIENTS_USER_TOKEN", USER_TOKEN)
    if bb:
        monkeypatch.setenv("YCLIENTS_COMPANY_ID_TK_BB", bb)
        monkeypatch.setenv("YCLIENTS_COMPANY_ID_TK_BL", bb)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Изоляция от .env: источник по умолчанию «YClients → файл»."""
    monkeypatch.delenv("SLOTS_SOURCE", raising=False)
    monkeypatch.delenv("YCLIENTS_EXPORT_DIR", raising=False)
    yclients_export.clear_export_cache()
    yield
    yclients_export.clear_export_cache()


def _slots(day: date, masters=(), *, source: str = "yclients", fetched_at=NOW):
    """Окна на дату: ``(имя, должность, [(начало, конец), ...])``."""
    return slots_post.ScheduleSlots(
        day=day,
        masters=tuple(
            schedule_module.MasterWindows(
                master=name,
                position=position,
                windows=tuple(
                    schedule_module.FreeWindow(start, end)
                    for start, end in windows
                ),
            )
            for name, position, windows in masters
        ),
        fetched_at=fetched_at,
        source=source,
    )


def _facts(hours="10:00–22:00") -> Facts:
    profile = {
        "address": "Москва, ул. Менжинского, 27",
        "phone": "+7 (985) 333-08-69",
        "telegram": "@tochkamenzhinskogo",
        "booking_url": "https://n1411846.yclients.ru",
    }
    if hours is not None:
        profile["hours"] = hours
    return Facts(
        location_id=LOCATION_TK_BB,
        profile=profile,
        cta=("Запишитесь в Telegram",),
        hashtags=(("#Москва", "TK_SHARED"),),
        season_note="Дата: 28.12.2026, сезон: зима.",
    )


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


def _bot(monkeypatch, *, facts=None, client=None, loader=None) -> TelegramBot:
    """Бот с фиктивными расписанием/часами/CQG: без сети и записи."""
    monkeypatch.setattr(handlers_module, "project_today", lambda now=None: TODAY)
    monkeypatch.setattr(handlers_module.TelegramBot, "_slots_now", lambda self: NOW)
    if loader is not None:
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
    return TelegramBot(
        writer_factory=lambda: _Writer(),
        facts_factory=lambda location_id, platform="Telegram": facts or _facts(),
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


def _session(bot: TelegramBot):
    return bot._sessions.get(CHAT_ID)


def _texts(messages) -> str:
    return "\n".join(str(getattr(message, "text", "") or "") for message in messages)


def test_resolve_dates_forms():
    cases = {
        "Сделай свободные окошки на завтра-послезавтра по Бабушкинской": (
            TOMORROW,
            DAY_AFTER,
        ),
        "Сделай свободные окошки сегодня и завтра": (TODAY, TOMORROW),
        "Сделай свободные окошки на 29 и 30": (TOMORROW, DAY_AFTER),
        "Сделай свободные окошки 29-30 декабря": (TOMORROW, DAY_AFTER),
        "Сделай свободные окошки на 29.12 и 30.12": (TOMORROW, DAY_AFTER),
        "Сделай свободные окошки на 29, 30 и 31 декабря": (
            TOMORROW,
            DAY_AFTER,
            date(2026, 12, 31),
        ),
        "Сделай свободные окошки на 29-31 декабря": (
            TOMORROW,
            DAY_AFTER,
            date(2026, 12, 31),
        ),
        "Сделай свободные окошки на 31.12 и 02.01": (
            date(2026, 12, 31),
            date(2027, 1, 2),
        ),
        "Сделай свободные окошки на завтра": (TOMORROW,),
        "Сделай свободные окошки": (),
    }
    for text, expected in cases.items():
        result = resolve_dates(text, today=TODAY)
        assert result.dates == expected, text
        assert result.too_many is False, text


def test_resolve_dates_too_many_is_refused():
    result = resolve_dates("Сделай свободные окошки на 28-31 декабря", today=TODAY)

    assert result.too_many is True
    assert len(result.dates) == 4

    # Ровно три дня — ещё можно.
    three = resolve_dates("Сделай свободные окошки на 29-31 декабря", today=TODAY)
    assert three.too_many is False
    assert len(three.dates) == 3


def test_day_section_labels():
    assert display.day_section_label(TODAY, TODAY) == "Сегодня, 28 декабря"
    assert display.day_section_label(TOMORROW, TODAY) == "Завтра, 29 декабря"
    assert display.day_section_label(DAY_AFTER, TODAY) == "Послезавтра, 30 декабря"
    assert (
        display.day_section_label(date(2026, 12, 31), TODAY)
        == "31 декабря, четверг"
    )
    # Без «сегодня» относительных меток нет — дата и день недели.
    assert display.day_section_label(TODAY, None) == "28 декабря, понедельник"


def test_closing_rule_for_exact_and_file_starts():
    facts = _facts("10:00–22:00")
    exact = _slots(
        TOMORROW,
        [
            (
                "Карина",
                "Мастер маникюра",
                [
                    (600, 660),
                    (1260, 1320),  # 21:00
                    (1275, 1335),  # 21:15
                    (1290, 1350),  # 21:30
                    (1320, 1380),  # 22:00
                ],
            )
        ],
    )
    text = slots_post.build_schedule_slots_text(exact, facts=facts)
    block = text.split("Часы работы")[0]

    assert "21:00" in block
    for dropped in ("21:15", "21:30", "22:00"):
        assert dropped not in block, dropped

    # Файл расписания: интервал 19:30–23:30 даёт варианты 19:30 и 22:30,
    # правило закрытия (последнее начало 21:00) оставляет только 19:30.
    file_slots = _slots(
        TOMORROW,
        [("Карина", "Мастер маникюра", [(19 * 60 + 30, 23 * 60 + 30)])],
        source=slots_post.SOURCE_FILE,
    )
    file_text = slots_post.build_schedule_slots_text(file_slots, facts=facts)

    assert "19:30" in file_text
    assert "22:30" not in file_text


def test_closing_rule_other_location_and_missing_hours():
    # Другие часы работы локации: закрытие 20:00 → последнее начало 19:00.
    close = display.parse_hours_close_minutes("10:00–20:00")
    assert close == 20 * 60
    section = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        [("Мастер", "Карина", [(19 * 60, 20 * 60), (19 * 60 + 15, 20 * 60)])],
        exact_starts=True,
        close_minutes=close,
    )
    assert section.starts == (19 * 60,)

    # Часы не заданы: правило не применяется.
    no_hours = _facts(hours=None)
    assert slots_post.closing_minutes(no_hours) is None
    slots = _slots(
        TOMORROW, [("Карина", "Мастер", [(1320, 1380), (1260, 1320)])]
    )
    text = slots_post.build_schedule_slots_text(slots, facts=no_hours)
    assert "22:00" in text and "21:00" in text


def test_selection_under_limit_spreads_and_keeps_allowed_edges():
    starts = [(600 + index * 30, 660 + index * 30) for index in range(11)]
    rows = [("Мастер", "Карина", starts)]

    limited = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        rows,
        limit_windows=4,
        limit_total=4,
        exact_starts=True,
        close_minutes=22 * 60,
    )
    picks = limited.groups[0].masters[0].starts
    # Не «первое и последнее»: запуск 12Б-6 выбирает ближайшее к 11:00 утреннее
    # (11:00), ближайшее к 14:30 дневное (14:30) и добирает остальные с шагом
    # не меньше 60 минут — самое раннее время больше не сохраняется.
    assert picks == (600, 660, 810, 870)
    assert list(picks) == sorted(picks)
    assert picks[0] == min(value for value, _ in starts)
    assert picks[-1] <= max(value for value, _ in starts)

    # Крайние — только допустимые: 21:30 и 22:00 отсечены закрытием,
    # последнее показанное у мастера — 21:00.
    late = display.build_section(
        "day:2026-12-29",
        TOMORROW,
        [
            (
                "Мастер",
                "Карина",
                [
                    (1200, 1260),
                    (1230, 1290),
                    (1260, 1320),
                    (1275, 1335),
                    (1290, 1350),
                    (1320, 1380),
                ],
            )
        ],
        limit_windows=2,
        limit_total=2,
        exact_starts=True,
        close_minutes=22 * 60,
    )
    assert late.groups[0].masters[0].starts == (1200, 1260)


def test_two_days_in_text_and_card_are_consistent(tmp_path):
    day1 = _slots(
        TOMORROW,
        [("Карина", "Мастер маникюра", [(600, 660), (780, 840), (900, 960)])],
        source=slots_post.SOURCE_FILE,
    )
    day2 = _slots(
        DAY_AFTER,
        [("Карина", "Мастер маникюра", [(1080, 1140), (1200, 1260), (1260, 1320)])],
        source=slots_post.SOURCE_FILE,
    )
    sections = slots_post.date_sections(
        [day1, day2], today=TODAY, close_minutes=22 * 60
    )
    block = slots_post.windows_block(
        days_slots=[day1, day2], today=TODAY, close_minutes=22 * 60
    )
    lines = slots_card.card_lines(sections)

    assert block == "\n".join(
        [
            "Завтра, 29 декабря:",
            "Мастер маникюра",
            "Карина: 10:00, 13:00, 15:00",
            "Послезавтра, 30 декабря:",
            "Мастер маникюра",
            "Карина: 18:00, 20:00, 21:00",
        ]
    )
    assert lines == (
        "Свободные окошки",
        "Завтра, 29 декабря",
        "Мастер маникюра",
        "Карина: 10:00, 13:00, 15:00",
        "Послезавтра, 30 декабря",
        "Мастер маникюра",
        "Карина: 18:00, 20:00, 21:00",
    )

    # Карточка Pillow: оба дня помещаются и совпадают с текстом поста.
    source = tmp_path / "bg.png"
    Image.new("RGB", (1024, 1536), (200, 195, 190)).save(source)
    card = slots_card.render_slots_card(
        source,
        sections,
        location_id=LOCATION_TK_BB,
        contacts_lines=CONTACTS,
        prepared_at=NOW,
        output_dir=tmp_path,
    )
    drawn = "\n".join(card.lines)
    for marker in (
        "Завтра, 29",
        "Послезавтра, 30",
        "Карина: 10:00, 13:00, 15:00",
        "Карина: 18:00, 20:00, 21:00",
    ):
        assert marker in drawn, marker


def test_empty_day_section_and_range_titles():
    empty_day = _slots(TOMORROW, [], source=slots_post.SOURCE_FILE)
    with_windows = _slots(
        DAY_AFTER,
        [("Карина", "Мастер маникюра", [(600, 660)])],
        source=slots_post.SOURCE_FILE,
    )
    sections = slots_post.date_sections(
        [empty_day, with_windows], today=TODAY, close_minutes=22 * 60
    )

    assert [section.label for section in sections] == [
        "Завтра, 29 декабря",
        "Послезавтра, 30 декабря",
    ]
    assert sections[0].has_windows is False
    assert sections[0].empty_note == "Свободных окон нет."

    text = slots_post.build_schedule_slots_text(
        days_slots=(empty_day, with_windows),
        location_id=LOCATION_TK_BB,
        facts=_facts(),
        today=TODAY,
    )
    assert text.startswith("Свободные окошки на 29–30.12.")
    assert "Завтра, 29 декабря:" in text
    assert "Свободных окон нет." in text
    assert "Послезавтра, 30 декабря:" in text
    assert "Карина: 10:00" in text
    card_lines = slots_card.card_lines(sections)
    assert "Завтра, 29 декабря" in card_lines
    assert "Свободных окон нет." in card_lines

    # Не подряд идущие даты — через запятую, один день — как раньше.
    day_31 = _slots(
        date(2026, 12, 31),
        [("Карина", "Мастер", [(600, 660)])],
        source=slots_post.SOURCE_FILE,
    )
    non_consecutive = slots_post.build_schedule_slots_text(
        days_slots=(empty_day, day_31),
        location_id=LOCATION_TK_BB,
        facts=_facts(),
        today=TODAY,
    )
    assert non_consecutive.startswith("Свободные окошки на 29, 31.12.")
    single = slots_post.build_schedule_slots_text(
        days_slots=(with_windows,),
        location_id=LOCATION_TK_BB,
        facts=_facts(),
        today=TODAY,
    )
    assert single.startswith("Свободные окошки на 30.12.")
    assert "Послезавтра, 30 декабря:" in single
    # Четвёртый день — обычная дата с днём недели.
    later = slots_post.date_sections([day_31], today=TODAY, close_minutes=22 * 60)
    assert later[0].label == "31 декабря, четверг"


def test_single_explicit_date_and_legacy_morning_are_unchanged():
    day = _slots(
        TOMORROW,
        [("Карина", "Мастер маникюра", [(720, 1320)])],
        source=slots_post.SOURCE_FILE,
    )
    single = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BB, today=TODAY, days_slots=(day,), facts=_facts()
    )
    # Явный день — весь день, без «Завтра утром» и без обрезки по 12:00;
    # правило закрытия: 21:00 — последнее допустимое начало.
    assert single.text.startswith("Свободные окошки на 29.12.")
    assert "Завтра, 29 декабря:" in single.text
    assert "Завтра утром" not in single.text
    assert "Карина: 12:00, 15:00, 18:00, 21:00" in single.text

    today_slots = _slots(
        TODAY,
        [("Карина", "Мастер маникюра", [(600, 1020)])],
        source=slots_post.SOURCE_FILE,
    )
    tomorrow = _slots(
        TOMORROW,
        [("Карина", "Мастер маникюра", [(600, 720), (900, 1020)])],
        source=slots_post.SOURCE_FILE,
    )
    legacy = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BB,
        today=TODAY,
        slots=today_slots,
        tomorrow_slots=tomorrow,
        facts=_facts(),
    )
    assert legacy.text.startswith("Свободные окошки на 28.12.")
    assert "Сегодня, 28 декабря:" in legacy.text
    assert "Завтра утром, 29 декабря:" in legacy.text
    morning = legacy.text.split("Завтра утром, 29 декабря:", 1)[1]
    assert "10:00" in morning
    assert "12:00" not in morning
    assert "15:00" not in morning


def test_bot_range_request_queries_only_needed_dates(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [
                staff_payload((11, "Карина", "Мастер маникюра", True))
            ],
            "/book_times": [
                times_payload("10:00", "12:00", "21:00", "21:30", "22:00"),
                times_payload("11:00", "21:15", "22:00"),
            ],
        }
    )
    client = make_client(transport)
    bot = _bot(monkeypatch, client=client)
    _enter(bot)

    messages = bot.handle(
        _msg("Сделай свободные окошки на завтра-послезавтра по Бабушкинской")
    )
    texts = _texts(messages)
    session = _session(bot)
    draft = session.pending_post

    assert draft is not None
    assert draft.text.startswith("Свободные окошки на 29–30.12.")
    assert "Завтра, 29 декабря:" in draft.text
    assert "Послезавтра, 30 декабря:" in draft.text
    assert "Сегодня, 29 декабря" not in draft.text
    assert "Завтра утром" not in draft.text
    block = draft.text.split("Часы работы")[0]
    assert "Карина: 10:00, 12:00, 21:00" in block
    assert "Карина: 11:00" in block
    for dropped in ("21:15", "21:30", "22:00"):
        assert dropped not in block, dropped
    assert draft.text.count("По данным на 09:00.") == 1
    assert "Источник слотов: YClients. Данные на 09:00 МСК." in texts

    paths = transport.times_paths()
    assert len(paths) == 2
    assert any("2026-12-29" in path for path in paths)
    assert any("2026-12-30" in path for path in paths)
    assert all("2026-12-28" not in path for path in paths)
    # Запуск 12Б-6: кроме book_staff/book_times читается расписание сотрудника
    # (/schedule/... — конец смены мастера); лишних дат и других запросов нет.
    assert all(
        path.startswith(("/book_staff", "/book_times", "/schedule"))
        for path in transport.paths
    )
    assert len(session.slots_days) == 2
    sections = bot._slots_sections(session)
    assert [section.label for section in sections] == [
        "Завтра, 29 декабря",
        "Послезавтра, 30 декабря",
    ]


def test_bot_too_many_dates_refused_without_requests(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport({})
    client = make_client(transport)
    bot = _bot(monkeypatch, client=client)
    _enter(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на 28-31 декабря"))

    assert messages[0].text == handlers_module.FREE_SLOTS_TOO_MANY_DATES_TEXT
    assert "Уточните" in messages[0].text
    assert _session(bot).pending_post is None
    assert transport.calls == []


def test_bot_file_two_dates_same_source_time_and_empty_day(monkeypatch):
    monkeypatch.setenv("SLOTS_SOURCE", "file")
    calls = []

    def loader(location_id, day):
        calls.append((location_id, day))
        if day == TOMORROW:
            return _slots(
                TOMORROW,
                [("Карина", "Мастер маникюра", [(600, 660)])],
                source=slots_post.SOURCE_FILE,
            )
        if day == DAY_AFTER:
            return _slots(DAY_AFTER, [], source=slots_post.SOURCE_FILE)
        raise AssertionError(f"лишний день: {day}")

    bot = _bot(monkeypatch, loader=loader)
    _enter(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на 29 и 30"))
    texts = _texts(messages)
    draft = _session(bot).pending_post

    assert calls == [(LOCATION_TK_BB, TOMORROW), (LOCATION_TK_BB, DAY_AFTER)]
    assert draft is not None
    assert draft.text.startswith("Свободные окошки на 29–30.12.")
    assert "Завтра, 29 декабря:" in draft.text
    assert "Послезавтра, 30 декабря:" in draft.text
    assert draft.text.count("Свободных окон нет.") == 1
    assert "Карина: 10:00" in draft.text
    assert draft.text.count("По данным на 09:00.") == 1
    assert "Источник слотов: файл расписания. Данные на 09:00 МСК." in texts


def test_bot_missing_hours_warns_and_keeps_late_times(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер", True))],
            "/book_times": [times_payload("10:00", "21:30", "22:00")],
        }
    )
    client = make_client(transport)
    bot = _bot(monkeypatch, facts=_facts(hours=None), client=client)
    _enter(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на завтра"))
    texts = _texts(messages)
    draft = _session(bot).pending_post

    assert draft is not None
    block = draft.text.split("По данным")[0]
    # Запуск 12Б-6: конец смены мастера не определён — последнее время сетки
    # 22:00 скрыто; 21:30 остаётся (до следующего времени сетки 30 минут).
    assert "22:00" not in block
    assert "21:30" in block
    assert handlers_module.CLOSING_HOURS_WARNING in texts


def test_bot_story_uses_nearest_day_with_windows(monkeypatch):
    configure_yclients(monkeypatch)
    transport = FakeTransport(
        {
            "/book_staff": [staff_payload((11, "Карина", "Мастер", True))],
            "/book_times": [
                times_payload("21:30", "22:00"),  # 29.12 после закрытия пусто
                times_payload("11:00", "12:00"),  # 30.12 есть окна
            ],
        }
    )
    client = make_client(transport)
    bot = _bot(monkeypatch, client=client)
    _enter(bot)

    bot.handle(_msg("Сделай сторис свободные окошки на завтра-послезавтра"))
    session = _session(bot)
    draft = session.pending_post

    assert draft is not None
    assert "Завтра, 29 декабря:" in draft.text
    assert "Свободных окон нет." in draft.text
    assert "Послезавтра, 30 декабря:" in draft.text
    story = session.pending_story
    assert story is not None
    # Два дня в сторис не помещаются — ближайший день с окошками (30.12);
    # правила сторис прежние: для «послезавтра» оффер без префикса дня.
    # Запуск 12Б-6: конец смены мастера известен (22:00), поэтому 12:00 —
    # допустимое начало, как и раньше.
    assert story.offer == "Ближайшие окна — 11:00, 12:00"

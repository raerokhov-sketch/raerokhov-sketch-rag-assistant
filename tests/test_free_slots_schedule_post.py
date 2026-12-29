"""Пост «Свободные окошки» из таблицы расписания Google Sheets (запуск 8).

Тесты изолированы от реального ``.env``: ``SCHEDULE_SHEET_ID`` и источник
расписания задаются/сбрасываются через ``monkeypatch``.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timezone
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import Workbook
from quality_fixtures import facts_tk

from rag_assistant import schedule as schedule_module
from rag_assistant.bot import handlers as handlers_module
from rag_assistant.bot.handlers import (
    VISUAL_QUESTION_TEXT,
    VOICE_RECOGNIZED_PREFIX,
    TelegramBot,
)
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content.free_slots import BusyInterval, OccupancyReport
from rag_assistant.content.media_bank import MediaResolution
from rag_assistant.content.quality_gate import validate_post_draft
from rag_assistant.content.story import (
    STORY_CTA_LIMIT,
    STORY_OFFER_LIMIT,
    STORY_TITLE_LIMIT,
)

CHAT_ID = 100
USER_ID = 1
# Фиксированное «сегодня» бота: 17.12.2026, 19:09 МСК.
FROZEN_MSK = datetime(2026, 12, 17, 16, 9, tzinfo=timezone.utc)
TODAY = date(2026, 12, 17)
TOMORROW = date(2026, 12, 18)
FETCHED_AT = FROZEN_MSK
NO_DATA_PHRASE = "на 25 декабря"


def _xlsx(rows) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Расписание"
    sheet.append(
        [
            "Филиал",
            "Дата",
            "Мастер",
            "Рабочие интервалы",
            "Доступно, мин",
            "Занято, мин",
            "Загрузка",
            "Свободные интервалы",
        ]
    )
    for row in rows:
        sheet.append(list(row))
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _data(rows, *, fetched_at: datetime | None = FETCHED_AT):
    parsed = schedule_module.parse_schedule(_xlsx(rows))
    return replace(parsed, fetched_at=fetched_at)


def _rows(day: date):
    """Строки филиала 183947: Карина, Ляля (только имя в посте), Вера

    и мастер чужого филиала 000000. Окно Веры короче 30 минут — оно скрыто.
    """
    stamp = day.strftime("%d.%m.%Y")
    return [
        [
            "183947",
            stamp,
            "Карина",
            "10:00–22:00",
            720,
            60,
            "9%",
            "10:00–11:00 (60 мин), 12:00–22:00 (600 мин)",
        ],
        [
            "183947",
            stamp,
            "Ляля Ахметханова",
            "10:00–18:00",
            480,
            0,
            "0%",
            "10:00–18:00 (480 мин)",
        ],
        ["183947", stamp, "Вера", "10:00–10:20", 20, 0, "0%", "10:00–10:20 (20 мин)"],
        [
            "000000",
            stamp,
            "Чужая",
            "10:00–18:00",
            480,
            0,
            "0%",
            "10:00–18:00 (480 мин)",
        ],
    ]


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


def _voice_update(duration: int = 4) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "voice": {"file_id": "voice-1", "duration": duration},
        }
    }


class _FakeFetcher:
    def fetch_voice(self, file_id: str):
        return "voice.ogg", b"OggS"


class _FakeWriter:
    def __init__(self) -> None:
        self.client = None

    def read_plans(self):
        return []

    def read_publications(self):
        return []

    def find_plan_row(self, *args, **kwargs):
        return None

    def update_plan_link(self, *args, **kwargs):
        return True


class _FakeResolver:
    def resolve(self, *args, **kwargs):
        return MediaResolution()


class _Recorder:
    def __init__(self) -> None:
        self.generator_calls: list = []

    def generator(self):
        def _call(plan_row, **kwargs):
            self.generator_calls.append(dict(plan_row))
            raise AssertionError("Генератор постов вызываться не должен")

        return _call


def _bot(
    *,
    recorder: _Recorder,
    visual_gate: bool = False,
    transcriber=None,
    story_text_factory=None,
) -> TelegramBot:
    # schedule_loader_factory не задаётся: источник — таблица расписания.
    return TelegramBot(
        writer_factory=lambda: _FakeWriter(),
        post_generator_factory=recorder.generator,
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        visual_gate=visual_gate,
        media_resolver_factory=lambda: _FakeResolver(),
        voice_fetcher_factory=lambda: _FakeFetcher() if transcriber else None,
        voice_transcriber_factory=(lambda: transcriber) if transcriber else None,
        story_text_factory=story_text_factory,
        allowed_user_ids=(USER_ID,),
    )


@pytest.fixture
def bot_env(monkeypatch):
    """Фиксирует «сегодня» бота и отключает CQG/запись черновиков."""
    calls: dict[str, list] = {"json_loader_calls": []}

    def _old_loader(day):
        calls["json_loader_calls"].append(day)
        raise AssertionError("data/free_slots/schedule.json читаться не должен")

    monkeypatch.setattr(handlers_module, "load_schedule_for_day", _old_loader)
    monkeypatch.setattr(
        handlers_module, "project_today", lambda now=None: TODAY
    )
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
    return calls


def _schedule_online(monkeypatch, data, branch="183947"):
    monkeypatch.setattr(schedule_module, "SCHEDULE_SHEET_ID", "sheet-1")
    monkeypatch.setattr(schedule_module, "load_schedule", lambda **kwargs: data)
    monkeypatch.setattr(
        schedule_module,
        "branch_for_location",
        lambda location_id, path=None: branch
        if str(location_id or "") == "TK"
        else None,
    )


def _enter_post(bot: TelegramBot) -> None:
    bot.handle(_cb("mode:post"))
    bot.handle(_cb("loc:TK"))


def _session(bot: TelegramBot):
    return bot._sessions.get(CHAT_ID)


def test_text_request_builds_post_from_schedule(bot_env, monkeypatch):
    _schedule_online(monkeypatch, _data(_rows(TOMORROW)))
    recorder = _Recorder()
    bot = _bot(recorder=recorder, visual_gate=True)
    _enter_post(bot)

    first = bot.handle(_msg("Сделай свободные окошки на завтра"))

    # Вопрос о макетах задаётся только после проверки данных расписания.
    assert VISUAL_QUESTION_TEXT in first[0].text
    assert bot_env["json_loader_calls"] == []

    second = bot.handle(_cb("visual:bank"))
    texts = "\n".join(message.text for message in second)

    assert "Черновик поста" in texts
    assert "Свободные окошки на 18.12" in texts
    # Запуск 12Б-6: якоря 11:00 / 14:30 / 18:30 — у Карины дневное время 15:00
    # (ближайшее к 14:30) вместо прежнего самого раннего дневного 12:00.
    assert "Карина: 10:00, 15:00, 18:00, 21:00" in texts
    assert "Ляля: 10:00, 13:00, 16:00" in texts
    assert "Ахметханова" not in texts
    assert "Вера" not in texts
    assert "Чужая" not in texts
    assert "000000" not in texts
    assert "По данным на 19:09" in texts
    assert "успеете" not in texts.lower()
    assert "точно свободно" not in texts.lower()
    assert "Свободные окна уточняйте у администратора" in texts
    assert bot_env["json_loader_calls"] == []
    assert recorder.generator_calls == []
    session = _session(bot)
    assert session.pending_post.format == "Свободные окошки"
    assert session.pending_post.date == TOMORROW.isoformat()
    assert session.pending_post_plan["free_slots"]


def test_voice_request_builds_post_from_schedule(bot_env, monkeypatch):
    _schedule_online(monkeypatch, _data(_rows(TOMORROW)))
    recorder = _Recorder()
    bot = _bot(
        recorder=recorder,
        transcriber=lambda audio, filename="voice.ogg": (
            "Сделай свободные окошки на завтра"
        ),
    )
    _enter_post(bot)

    messages = bot.handle(_voice_update())

    assert messages[0].text == (
        f"{VOICE_RECOGNIZED_PREFIX}Сделай свободные окошки на завтра"
    )
    texts = "\n".join(message.text for message in messages)
    assert "Черновик поста" in texts
    assert "Свободные окошки на 18.12" in texts
    assert "Карина:" in texts
    assert bot_env["json_loader_calls"] == []
    assert recorder.generator_calls == []


def test_no_rows_on_date_reports_no_data_without_visual_question(
    bot_env, monkeypatch
):
    _schedule_online(monkeypatch, _data(_rows(TOMORROW)))
    recorder = _Recorder()
    bot = _bot(recorder=recorder, visual_gate=True)
    _enter_post(bot)

    messages = bot.handle(_msg(f"Сделай свободные окошки {NO_DATA_PHRASE}"))

    assert messages[0].text == "На эту дату в расписании нет данных."
    assert all(VISUAL_QUESTION_TEXT not in message.text for message in messages)
    assert _session(bot).awaiting_visual_answer is False
    assert _session(bot).pending_post is None



def test_rows_without_windows_report_no_windows_without_visual_question(
    bot_env, monkeypatch
):
    stamp = TOMORROW.strftime("%d.%m.%Y")
    rows = [["183947", stamp, "Карина", "10:00–11:00", 0, 0, "0%", ""]]
    _schedule_online(monkeypatch, _data(rows))
    recorder = _Recorder()
    bot = _bot(recorder=recorder, visual_gate=True)
    _enter_post(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на завтра"))

    assert messages[0].text == "Свободных окон нет."
    assert all(VISUAL_QUESTION_TEXT not in message.text for message in messages)
    assert _session(bot).awaiting_visual_answer is False
    assert _session(bot).pending_post is None


def test_masters_hidden_when_disabled(bot_env, monkeypatch):
    _schedule_online(monkeypatch, _data(_rows(TOMORROW)))
    monkeypatch.setattr(slots_post, "SLOTS_POST_SHOW_MASTERS", False)
    recorder = _Recorder()
    bot = _bot(recorder=recorder)
    _enter_post(bot)

    messages = bot.handle(_msg("Сделай свободные окошки на завтра"))
    texts = "\n".join(message.text for message in messages)

    assert "Карина" not in texts
    assert "Ляля" not in texts
    assert "Ахметханова" not in texts
    assert "Свободные окна: 10:00" in texts
    assert "12:00" in texts
    assert _session(bot).pending_post.format == "Свободные окошки"


def _occupancy_report() -> OccupancyReport:
    return OccupancyReport(
        day=TODAY,
        open_time=time(9, 0),
        close_time=time(21, 0),
        masters=("Анна",),
        busy=(BusyInterval("Анна", time(9, 0), time(11, 0)),),
    )


def test_without_sheet_id_previous_source_is_used(bot_env, monkeypatch):
    monkeypatch.setattr(schedule_module, "SCHEDULE_SHEET_ID", "")
    report = _occupancy_report()
    asked: list = []

    def loader(day):
        asked.append(day)
        return (report, None)

    bot = TelegramBot(
        writer_factory=lambda: _FakeWriter(),
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        schedule_loader_factory=loader,
        allowed_user_ids=(USER_ID,),
    )
    _enter_post(bot)

    messages = bot.handle(_msg("свободные окна на сегодня"))
    texts = "\n".join(message.text for message in messages)

    assert asked == [TODAY]
    assert "Свободные окна на сегодня и завтра утром" in texts
    assert "По данным на" not in texts
    assert _session(bot).pending_post.format == "Свободные окошки"


def test_location_without_branch_previous_source_is_used(bot_env, monkeypatch):
    monkeypatch.setattr(schedule_module, "SCHEDULE_SHEET_ID", "sheet-1")
    monkeypatch.setattr(
        schedule_module, "load_schedule", lambda **kwargs: _data(_rows(TOMORROW))
    )
    monkeypatch.setattr(
        schedule_module, "branch_for_location", lambda location_id, path=None: None
    )

    # Без филиала у локации таблица не используется.
    assert slots_post.collect_schedule_slots("TK", TOMORROW) is None

    report = _occupancy_report()
    bot = TelegramBot(
        writer_factory=lambda: _FakeWriter(),
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        schedule_loader_factory=lambda day: (report, None),
        allowed_user_ids=(USER_ID,),
    )
    _enter_post(bot)

    messages = bot.handle(_msg("свободные окна на сегодня"))
    texts = "\n".join(message.text for message in messages)

    assert "Свободные окна на сегодня и завтра утром" in texts


def test_past_and_short_windows_are_hidden(monkeypatch):
    day = date(2026, 12, 18)
    # 12:00 МСК: окно 10:00–11:00 прошло, 11:45–12:10 обрезается до 12:00 и
    # становится короче 30 минут, 13:20–22:00 остаётся.
    now = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
    rows = [
        [
            "183947",
            day.strftime("%d.%m.%Y"),
            "Карина",
            "10:00–22:00",
            660,
            55,
            "8%",
            "10:00–11:00 (60 мин), 11:45–12:10 (25 мин), 13:20–22:00 (520 мин)",
        ]
    ]
    _schedule_online(monkeypatch, _data(rows, fetched_at=now))

    slots = slots_post.collect_schedule_slots("TK", day, now=now)

    assert slots is not None
    labels = [window.label() for item in slots.visible for window in item.windows]
    assert labels == ["13:20–22:00"]
    text = slots_post.build_schedule_slots_text(slots, facts=facts_tk())
    assert "10:00–11:00" not in text
    assert "11:45" not in text
    # Показываются времена начала записи, а не интервалы до 22:00.
    assert "13:20" in text
    assert "16:20" in text
    assert "19:20" in text
    assert "22:00" not in text.split("Часы работы")[0]
    assert "По данным на 12:00" in text
    assert len(text) >= 200


def test_text_has_no_guarantees_and_keeps_cta(monkeypatch):
    _schedule_online(monkeypatch, _data(_rows(TOMORROW)))

    slots = slots_post.collect_schedule_slots("TK", TOMORROW)

    assert slots is not None
    text = slots_post.build_schedule_slots_text(slots, facts=facts_tk())
    lowered = text.lower()
    for marker in ("успеет", "успей", "точно свободно", "гарантир", "лучший"):
        assert marker not in lowered
    assert text.startswith("Свободные окошки на 18.12.")
    assert "Свободные окна уточняйте у администратора" in text
    assert "Ахметханова" not in text


def test_story_fields_are_built_from_windows(monkeypatch):
    day = TOMORROW
    _schedule_online(monkeypatch, _data(_rows(day)))

    slots = slots_post.collect_schedule_slots("TK", day)
    story = slots_post.build_schedule_slots_story(slots, today=day, caption="Текст")

    assert story.title == "Свободные окошки"
    assert story.offer.startswith("Сегодня: ближайшие окна")
    assert len(story.title) <= STORY_TITLE_LIMIT
    assert len(story.offer) <= STORY_OFFER_LIMIT
    assert len(story.cta) <= STORY_CTA_LIMIT
    assert story.cta
    assert story.caption == "Текст"


def test_story_fields_for_tomorrow_and_limits(monkeypatch):
    _schedule_online(monkeypatch, _data(_rows(TOMORROW)))

    slots = slots_post.collect_schedule_slots("TK", TOMORROW)
    story = slots_post.build_schedule_slots_story(slots, today=TODAY)

    assert story.offer.startswith("Завтра: ближайшие окна")
    assert len(story.offer) <= STORY_OFFER_LIMIT


def test_bot_keeps_story_fields_from_windows(bot_env, monkeypatch):
    _schedule_online(monkeypatch, _data(_rows(TOMORROW)))

    def _forbidden_story(draft):
        raise AssertionError("Текст сторис не должен генерироваться моделью")

    recorder = _Recorder()
    bot = _bot(recorder=recorder, story_text_factory=_forbidden_story)
    _enter_post(bot)

    bot.handle(_msg("Сделай сторис свободные окошки на завтра"))
    session = _session(bot)

    assert session.post_format == "story"
    story = bot._ensure_story(session, session.pending_post)
    assert story.title == "Свободные окошки"
    assert story.offer.startswith("Завтра: ближайшие окна")
    assert story.caption


def test_schedule_post_passes_quality_gate(monkeypatch):
    day = date(2026, 12, 18)
    now = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
    _schedule_online(monkeypatch, _data(_rows(day), fetched_at=now))

    slots = slots_post.collect_schedule_slots("TK", day, now=now)
    draft = slots_post.build_schedule_slots_draft(
        "TK", today=day, slots=slots, facts=facts_tk()
    )
    row = slots_post.build_schedule_slots_plan_row("TK", today=day, slots=slots)

    report = validate_post_draft(
        draft,
        plan_row=row,
        facts=facts_tk(),
        today=day,
        with_judge=False,
    )

    assert report.decision == "approve", [
        f"{issue.code}: {issue.message}" for issue in report.issues
    ]
    hours_claims = [
        claim for claim in report.claim_checks if claim.claim_type == "hours"
    ]
    assert hours_claims
    assert all(claim.confirmed for claim in hours_claims)



def test_no_more_than_five_windows_per_master():
    windows = tuple(
        schedule_module.FreeWindow(600 + index * 60, 660 + index * 60)
        for index in range(6)
    )
    masters = (
        schedule_module.MasterWindows(master="Карина Петрова", windows=windows),
    )
    slots = slots_post.ScheduleSlots(
        day=TOMORROW, masters=masters, fetched_at=FETCHED_AT
    )

    block = slots_post.windows_block(slots)
    lines = block.splitlines()

    assert lines[0] == "Сегодня, 18 декабря:"
    assert lines[1].startswith("Карина: ")
    assert "Петрова" not in block
    # Интервалов и «и другие» в новом формате нет; вариантов не больше лимита.
    assert "–" not in block and "и другие" not in block
    starts = lines[1].split(": ", 1)[1].split(", ")
    assert len(starts) == slots_post.display.MAX_WINDOWS
    assert all(len(value) == 5 and value[2] == ":" for value in starts)


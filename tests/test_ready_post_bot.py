"""Режим «Готовый пост»: план или идея через единый генератор."""

from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from quality_fixtures import facts_tk, valid_post_tk

from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content.drafts import POST_SOURCE_MODE_IDEA
from rag_assistant.content.post_source import project_today

CHAT_ID = 100
USER_ID = 1


def _message(text: str) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "text": text,
        }
    }


def _callback(data: str) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _row(
    date_value: str,
    *,
    plan_id: str = "plan-1",
    status: str = "draft",
    topic: str = "Тема плана",
) -> dict:
    return {
        "plan_id": plan_id,
        "location_id": "TK",
        "period_start": date_value,
        "period_end": date_value,
        "date": date_value,
        "day_of_week": "Понедельник",
        "format": "Пост",
        "topic": topic,
        "idea": "Идея",
        "free_slots": "",
        "status": status,
        "publication_id": "",
        "notes": "",
    }


class FakeWriter:
    def __init__(self, rows=None) -> None:
        self.rows = [dict(row) for row in (rows or [])]
        self.client = None
        self.link_calls = []

    def read_plans(self):
        return [dict(row) for row in self.rows]

    def read_publications(self):
        return []

    def find_plan_row(self, plan_id, date="", topic=""):
        for row in self.rows:
            if row.get("plan_id") == plan_id:
                return dict(row)
        return None

    def update_plan_link(self, *args, **kwargs):
        self.link_calls.append((args, kwargs))
        return True

    def append_publication(self, record):
        return SimpleNamespace(created=(record["publication_id"],))


class RecordingGenerator:
    def __init__(self) -> None:
        self.calls = []

    def __call__(self, plan_row, **kwargs):
        self.calls.append((dict(plan_row), dict(kwargs)))
        notes = ""
        if kwargs.get("catalog_miss"):
            notes = "! В каталоге не найдено позиции из идеи"
        return valid_post_tk(
            plan_id=plan_row.get("plan_id", ""),
            date=plan_row.get("date", ""),
            location_id=plan_row.get("location_id", "TK"),
            topic=plan_row.get("topic", "Тема"),
            title=plan_row.get("topic", "Тема"),
            notes=notes,
        )


class RecordingValidate:
    def __init__(self) -> None:
        self.calls = []

    def __call__(self, draft, **kwargs):
        self.calls.append((draft, dict(kwargs)))
        return _report()


def _report(decision: str = "approve"):
    return SimpleNamespace(decision=decision, score=95.0, issues=[])


def _bot(rows):
    writer = FakeWriter(rows)
    generator = RecordingGenerator()
    validate = RecordingValidate()
    bot = TelegramBot(
        writer_factory=lambda: writer,
        post_generator_factory=lambda: generator,
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        allowed_user_ids=(USER_ID,),
    )
    return bot, writer, generator, validate


def _env(validate):
    stack = ExitStack()
    stack.enter_context(
        patch("rag_assistant.bot.handlers.validate_post_draft", validate)
    )
    stack.enter_context(
        patch(
            "rag_assistant.bot.handlers.save_validation_report",
            return_value="report.json",
        )
    )
    stack.enter_context(
        patch(
            "rag_assistant.bot.handlers.assess_request_coverage",
            return_value=SimpleNamespace(covered=True),
        )
    )
    stack.enter_context(
        patch("rag_assistant.bot.handlers.foreign_niche_markers", return_value=())
    )
    return stack


def _open(bot) -> None:
    bot.handle(_callback("mode:post"))
    bot.handle(_callback("loc:TK"))


def test_plan_date_uses_sheet_row_and_structured_preview():
    tomorrow = project_today() + timedelta(days=1)
    bot, _writer, generator, validate = _bot([_row(tomorrow.isoformat())])

    with _env(validate):
        _open(bot)
        messages = bot.handle(_message("на завтра"))

    assert len(generator.calls) == 1
    plan_row, kwargs = generator.calls[0]
    assert plan_row["plan_id"] == "plan-1"
    assert kwargs["catalog_miss"] is False
    text = messages[0].text
    assert "Черновик поста" in text
    assert "Дата: " in text and tomorrow.isoformat() in text
    assert "CTA:" in text
    assert "Статус:" in text
    assert "CQG: approve" in text
    assert validate.calls[0][1]["no_claims_as_warning"] is False


def test_missing_row_suggests_idea_or_plan():
    bot, _writer, generator, validate = _bot([])

    with _env(validate):
        _open(bot)
        messages = bot.handle(_message("на завтра"))

    assert generator.calls == []
    assert "строки плана нет" in messages[0].text
    assert "mode:plan" in str(messages[0].reply_markup)


def test_multiple_rows_offer_choice_and_callback_works():
    tomorrow = project_today() + timedelta(days=1)
    rows = [
        _row(tomorrow.isoformat(), plan_id="plan-1", topic="Первая"),
        _row(tomorrow.isoformat(), plan_id="plan-2", topic="Вторая"),
    ]
    bot, _writer, generator, validate = _bot(rows)

    with _env(validate):
        _open(bot)
        messages = bot.handle(_message("на завтра"))
        assert generator.calls == []
        assert "несколько строк" in messages[0].text
        assert "gp:plan-1" in str(messages[0].reply_markup)

        chosen = bot.handle(_callback("gp:plan-1"))

    assert len(generator.calls) == 1
    assert generator.calls[0][0]["plan_id"] == "plan-1"
    assert "Черновик поста" in chosen[0].text


def test_approved_row_is_not_regenerated():
    tomorrow = project_today() + timedelta(days=1)
    bot, _writer, generator, validate = _bot(
        [_row(tomorrow.isoformat(), status="approved")]
    )

    with _env(validate):
        _open(bot)
        messages = bot.handle(_message("на завтра"))

    assert generator.calls == []
    assert "уже утверждён" in messages[0].text


def test_pub_id_is_rejected_with_hint():
    bot, _writer, generator, validate = _bot([])

    with _env(validate):
        _open(bot)
        messages = bot.handle(_message("pub-123"))

    assert generator.calls == []
    assert "pub-…" in messages[0].text


def test_idea_without_catalog_uses_synthetic_row_and_warning():
    bot, _writer, generator, validate = _bot([])

    with _env(validate):
        with patch(
            "rag_assistant.bot.handlers.assess_request_coverage",
            return_value=SimpleNamespace(covered=False),
        ):
            _open(bot)
            messages = bot.handle(_message("пост про креветки"))

    assert len(generator.calls) == 1
    plan_row, kwargs = generator.calls[0]
    assert plan_row["plan_id"] == ""
    assert plan_row["date"] == project_today().isoformat()
    assert plan_row["topic"] == "пост про креветки"
    assert kwargs["catalog_miss"] is True
    assert validate.calls[0][1]["no_claims_as_warning"] is True
    session = bot._sessions.get(CHAT_ID)
    assert session.pending_post.source_mode == POST_SOURCE_MODE_IDEA
    assert "Рекомендации:" not in messages[0].text
    assert "Что проверить:" in messages[0].text
    assert "каталоге не найдено" in messages[0].text


def _bot_with_notes(notes: str, rows=None):
    """Бот, у которого генератор возвращает заданные notes."""

    def generate(plan_row, **kwargs):
        return valid_post_tk(
            plan_id=plan_row.get("plan_id", ""),
            date=plan_row.get("date", ""),
            location_id=plan_row.get("location_id", "TK"),
            topic=plan_row.get("topic", "Тема"),
            title=plan_row.get("topic", "Тема"),
            notes=notes,
        )

    writer = FakeWriter(rows)
    validate = RecordingValidate()
    bot = TelegramBot(
        writer_factory=lambda: writer,
        post_generator_factory=lambda: generate,
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        allowed_user_ids=(USER_ID,),
    )
    return bot, writer, validate


def test_preview_shows_only_technical_warnings():
    tomorrow = project_today() + timedelta(days=1)
    bot, _writer, validate = _bot_with_notes(
        "Модель советует уточнить ассортимент\n"
        "! Тема требует подтверждения поставки",
        rows=[_row(tomorrow.isoformat())],
    )

    with _env(validate):
        _open(bot)
        messages = bot.handle(_message("на завтра"))

    text = messages[0].text
    assert "Что проверить:" in text
    assert "Тема требует подтверждения поставки" in text
    assert "Модель советует" not in text
    assert "Рекомендации:" not in text


def test_stock_phrase_after_preview_is_declined_without_regeneration():
    tomorrow = project_today() + timedelta(days=1)
    bot, _writer, validate = _bot_with_notes(
        "", rows=[_row(tomorrow.isoformat())]
    )

    with _env(validate):
        _open(bot)
        preview = bot.handle(_message("на завтра"))
        assert "Черновик поста" in preview[0].text
        answer = bot.handle(_message("все товары в наличии"))

    assert "Не могу подтвердить наличие" in answer[0].text
    assert "post:" in str(answer[0].reply_markup)
    session = bot._sessions.get(CHAT_ID)
    assert session.pending_post is not None
    assert session.awaiting_post_confirmation is True


def test_confirm_word_after_preview_approves_post():
    tomorrow = project_today() + timedelta(days=1)
    bot, _writer, validate = _bot_with_notes(
        "", rows=[_row(tomorrow.isoformat())]
    )

    with _env(validate), patch(
        "rag_assistant.bot.handlers.approve_post",
        return_value={"publication_id": "pub-test"},
    ) as approve:
        _open(bot)
        bot.handle(_message("на завтра"))
        messages = bot.handle(_message("утверждаю"))

    assert approve.call_count == 1
    assert "Пост утверждён" in messages[0].text



def test_foreign_niche_requires_confirmation():
    bot, _writer, generator, validate = _bot([])

    with _env(validate):
        with patch(
            "rag_assistant.bot.handlers.foreign_niche_markers",
            return_value=("уход",),
        ):
            _open(bot)
            warning = bot.handle(_message("пост про уход для рук"))
            assert generator.calls == []
            assert "другую нишу" in warning[0].text

            confirmed = bot.handle(_message("подтверждаю"))

    assert len(generator.calls) == 1
    assert generator.calls[0][0]["topic"] == "пост про уход для рук"
    assert "Черновик поста" in confirmed[0].text


def test_empty_input_takes_today_plan():
    today = project_today()
    bot, _writer, generator, validate = _bot([_row(today.isoformat())])

    with _env(validate):
        _open(bot)
        messages = bot.handle(_message(""))

    assert len(generator.calls) == 1
    assert generator.calls[0][0]["date"] == today.isoformat()
    assert "Черновик поста" in messages[0].text


def test_next_post_skips_approved():
    today = project_today()
    rows = [
        _row(today.isoformat(), plan_id="approved", status="approved"),
        _row((today + timedelta(days=1)).isoformat(), plan_id="next"),
    ]
    bot, _writer, generator, validate = _bot(rows)

    with _env(validate):
        _open(bot)
        bot.handle(_message("следующий пост"))

    assert len(generator.calls) == 1
    assert generator.calls[0][0]["plan_id"] == "next"


def test_approve_idea_without_plan_id_does_not_link_plan():
    from rag_assistant.content.sheet_writer import approve_post

    writer = FakeWriter([])
    draft = valid_post_tk(plan_id="")
    with patch(
        "rag_assistant.content.sheet_writer.validate_post_draft",
        return_value=_report(),
    ), patch(
        "rag_assistant.content.sheet_writer.save_validation_report",
        return_value=Path("report.json"),
    ), patch(
        "rag_assistant.content.sheet_writer.format_validation_summary",
        return_value="CQG: approve",
    ):
        record = approve_post(
            draft,
            writer,
            facts=facts_tk(),
            plan_row=None,
            today=date(2026, 12, 10),
        )

    assert record["publication_id"]
    assert writer.link_calls == []

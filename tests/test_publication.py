"""Тесты запуска 7: закрытый доступ к боту и публикация утверждённых постов.

Все настройки задаются через monkeypatch (изоляция от .env), реальных
запросов в Telegram и к модели нет: клиент Telegram и ассистент подменяются.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from quality_fixtures import facts_tk, plan_row, valid_post_tk, PLAN_TK
from unittest.mock import patch

from rag_assistant.bot import app as app_module
from rag_assistant.bot.access import (
    AccessGuard,
    parse_allowed_user_ids,
    startup_messages,
    update_kind,
    update_sender_id,
)
from rag_assistant.bot.client import TelegramError
from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content import publication as pub
from rag_assistant.content.contacts import Contacts, visible_length
from rag_assistant.content.drafts import (
    POST_STATUS_APPROVED,
    POST_STATUS_DRAFT,
    PostDraft,
)
from rag_assistant.content.publication_registry import (
    PUBLICATION_STATUS_PARTIAL,
    PUBLICATION_STATUS_PUBLISHED,
    PublicationRegistry,
)

CHAT_ID = 100
USER_ID = 1
SECRET_TEXT = "СЕКРЕТНЫЙ ТЕКСТ ЧУЖОГО СООБЩЕНИЯ"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Изоляция от .env: доступ и публикация — только через monkeypatch."""
    monkeypatch.setattr(app_module, "ALLOWED_TELEGRAM_USER_IDS", "")
    monkeypatch.delenv("ALLOWED_TELEGRAM_USER_IDS", raising=False)
    monkeypatch.delenv("PUBLISH_DRY_RUN", raising=False)


def _msg(text: str, user_id: int = USER_ID, *, voice: bool = False) -> dict:
    message: dict = {
        "chat": {"id": CHAT_ID},
        "from": {"id": user_id},
    }
    if voice:
        message["voice"] = {"file_id": "voice-1"}
    else:
        message["text"] = text
    return {"update_id": 1, "message": message}


def _cb(data: str, user_id: int = USER_ID, callback_id: str = "cb-1") -> dict:
    return {
        "update_id": 2,
        "callback_query": {
            "id": callback_id,
            "from": {"id": user_id},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        },
    }


class RunClient:
    """Клиент Telegram для транспортного слоя: без сети и без модели."""

    def __init__(self, updates: list[dict]) -> None:
        self._updates = list(updates)
        self.sent: list[tuple[int, str]] = []
        self.answered: list[str] = []
        self.polls = 0

    def get_updates(self, offset=None, *, poll_timeout=25):
        self.polls += 1
        if self.polls == 1:
            return list(self._updates)
        raise KeyboardInterrupt

    def send_message(self, chat_id, text, *, reply_markup=None, entities=None):
        self.sent.append((chat_id, text))

    def send_photo(
        self, chat_id, photo_path, *, caption=None, caption_entities=None, reply_markup=None
    ):
        self.sent.append((chat_id, caption or ""))

    def answer_callback_query(self, callback_id: str) -> None:
        self.answered.append(callback_id)


class RecorderBot:
    """Подменяет TelegramBot: фиксирует, какие апдейты дошли до handle."""

    instances: list["RecorderBot"] = []

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.handled: list[dict] = []
        RecorderBot.instances.append(self)

    def handle(self, update: dict):
        self.handled.append(update)
        return []


class FakeAssistant:
    """Заглушка ассистента: отмечает любые обращения к модели."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def plan(self, location_id, start=None, days=7, **kwargs):
        self.calls.append(("plan", location_id))
        raise AssertionError("Модель не должна вызываться")

    def quick(self, location_id, request):
        self.calls.append(("quick", location_id))
        raise AssertionError("Модель не должна вызываться")

    def draft(self, location_id, idea, count=3):
        self.calls.append(("draft", location_id))
        raise AssertionError("Модель не должна вызываться")

    def post(self, location_id, text, visual_description=""):
        self.calls.append(("post", location_id))
        raise AssertionError("Модель не должна вызываться")


class ScriptedClient:
    """Клиент Telegram для публикации: записывает отправку и умеет падать."""

    def __init__(self, errors: dict[str, list] | None = None) -> None:
        self.errors = {key: list(value) for key, value in (errors or {}).items()}
        self.sent: list[tuple[str, object, dict]] = []

    def _maybe_fail(self, kind: str) -> None:
        queue = self.errors.get(kind) or []
        if not queue:
            return
        error = queue.pop(0)
        self.errors[kind] = queue
        if error is not None:
            raise error

    def send_message(self, chat_id, text, *, entities=None, reply_markup=None):
        self._maybe_fail("message")
        self.sent.append(
            ("message", chat_id, {"text": text, "entities": tuple(entities or ())})
        )
        return {"ok": True, "result": {"message_id": 7000 + len(self.sent)}}

    def send_photo(
        self, chat_id, photo_path, *, caption=None, caption_entities=None, reply_markup=None
    ):
        self._maybe_fail("photo")
        self.sent.append(
            (
                "photo",
                chat_id,
                {
                    "path": str(photo_path),
                    "caption": caption or "",
                    "caption_entities": tuple(caption_entities or ()),
                },
            )
        )
        return {"ok": True, "result": {"message_id": 8000 + len(self.sent)}}

    def message_texts(self) -> list[str]:
        return [payload["text"] for kind, _, payload in self.sent if kind == "message"]

    def photos(self) -> list[tuple]:
        return [entry for entry in self.sent if entry[0] == "photo"]

    def messages(self) -> list[tuple]:
        return [entry for entry in self.sent if entry[0] == "message"]


def _report(decision: str = "approve", issues=()):
    issues = list(issues)
    return SimpleNamespace(
        decision=decision,
        score=95.0,
        issues=issues,
        errors=lambda: [i for i in issues if getattr(i, "severity", "") == "error"],
        warnings=lambda: [i for i in issues if getattr(i, "severity", "") == "warning"],
    )


def _issue(severity: str, message: str):
    return SimpleNamespace(severity=severity, message=message)


def _channels() -> dict[str, pub.Channel]:
    return {
        "TK_BB": pub.Channel("TK_BB", "-100111"),
        "TK_BL": pub.Channel("TK_BL", "-100222"),
        "ZH_L": pub.Channel("ZH_L", "@zh_lukyanovo"),
    }


def _draft(**overrides) -> PostDraft:
    values = {"status": POST_STATUS_APPROVED}
    values.update(overrides)
    return valid_post_tk(**values)


def _write_draft(directory: Path, draft: PostDraft) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{draft.publication_id}.json"
    path.write_text(
        json.dumps(
            {
                "publication_id": draft.publication_id,
                "status": POST_STATUS_APPROVED,
                "text": draft.text,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _keyboard_data(markup: dict | None) -> list[str]:
    if not isinstance(markup, dict):
        return []
    return [
        str(button.get("callback_data", ""))
        for row in markup.get("inline_keyboard", [])
        for button in row
    ]


def _bot_with_approved(
    tmp_path: Path,
    *,
    draft: PostDraft | None = None,
    report=None,
    channels: dict | None = None,
    client=None,
    dry_run: bool = False,
    contacts: Contacts | None = None,
) -> tuple[TelegramBot, object, PostDraft]:
    approved = draft if draft is not None else _draft()
    bot = TelegramBot(
        publication_channels=channels if channels is not None else _channels(),
        publish_client=client,
        publish_dry_run=dry_run,
        publication_registry=PublicationRegistry(tmp_path / "registry.json"),
        post_drafts_dir=tmp_path / "drafts",
    )
    session = bot._sessions.get(CHAT_ID)
    session.last_approved = {
        "publication_id": approved.publication_id,
        "location_id": approved.location_id,
        "approved_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "draft": approved,
        "report": report if report is not None else _report(),
        "contacts": contacts,
    }
    return bot, session, approved



# --- ЧАСТЬ А. Доступ к боту (закрыт по умолчанию) -------------------------


def test_empty_allowed_ids_is_silent_for_messages_voice_commands_callbacks(
    monkeypatch, capsys
):
    RecorderBot.instances = []
    monkeypatch.setattr(app_module, "TelegramBot", RecorderBot)
    updates = [
        _msg("Привет"),
        _msg("", voice=True),
        _msg("/start"),
        _cb("post:approve", user_id=5, callback_id="cb-foreign"),
    ]
    client = RunClient(updates)

    app_module.run_bot(client=client, poll_timeout=1)

    assert client.sent == []
    assert RecorderBot.instances, "бот должен быть создан штатным путём"
    assert RecorderBot.instances[0].handled == []
    assert RecorderBot.instances[0].kwargs["allowed_user_ids"] == ()
    # На callback — только пустой answerCallbackQuery, без текста.
    assert client.answered == ["cb-foreign"]
    output = capsys.readouterr().out
    assert "не отвечает никому" in output
    assert "разрешённых id — 0" in output
    assert "Доступ ограничен" not in output


def test_allowed_list_answers_only_listed_ids(monkeypatch):
    assistant = FakeAssistant()
    bot = TelegramBot(assistant, allowed_user_ids=(USER_ID,))
    updates = [
        _msg("/start", user_id=USER_ID),
        _msg(SECRET_TEXT, user_id=77),
        _msg("", user_id=77, voice=True),
        _cb("menu", user_id=77, callback_id="cb-77"),
    ]
    client = RunClient(updates)

    app_module.run_bot(
        client=client,
        bot=bot,
        poll_timeout=1,
        allowed_user_ids=str(USER_ID),
        enforce_access=True,
    )

    assert len(client.sent) == 1
    assert client.sent[0][0] == CHAT_ID
    assert "Доступ ограничен" not in client.sent[0][1]
    assert assistant.calls == []
    # Чужой callback получил пустой ответ, чужой текст — молчание.
    assert client.answered == ["cb-77"]


def test_invalid_allowed_values_are_ignored_and_mixed_list_works(
    monkeypatch, capsys
):
    ids, warnings = parse_allowed_user_ids("1, abc, ,5,1")
    assert ids == (1, 5)
    assert len(warnings) == 2
    assert any("пустой элемент" in item for item in warnings)
    assert any("не является числовым" in item for item in warnings)
    assert parse_allowed_user_ids("abc, ,  ") [0] == ()
    assert parse_allowed_user_ids("") [0] == ()
    assert "не отвечает никому" in startup_messages(())[0]
    assert "разрешённых id — 2" in startup_messages((1, 5))[0]

    RecorderBot.instances = []
    monkeypatch.setattr(app_module, "TelegramBot", RecorderBot)
    updates = [
        _msg("привет", user_id=1),
        _msg("чужое", user_id=9),
        _cb("menu", user_id=5, callback_id="cb-5"),
    ]
    client = RunClient(updates)
    app_module.run_bot(client=client, poll_timeout=1, allowed_user_ids="1, abc, ,5")
    recorded = RecorderBot.instances[0]
    assert recorded.kwargs["allowed_user_ids"] == (1, 5)
    handled = [
        update["message"]["from"]["id"] for update in recorded.handled if "message" in update
    ]
    assert handled == [1]
    assert client.answered == ["cb-5"]
    output = capsys.readouterr().out
    assert "не является числовым" in output
    assert "пустой элемент" in output

    # Если валидных id не осталось — как пустой список: молчим всем.
    RecorderBot.instances = []
    only_invalid = RunClient([_msg("привет", user_id=1)])
    app_module.run_bot(client=only_invalid, poll_timeout=1, allowed_user_ids="abc, ")
    assert RecorderBot.instances[0].handled == []
    assert only_invalid.sent == []


def test_foreign_update_log_contains_only_id_and_kind(caplog):
    now = {"value": 1000.0}
    guard = AccessGuard(allowed_ids=(USER_ID,), clock=lambda: now["value"])
    foreign = _msg(SECRET_TEXT, user_id=9)
    voice = _msg("", user_id=9, voice=True)
    callback = _cb("menu", user_id=42)

    assert update_sender_id(foreign) == 9
    assert update_kind(foreign) == "message"
    assert update_kind(callback) == "callback_query"
    assert guard.allows(foreign) is False
    assert guard.allows(_msg("x", user_id=USER_ID)) is True
    assert AccessGuard(allowed_ids=()).allows(_msg("x", user_id=USER_ID)) is False

    with caplog.at_level(logging.WARNING):
        guard.log_denied(foreign)
        now["value"] += 30.0
        guard.log_denied(voice)
        now["value"] += 31.0
        guard.log_denied(voice)
        guard.log_denied(callback)

    text = caplog.text
    assert SECRET_TEXT not in text
    lines = [record.getMessage() for record in caplog.records]
    id9 = [line for line in lines if "id=9" in line]
    assert len(id9) == 2, "не чаще одной записи в минуту на один id"
    assert all("тип=message" in line for line in id9)
    assert any("id=42" in line and "тип=callback_query" in line for line in lines)



# --- ЧАСТЬ Б. Публикация ---------------------------------------------------

CONTACT_LINES = (
    "📍 Москва, ул. Менжинского, 27\n"
    "📞 +7 (985) 333-08-69\n"
    "Telegram: @tochka\n"
    "Запишись: https://n1411846.yclients.com/company/12345/personal"
)
BOOKING_URL = "https://n1411846.yclients.com/company/12345/personal"


def _long_body(paragraphs: int = 14) -> str:
    return "\n\n".join(
        f"Абзац {index}. "
        + "Зимой волосы требуют бережного ухода и внимания мастера. " * 6
        for index in range(paragraphs)
    )


def _publish(draft, client, tmp_path, **kwargs):
    registry = kwargs.pop("registry", None) or PublicationRegistry(
        tmp_path / "registry.json"
    )
    return pub.publish_draft(
        draft,
        report=kwargs.pop("report", _report()),
        channels=kwargs.pop("channels", _channels()),
        client=client,
        dry_run=kwargs.pop("dry_run", False),
        registry=registry,
        drafts_dir=kwargs.pop("drafts_dir", tmp_path / "drafts"),
        **kwargs,
    )


def test_unapproved_draft_is_blocked_even_on_direct_call(tmp_path):
    client = ScriptedClient()
    draft = valid_post_tk()
    assert draft.status == POST_STATUS_DRAFT

    with pytest.raises(pub.PublicationNotAllowed) as error:
        _publish(draft, client, tmp_path)

    assert "не утверждён" in str(error.value)
    assert client.sent == []


def test_cqg_decision_and_errors_block_publication(tmp_path):
    draft = _draft()
    reports = [
        _report("needs_revision"),
        _report("rejected"),
        _report("approve", [_issue("error", "Алкоголь в публичном тексте")]),
    ]
    for report in reports:
        client = ScriptedClient()
        with pytest.raises(pub.PublicationNotAllowed):
            _publish(draft, client, tmp_path, report=report)
        assert client.sent == []
    # Warning допускается и показывается в предпросмотре.
    client = ScriptedClient()
    warning_report = _report("approve", [_issue("warning", "Дата поста в прошлом")])
    outcome = _publish(draft, client, tmp_path, report=warning_report)
    assert outcome.status == "published"
    assert len(client.sent) == 1


def test_channel_chosen_by_draft_location_and_not_mixed(tmp_path):
    client = ScriptedClient()
    draft = _draft(location_id="TK_BL")

    outcome = _publish(draft, client, tmp_path)

    assert [chat for _, chat, _ in client.sent] == [-100222]
    assert outcome.record.chat_id_masked == "***222"
    assert outcome.record.location_id == "TK_BL"

    # У локации без канала публикации нет, понятное сообщение.
    channels = {"TK_BB": pub.Channel("TK_BB", "-100111")}
    other = ScriptedClient()
    with pytest.raises(pub.PublicationNotAllowed) as error:
        _publish(draft, other, tmp_path, channels=channels)
    assert "канал не настроен" in str(error.value)
    assert other.sent == []


def test_contacts_and_brand_must_match_location(tmp_path):
    draft = _draft(location_id="TK_BB")
    foreign_contacts = Contacts(
        location_id="TK_BL",
        name="Точка Красоты Беляево",
        phone="+7 (916) 791-25-09",
    )
    client = ScriptedClient()
    with pytest.raises(pub.PublicationNotAllowed):
        _publish(draft, client, tmp_path, contacts=foreign_contacts)
    assert client.sent == []

    # Контакт другой локации в самом тексте — тоже блокировка.
    wrong_text = _draft(
        location_id="TK_BB",
        text=f"Зимний уход за волосами.\n\n📞 +7 (916) 791-25-09\n\n18+",
    )
    own_contacts = Contacts(
        location_id="TK_BB",
        name="Точка Красоты Бабушкинская",
        phone="+7 (985) 333-08-69",
        telegram="@tochka",
        booking_url=BOOKING_URL,
    )
    with pytest.raises(pub.PublicationNotAllowed):
        _publish(wrong_text, client, tmp_path, contacts=own_contacts)
    assert client.sent == []

    # Согласованные контакты своей локации не мешают публикации.
    right_text = _draft(
        location_id="TK_BB",
        text=f"Зимний уход за волосами.\n\n{CONTACT_LINES}\n\n18+",
    )
    outcome = _publish(right_text, client, tmp_path, contacts=own_contacts)
    assert outcome.status == "published"
    assert client.sent[0][1] == -100111



def test_long_text_split_keeps_contacts_block_whole(tmp_path):
    text = f"{_long_body(14)}\n\n{CONTACT_LINES}\n\n#УходЗаВолосами #Москва\n\n18+"
    draft = _draft(text=text)
    client = ScriptedClient()

    outcome = _publish(draft, client, tmp_path)

    assert outcome.status == "published"
    messages = client.messages()
    assert len(messages) >= 2
    for _, chat, payload in messages:
        assert chat == -100111
        assert visible_length(payload["text"]) <= pub.MESSAGE_LIMIT
    # Блок контактов не обрезан и не разорван между сообщениями.
    with_contacts = [
        payload for _, _, payload in messages if "📍 Москва" in payload["text"]
    ]
    assert len(with_contacts) == 1
    block = with_contacts[0]["text"]
    assert "📞 +7 (985) 333-08-69" in block
    assert "Telegram: @tochka" in block
    assert "Запишись" in block
    assert BOOKING_URL not in block  # ссылка ушла сущностью text_link
    assert any(
        entity.get("type") == "text_link" and entity.get("url") == BOOKING_URL
        for entity in with_contacts[0]["entities"]
    )
    # Пометка 18+ остаётся последней строкой последнего сообщения.
    assert messages[-1][2]["text"].splitlines()[-1].strip() == "18+"


def test_photo_post_caption_limit_and_branded_copy(tmp_path):
    source_dir = tmp_path / "images"
    source_dir.mkdir()
    original = source_dir / "post.png"
    original.write_bytes(b"original-bytes")
    branded = source_dir / "post-brand-v1.png"
    branded.write_bytes(b"branded-bytes")

    text = f"{_long_body(5)}\n\n{CONTACT_LINES}\n\n#УходЗаВолосами\n\n18+"
    draft = _draft(
        text=text,
        visual_paths=(str(original), str(branded)),
    )
    client = ScriptedClient()

    outcome = _publish(draft, client, tmp_path)

    assert outcome.status == "published"
    photos = client.photos()
    assert len(photos) == 1
    _, chat, payload = photos[0]
    assert chat == -100111
    assert payload["path"] == str(branded)
    assert visible_length(payload["caption"]) <= pub.CAPTION_LIMIT
    assert original.read_bytes() == b"original-bytes"
    # Продолжение ушло отдельными сообщениями не длиннее 4096.
    messages = client.messages()
    assert messages
    for _, _, message in messages:
        assert visible_length(message["text"]) <= pub.MESSAGE_LIMIT
    # Блок контактов целиком в одном из сообщений продолжения.
    texts = [payload["caption"] for _, _, payload in photos] + [
        payload["text"] for _, _, payload in messages
    ]
    contact_chunks = [item for item in texts if "📍 Москва" in item]
    assert len(contact_chunks) == 1
    assert "📞 +7 (985) 333-08-69" in contact_chunks[0]
    assert "Запишись" in contact_chunks[0]
    assert texts[-1].splitlines()[-1].strip() == "18+"


def test_age_marker_moves_to_last_line_when_hashtags_after(tmp_path):
    draft = _draft(text="Зимний уход за волосами.\n\n18+\n\n#УходЗаВолосами #Москва")
    client = ScriptedClient()

    outcome = _publish(draft, client, tmp_path)

    assert outcome.status == "published"
    sent_text = client.message_texts()[-1]
    assert sent_text.splitlines()[-1].strip() == "18+"
    assert "#УходЗаВолосами" in sent_text


def test_unbranded_image_uses_branded_copy_when_present(tmp_path):
    source_dir = tmp_path / "images"
    source_dir.mkdir()
    plain = source_dir / "photo.png"
    plain.write_bytes(b"plain")
    branded = source_dir / "Точка Красоты-логотип-brand-v2.png"
    branded.write_bytes(b"branded")
    draft = _draft(visual_paths=(str(plain), str(branded)))
    client = ScriptedClient()

    _publish(draft, client, tmp_path)

    assert client.photos()[0][2]["path"] == str(branded)



def test_second_publication_blocked_and_record_saved(tmp_path):
    draft = _draft(
        text="Зимний уход за волосами.\n\n#УходЗаВолосами\n\n18+",
        location_id="TK_BB",
    )
    drafts_dir = tmp_path / "drafts"
    _write_draft(drafts_dir, draft)
    channels = {"TK_BB": pub.Channel("TK_BB", "@tk_babushkinskaya")}
    registry = PublicationRegistry(tmp_path / "registry.json")
    client = ScriptedClient()

    outcome = _publish(
        draft,
        client,
        tmp_path,
        channels=channels,
        registry=registry,
        drafts_dir=drafts_dir,
    )

    record = registry.get(draft.publication_id)
    assert outcome.status == "published"
    assert registry.is_published(draft.publication_id) is True
    assert record.status == PUBLICATION_STATUS_PUBLISHED
    assert record.message_ids and record.message_ids[0] > 0
    assert record.post_url == (
        f"https://t.me/tk_babushkinskaya/{record.message_ids[0]}"
    )
    assert "Ссылка:" in outcome.text
    assert "+03:00" in record.published_at  # дата-время по Москве
    draft_payload = json.loads(
        (drafts_dir / f"{draft.publication_id}.json").read_text(encoding="utf-8")
    )
    assert draft_payload["status"] == PUBLICATION_STATUS_PUBLISHED
    assert draft_payload["publication"]["message_ids"] == list(record.message_ids)

    sent_before = len(client.sent)
    with pytest.raises(pub.PublicationNotAllowed) as error:
        _publish(
            draft,
            client,
            tmp_path,
            channels=channels,
            registry=registry,
            drafts_dir=drafts_dir,
        )
    assert "уже опубликован" in str(error.value)
    assert len(client.sent) == sent_before


def test_partial_publication_resumes_only_missing(tmp_path):
    draft = _draft(text=f"{_long_body(14)}\n\n18+")
    drafts_dir = tmp_path / "drafts"
    _write_draft(drafts_dir, draft)
    registry = PublicationRegistry(tmp_path / "registry.json")
    failing = ScriptedClient(
        {"message": [None, TelegramError("Telegram вернул ошибку 400: Bad Request")]}
    )

    first = _publish(
        draft,
        failing,
        tmp_path,
        registry=registry,
        drafts_dir=drafts_dir,
    )

    assert first.status == "partial"
    assert first.missing == ("text:1",)
    record = registry.get(draft.publication_id)
    assert record.status == PUBLICATION_STATUS_PARTIAL
    assert record.steps == ("text:0",)
    assert "осталось" in record.description
    payload = json.loads(
        (drafts_dir / f"{draft.publication_id}.json").read_text(encoding="utf-8")
    )
    assert payload["status"] == PUBLICATION_STATUS_PARTIAL
    assert len(failing.messages()) == 1

    resumed = ScriptedClient()
    second = _publish(
        draft,
        resumed,
        tmp_path,
        registry=registry,
        drafts_dir=drafts_dir,
    )

    assert second.status == "published"
    assert len(resumed.messages()) == 1, "досылается только недостающее"
    final = registry.get(draft.publication_id)
    assert final.status == PUBLICATION_STATUS_PUBLISHED
    assert final.steps == ("text:0", "text:1")
    assert len(final.message_ids) == 2


def test_partial_photo_sent_text_missing_resumed(tmp_path):
    source = tmp_path / "img-brand-v1.png"
    source.write_bytes(b"branded")
    draft = _draft(
        text=f"{_long_body(5)}\n\n{CONTACT_LINES}\n\n18+",
        visual_paths=(str(source),),
    )
    registry = PublicationRegistry(tmp_path / "registry.json")
    failing = ScriptedClient(
        {"message": [TelegramError("Telegram вернул ошибку 400: Bad Request")]}
    )

    first = _publish(draft, failing, tmp_path, registry=registry)

    assert first.status == "partial"
    assert registry.get(draft.publication_id).steps == ("photo",)
    assert len(failing.photos()) == 1
    assert failing.messages() == []

    resumed = ScriptedClient()
    second = _publish(draft, resumed, tmp_path, registry=registry)

    assert second.status == "published"
    assert resumed.photos() == [], "фото повторно не отправляется"
    assert resumed.messages()
    final = registry.get(draft.publication_id)
    assert final.steps[0] == "photo"
    assert final.steps[-1].startswith("text:")



def test_429_uses_retry_after_once(tmp_path):
    sleeps: list[float] = []
    client = ScriptedClient(
        {
            "message": [
                TelegramError(
                    'Telegram вернул ошибку 429: {"ok": false, "error_code": 429, '
                    '"parameters": {"retry_after": 2}}'
                )
            ]
        }
    )
    draft = _draft(text="Короткий пост про уход.\n\n18+")

    outcome = _publish(draft, client, tmp_path, sleep=sleeps.append)

    assert outcome.status == "published"
    assert sleeps == [2.0]
    assert len(client.messages()) == 1


def test_network_error_retried_twice_with_pause(tmp_path):
    network = lambda: TelegramError("Не удалось связаться с Telegram: timeout")
    sleeps: list[float] = []
    client = ScriptedClient({"message": [network(), network()]})
    draft = _draft(text="Короткий пост про уход.\n\n18+")

    outcome = _publish(draft, client, tmp_path, sleep=sleeps.append)

    assert outcome.status == "published"
    assert sleeps == [3.0, 3.0]
    assert len(client.messages()) == 1


def test_network_failure_keeps_status_approved_and_nothing_published(tmp_path):
    network = lambda: TelegramError("Не удалось связаться с Telegram: timeout")
    sleep_calls: list[float] = []
    client = ScriptedClient({"message": [network(), network(), network()]})
    draft = _draft(text="Короткий пост про уход.\n\n18+")
    drafts_dir = tmp_path / "drafts"
    draft_path = _write_draft(drafts_dir, draft)
    registry = PublicationRegistry(tmp_path / "registry.json")

    with pytest.raises(pub.PublicationError) as error:
        _publish(
            draft,
            client,
            tmp_path,
            registry=registry,
            drafts_dir=drafts_dir,
            sleep=sleep_calls.append,
        )

    message = str(error.value)
    assert "не опубликован" in message
    assert "Telegram" not in message or "связаться" in message
    assert "timeout" not in message  # сырые детали — только в лог
    assert sleep_calls == [3.0, 3.0]
    assert registry.get(draft.publication_id) is None
    payload = json.loads(draft_path.read_text(encoding="utf-8"))
    assert payload["status"] == POST_STATUS_APPROVED


def test_403_has_human_message_without_raw_json_or_token(tmp_path):
    client = ScriptedClient(
        {
            "message": [
                TelegramError(
                    'Telegram вернул ошибку 403: {"ok": false, "description": '
                    '"Forbidden: bot is not a member of the channel"}'
                )
            ]
        }
    )
    draft = _draft(text="Короткий пост про уход.\n\n18+")

    with pytest.raises(pub.PublicationError) as error:
        _publish(draft, client, tmp_path)

    message = str(error.value)
    assert "403" in message
    assert "нет прав писать в этот канал" in message
    assert "Forbidden" not in message
    assert "{" not in message


def test_publish_defaults_to_dry_run_and_does_not_mark(tmp_path):
    client = ScriptedClient()
    draft = _draft(text="Короткий пост про уход.\n\n18+")
    registry = PublicationRegistry(tmp_path / "registry.json")

    outcome = pub.publish_draft(
        draft,
        report=_report(),
        channels=_channels(),
        client=client,
        registry=registry,
        drafts_dir=tmp_path / "drafts",
    )

    assert outcome.status == "dry_run"
    assert "Сухой прогон: пост ушёл бы в канал «Точка Красоты Бабушкинская»" in outcome.text
    assert client.sent == []
    assert registry.get(draft.publication_id) is None



# --- Поток бота: утверждение → предпросмотр → подтверждение --------------

class _Writer:
    def __init__(self, row: dict) -> None:
        self.row = row
        self.publications: list[dict] = []

    def read_plans(self):
        return [self.row]

    def find_plan_row(self, plan_id, date="", topic=""):
        return self.row if plan_id == self.row["plan_id"] else None

    def read_publications(self):
        return []

    def append_publication(self, record):
        self.publications.append(record)
        return SimpleNamespace(created=(record["publication_id"],))

    def update_plan_link(self, *args, **kwargs):
        return True


def test_approval_shows_publish_button_and_confirm_publishes(tmp_path):
    row = {**plan_row(PLAN_TK), "status": "draft"}
    writer = _Writer(row)
    draft = valid_post_tk(
        plan_id=row["plan_id"], date=row["date"], topic=row["topic"]
    )
    client = ScriptedClient()
    registry = PublicationRegistry(tmp_path / "registry.json")
    bot = TelegramBot(
        writer_factory=lambda: writer,
        post_generator_factory=lambda: (lambda plan_row_value, **kwargs: draft),
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        allowed_user_ids=(USER_ID,),
        publication_channels=_channels(),
        publish_client=client,
        publish_dry_run=False,
        publication_registry=registry,
        post_drafts_dir=tmp_path / "drafts",
        publish_sleep=lambda seconds: None,
    )
    approve_record = lambda draft, writer, **kwargs: {
        "publication_id": draft.publication_id,
        "plan_linked": True,
    }
    with patch(
        "rag_assistant.bot.handlers.validate_post_draft", return_value=_report()
    ), patch(
        "rag_assistant.bot.handlers.save_validation_report", return_value="report.json"
    ), patch(
        "rag_assistant.bot.handlers.approve_post", side_effect=approve_record
    ):
        bot.handle(_cb("mode:draft"))
        bot.handle(_cb("loc:TK"))
        preview = bot.handle(_cb(f"gp:{row['plan_id']}"))
        approved = bot.handle(_cb("post:approve"))

    assert preview
    assert "pub:preview" in _keyboard_data(approved[0].reply_markup)
    assert "pub:send" not in _keyboard_data(approved[0].reply_markup)
    assert client.sent == [], "утверждение ничего не публикует"

    # Кнопка «Опубликовать» показывает предпросмотр, но не отправляет.
    shown = bot.handle(_cb("pub:preview"))
    preview_text = shown[0].text
    assert "Канал: «Точка Красоты Бабушкинская»" in preview_text
    assert "Локация: Точка Красоты" in preview_text
    assert "Зимой волосы" in preview_text
    assert "pub:send" in _keyboard_data(shown[0].reply_markup)
    assert "pub:cancel" in _keyboard_data(shown[0].reply_markup)
    assert client.sent == [], "предпросмотр ничего не публикует"
    assert registry.get(draft.publication_id) is None

    # Публикация — только после «Опубликовать сейчас».
    sent = bot.handle(_cb("pub:send"))
    assert "Пост опубликован в канал «Точка Красоты Бабушкинская»" in sent[0].text
    assert "pub:preview" not in _keyboard_data(sent[0].reply_markup)
    assert len(client.sent) == 1

    # Повторная публикация заблокирована, кнопки публикации нет.
    again = bot.handle(_cb("pub:send"))
    assert "уже опубликован" in again[0].text
    assert "pub:send" not in _keyboard_data(again[0].reply_markup)
    assert len(client.sent) == 1


def test_cancel_does_not_publish(tmp_path):
    client = ScriptedClient()
    bot, _, _ = _bot_with_approved(tmp_path, client=client)

    bot.handle(_cb("pub:preview"))
    canceled = bot.handle(_cb("pub:cancel"))

    assert "отменена" in canceled[0].text
    assert client.sent == []


def test_preview_buttons_ask_for_explicit_confirmation(tmp_path):
    client = ScriptedClient()
    bot, _, _ = _bot_with_approved(tmp_path, client=client)

    preview = bot.handle(_cb("pub:preview"))

    assert client.sent == []
    assert _keyboard_data(preview[0].reply_markup) == ["pub:send", "pub:cancel"]


def test_bot_blocks_unapproved_draft_and_reports_missing_channel(tmp_path):
    client = ScriptedClient()
    unapproved = valid_post_tk()  # status=draft
    bot, _, _ = _bot_with_approved(tmp_path, draft=unapproved, client=client)
    blocked = bot.handle(_cb("pub:send"))
    assert "не утверждён" in blocked[0].text
    assert client.sent == []

    no_channel = _draft(location_id="ZH_S")
    bot2, _, _ = _bot_with_approved(tmp_path, draft=no_channel, client=client)
    preview = bot2.handle(_cb("pub:preview"))
    assert "канал не настроен" in preview[0].text
    sent = bot2.handle(_cb("pub:send"))
    assert "канал не настроен" in sent[0].text
    assert client.sent == []


def test_story_is_not_published_automatically(tmp_path):
    draft = _draft(post_format="story")
    client = ScriptedClient()
    bot, _, _ = _bot_with_approved(tmp_path, draft=draft, client=client)

    result = bot.handle(_cb("pub:send"))

    assert "Сторис не публикуется автоматически" in result[0].text
    assert client.sent == []
    # Кнопки «Опубликовать» у сторис нет.
    bot2, _, _ = _bot_with_approved(tmp_path, draft=draft, client=client)
    assert bot2._publish_available(draft) is False


def test_bot_dry_run_mode_reports_channel_without_sending(tmp_path, monkeypatch):
    from rag_assistant import config

    monkeypatch.setattr(config, "PUBLISH_DRY_RUN", True)
    client = ScriptedClient()
    draft = _draft(text="Зимний уход за волосами.\n\n18+")
    bot = TelegramBot(
        publication_channels=_channels(),
        publish_client=client,
        publication_registry=PublicationRegistry(tmp_path / "registry.json"),
        post_drafts_dir=tmp_path / "drafts",
    )
    session = bot._sessions.get(CHAT_ID)
    session.last_approved = {
        "publication_id": draft.publication_id,
        "location_id": draft.location_id,
        "approved_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "draft": draft,
        "report": _report(),
    }

    result = bot.handle(_cb("pub:send"))

    assert "Сухой прогон: пост ушёл бы в канал «Точка Красоты Бабушкинская»" in result[0].text
    assert client.sent == []
    assert PublicationRegistry(tmp_path / "registry.json").get(draft.publication_id) is None
    assert "pub:preview" in _keyboard_data(result[0].reply_markup)


def test_preview_shows_18_plus_line_and_warning(tmp_path):
    draft = _draft(text="Зимний уход за волосами про пиво.\n\n18+\n\n#Уход")
    report = _report("approve", [_issue("warning", "Дата поста в прошлом")])
    bot, _, _ = _bot_with_approved(tmp_path, draft=draft, report=report)

    shown = bot.handle(_cb("pub:preview"))

    text = shown[0].text
    assert "Пометка 18+: да" in text
    assert "Замечания (warning):" in text
    assert "Дата поста в прошлом" in text



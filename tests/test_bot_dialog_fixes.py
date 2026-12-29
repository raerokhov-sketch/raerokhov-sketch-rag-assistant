"""Регрессии диалога: визуал, фото, голос, даты, собственные сообщения бота."""

import json
import tempfile
import unittest
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from quality_fixtures import facts_tk, valid_post_tk

from rag_assistant.bot import keyboards
from rag_assistant.bot.actions import VISUAL_ACTIONS, VISUAL_CALLBACK_DATA
from rag_assistant.bot.handlers import (
    OWN_MESSAGE_TEXT,
    VISUAL_PHOTO_ATTACHED_TEXT,
    VISUAL_PHOTO_BAD_TYPE_TEXT,
    VISUAL_PHOTO_NO_DRAFT_TEXT,
    VISUAL_PHOTO_TOO_BIG_TEXT,
    VOICE_LOCATION_AMBIGUOUS_TEXT,
    VOICE_RECOGNIZED_PREFIX,
    TelegramBot,
)
from rag_assistant.bot.intents import parse_voice_intent
from rag_assistant.bot.handlers import VOICE_UNRECOGNIZED_TEXT
from rag_assistant.bot.handlers import (
    VISUAL_ALREADY_CHOSEN_TEXT,
    VISUAL_NEEDS_DRAFT_TEXT,
    VISUAL_OWN_TEXT,
    VISUAL_QUESTION_TEXT,
)
from rag_assistant.config import DEFAULT_TRANSCRIBE_PROMPT, TRANSCRIBE_PROMPT
from rag_assistant.content.assistant import Reply
from rag_assistant.content.drafts import save_post_draft as real_save_post_draft
from rag_assistant.content.voice import transcribe_voice
from rag_assistant.bot.visual_state import VisualPending, VisualStateStore
from rag_assistant.content.dates import project_today, resolve_date
from rag_assistant.content.media_bank import MediaResolution
from rag_assistant.content.post_source import project_today as post_project_today

CHAT_ID = 100
USER_ID = 1
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"fake-jpeg"


class _FakeFetcher:
    """Фейковый загрузчик файлов Telegram: без сети."""

    def __init__(self, *, content: bytes = JPEG_BYTES, filename: str = "photo.jpg"):
        self.content = content
        self.filename = filename
        self.calls: list[str] = []

    def fetch_file(self, file_id: str):
        self.calls.append(file_id)
        return self.filename, self.content

    def fetch_voice(self, file_id: str):
        self.calls.append(file_id)
        return "voice.ogg", self.content


class _FakeWriter:
    def __init__(self, rows=None) -> None:
        self.rows = [dict(row) for row in (rows or [])]
        self.client = None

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
        return True


class _RecordingGenerator:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, plan_row, **kwargs):
        self.calls.append(dict(plan_row))
        return valid_post_tk(
            plan_id=plan_row.get("plan_id", ""),
            date=plan_row.get("date", ""),
            location_id=plan_row.get("location_id", "TK"),
            topic=plan_row.get("topic", "Тема"),
            title=plan_row.get("topic", "Тема"),
        )


class _FakeResolver:
    def resolve(self, *args, **kwargs):
        return MediaResolution()


def _cb(data: str) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _msg(text: str) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "text": text,
        }
    }


def _photo_msg(file_id: str = "photo-1", file_size: int = 1024) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "photo": [
                {"file_id": "small", "file_size": 100, "width": 100, "height": 100},
                {
                    "file_id": file_id,
                    "file_size": file_size,
                    "width": 800,
                    "height": 800,
                },
            ],
        }
    }


def _document_msg(mime: str = "image/jpeg", file_name: str = "shot.jpg", file_size: int = 2048) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "document": {
                "file_id": "doc-1",
                "mime_type": mime,
                "file_name": file_name,
                "file_size": file_size,
            },
        }
    }


def _env():
    stack = ExitStack()
    stack.enter_context(
        patch(
            "rag_assistant.bot.handlers.validate_post_draft",
            return_value=SimpleNamespace(decision="approve", score=95.0, issues=[]),
        )
    )
    stack.enter_context(
        patch(
            "rag_assistant.bot.handlers.save_validation_report",
            return_value="report.json",
        )
    )
    stack.enter_context(
        patch("rag_assistant.bot.handlers.save_post_draft", return_value=None)
    )
    return stack


def _bot(*, fetcher=None, transcriber=None, store=None, visual_gate=True):
    today = project_today()
    tomorrow = today + timedelta(days=1)
    rows = [
        {
            "plan_id": "plan-1",
            "location_id": "TK",
            "period_start": tomorrow.isoformat(),
            "period_end": tomorrow.isoformat(),
            "date": tomorrow.isoformat(),
            "day_of_week": "Пятница",
            "format": "Пост",
            "topic": "Тема плана",
            "idea": "Идея",
            "free_slots": "",
            "status": "draft",
            "publication_id": "",
            "notes": "",
        }
    ]
    generator = _RecordingGenerator()
    bot = TelegramBot(
        writer_factory=lambda: _FakeWriter(rows),
        post_generator_factory=lambda: generator,
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        visual_gate=visual_gate,
        media_resolver_factory=lambda: _FakeResolver(),
        image_generator_factory=lambda draft, crop_story=False: SimpleNamespace(
            path=Path(tempfile.gettempdir()) / "gen.png",
            model="gpt-image-2",
            size="1024x1536",
            variant=1,
        ),
        voice_fetcher_factory=(lambda: fetcher) if fetcher is not None else None,
        voice_transcriber_factory=(
            (lambda: transcriber) if transcriber is not None else None
        ),
        visual_state_store=store,
        allowed_user_ids=(USER_ID,),
    )
    return bot, generator


class VisualStateCallbackTests(unittest.TestCase):
    def test_buttons_registry_matches_keyboards(self) -> None:
        for markup in (
            keyboards.visual_choice(),
            keyboards.visual_actions(has_image=True),
            keyboards.visual_restart(),
        ):
            for row in markup["inline_keyboard"]:
                for button in row:
                    data = button["callback_data"]
                    if data.startswith("visual:"):
                        self.assertIn(data, VISUAL_CALLBACK_DATA)
        for data in VISUAL_CALLBACK_DATA:
            self.assertIn(data, VISUAL_ACTIONS)

    def test_choice_button_works_after_menu_reset(self) -> None:
        bot, generator = _bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        bot.handle(_msg("на завтра"))
        bot.handle(_cb("menu"))

        with _env():
            messages = bot.handle(_cb("visual:brief"))

        self.assertIn("Черновик поста", messages[0].text)
        self.assertEqual(len(generator.calls), 1)

    def test_expired_button_offers_restart(self) -> None:
        now = [datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)]
        store = VisualStateStore(ttl=timedelta(minutes=30), clock=lambda: now[0])
        bot, generator = _bot(store=store)
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        bot.handle(_msg("на завтра"))
        now[0] = now[0] + timedelta(minutes=45)

        with _env():
            messages = bot.handle(_cb("visual:bank"))

        self.assertIn("Сессия визуала истекла", messages[0].text)
        self.assertIn("visual:restart", str(messages[0].reply_markup))
        self.assertEqual(generator.calls, [])

    def test_double_click_bank_does_not_duplicate_draft(self) -> None:
        bot, generator = _bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        bot.handle(_msg("на завтра"))

        with _env():
            bot.handle(_cb("visual:bank"))
            second = bot.handle(_cb("visual:bank"))

        self.assertEqual(len(generator.calls), 1)
        self.assertIn("уже не активен", second[0].text)

    def test_generate_after_bank_without_template(self) -> None:
        bot, _generator = _bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        bot.handle(_msg("на завтра"))

        with _env():
            bot.handle(_cb("visual:bank"))
            generated = bot.handle(_cb("visual:generate"))

        self.assertIn("Картинка сгенерирована", generated[0].text)
        self.assertTrue(generated[0].photo_paths)

    def test_text_answer_and_after_expiry(self) -> None:
        now = [datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)]
        store = VisualStateStore(ttl=timedelta(minutes=30), clock=lambda: now[0])
        bot, generator = _bot(store=store)
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        bot.handle(_msg("на завтра"))

        with _env():
            messages = bot.handle(_msg("предоставлю материалы"))
        self.assertIn("Черновик поста", messages[0].text)
        self.assertEqual(len(generator.calls), 1)

        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        bot.handle(_msg("на завтра"))
        now[0] = now[0] + timedelta(minutes=45)
        expired = bot.handle(_msg("из медиабанка"))
        self.assertIn("Сессия визуала истекла", expired[0].text)


class PhotoTests(unittest.TestCase):
    def _open_post(self, bot) -> None:
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        bot.handle(_msg("на завтра"))

    def test_photo_in_active_visual_step_attaches_to_draft(self) -> None:
        fetcher = _FakeFetcher()
        bot, _generator = _bot(fetcher=fetcher)
        self._open_post(bot)

        with _env():
            bot.handle(_cb("visual:bank"))
            messages = bot.handle(_photo_msg())

        self.assertIn("Фото прикреплено к черновику", messages[0].text)
        self.assertTrue(messages[0].photo_paths)
        draft = bot._sessions.get(CHAT_ID).pending_post
        self.assertEqual(draft.visual_source, "user")
        self.assertTrue(draft.visual_paths)
        self.assertIn("-user-", draft.visual_paths[0])
        self.assertEqual(fetcher.calls, ["photo-1"])

    def test_photo_without_draft_is_stored_temporarily(self) -> None:
        fetcher = _FakeFetcher()
        bot, _generator = _bot(fetcher=fetcher)

        messages = bot.handle(_photo_msg())

        self.assertEqual(messages[0].text, VISUAL_PHOTO_NO_DRAFT_TEXT)
        self.assertEqual(fetcher.calls, ["photo-1"])
        self.assertTrue(bot._sessions.get(CHAT_ID).user_visual_paths)

    def test_document_image_jpeg_accepted(self) -> None:
        fetcher = _FakeFetcher(filename="shot.jpg")
        bot, _generator = _bot(fetcher=fetcher)

        messages = bot.handle(_document_msg("image/jpeg", "shot.jpg"))

        self.assertEqual(messages[0].text, VISUAL_PHOTO_NO_DRAFT_TEXT)

    def test_pdf_document_rejected(self) -> None:
        fetcher = _FakeFetcher()
        bot, _generator = _bot(fetcher=fetcher)

        messages = bot.handle(_document_msg("application/pdf", "doc.pdf"))

        self.assertEqual(messages[0].text, VISUAL_PHOTO_BAD_TYPE_TEXT)
        self.assertEqual(fetcher.calls, [])

    def test_photo_over_20_mb_rejected(self) -> None:
        fetcher = _FakeFetcher()
        bot, _generator = _bot(fetcher=fetcher)

        messages = bot.handle(_photo_msg(file_size=21 * 1024 * 1024))

        self.assertEqual(messages[0].text, VISUAL_PHOTO_TOO_BIG_TEXT)
        self.assertEqual(fetcher.calls, [])

    def test_photo_without_fetcher_reports_error(self) -> None:
        bot, _generator = _bot(fetcher=None)

        messages = bot.handle(_photo_msg())

        self.assertIn("Не удалось загрузить фото", messages[0].text)


class VoiceIntentTests(unittest.TestCase):
    def test_draft_tomorrow_salon_voice_phrase(self) -> None:
        today = date(2026, 12, 16)
        intent = parse_voice_intent(
            "Давай сделаем черновик на завтра, по точке красоты, уход для рук и маникюрчика",
            today=today,
        )

        self.assertEqual(intent.mode, "draft")
        self.assertEqual(intent.location_id, "TK")
        self.assertFalse(intent.location_ambiguous)
        self.assertEqual(intent.date_value, date(2026, 12, 17))

    def test_ambiguous_zh_asks_village(self) -> None:
        intent = parse_voice_intent(
            "сделай пост в жидкий хлеб", today=date(2026, 12, 16)
        )

        self.assertTrue(intent.location_ambiguous)
        self.assertIsNone(intent.location_id)

    def test_voice_phrase_sets_mode_and_location_without_asking(self) -> None:
        class _Transcriber:
            def __call__(self, audio, filename="voice.ogg"):
                return (
                    "Давай сделаем черновик на завтра, по точке красоты, "
                    "уход для рук и маникюрчика"
                )

        bot, _generator = _bot(
            fetcher=_FakeFetcher(content=b"OggS"),
            transcriber=_Transcriber(),
        )
        voice_update = {
            "message": {
                "chat": {"id": CHAT_ID},
                "from": {"id": USER_ID},
                "voice": {"file_id": "voice-1"},
            }
        }

        messages = bot.handle(voice_update)

        self.assertTrue(messages[0].text.startswith(VOICE_RECOGNIZED_PREFIX))
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.mode, "draft")
        self.assertEqual(session.location_id, "TK")

    def test_voice_ambiguous_zh_asks_village(self) -> None:
        class _Transcriber:
            def __call__(self, audio, filename="voice.ogg"):
                return "сделай пост в жидкий хлеб"

        bot, _generator = _bot(
            fetcher=_FakeFetcher(content=b"OggS"),
            transcriber=_Transcriber(),
        )
        voice_update = {
            "message": {
                "chat": {"id": CHAT_ID},
                "from": {"id": USER_ID},
                "voice": {"file_id": "voice-2"},
            }
        }

        messages = bot.handle(voice_update)

        self.assertEqual(messages[1].text, VOICE_LOCATION_AMBIGUOUS_TEXT)


class OwnMessageTests(unittest.TestCase):
    def test_forwarded_bot_message_does_not_create_draft(self) -> None:
        bot, generator = _bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        bot.handle(_msg("на завтра"))

        messages = bot.handle(
            _msg("Пост утверждён: pub-b3526f685648. Лист 11 обновлён.")
        )

        self.assertEqual(messages[0].text, OWN_MESSAGE_TEXT)
        self.assertEqual(generator.calls, [])

    def test_own_prefixes_are_filtered(self) -> None:
        bot, generator = _bot(visual_gate=False)
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        for text in (
            "Черновик поста\nДата: 2026-12-18",
            "CQG: approve · score 97.0",
            "Замечания:\n- [warning] ...",
        ):
            messages = bot.handle(_msg(text))
            self.assertEqual(messages[0].text, OWN_MESSAGE_TEXT)
        self.assertEqual(generator.calls, [])


class DateResolveTests(unittest.TestCase):
    def test_msk_late_evening_tomorrow(self) -> None:
        moment = datetime(2026, 12, 16, 20, 59, tzinfo=timezone.utc)
        today = project_today(now=moment)

        self.assertEqual(today, date(2026, 12, 16))
        self.assertEqual(resolve_date("завтра", today=today), date(2026, 12, 17))
        self.assertEqual(
            resolve_date("послезавтра", today=today), date(2026, 12, 18)
        )

    def test_month_rollover(self) -> None:
        today = date(2026, 12, 31)

        self.assertEqual(resolve_date("завтра", today=today), date(2027, 1, 1))
        self.assertEqual(
            resolve_date("на 11 января", today=today), date(2027, 1, 11)
        )

    def test_post_source_project_today_matches(self) -> None:
        self.assertEqual(post_project_today(), project_today())


FROZEN_EVENING_MSK = datetime(2026, 12, 17, 16, 9, tzinfo=timezone.utc)  # 19:09 МСК
FROZEN_LATE_MSK = datetime(2026, 12, 17, 20, 59, tzinfo=timezone.utc)  # 23:59 МСК


def _freeze_today(moment: datetime):
    """Фиксирует «сегодня» бота на моменте времени (МСК считает код проекта)."""
    return patch(
        "rag_assistant.bot.handlers.project_today",
        side_effect=lambda now=None: project_today(now=moment),
    )


def _plan_row_for(plan_id: str, date_value: str, topic: str) -> dict:
    return {
        "plan_id": plan_id,
        "location_id": "TK",
        "period_start": date_value,
        "period_end": date_value,
        "date": date_value,
        "day_of_week": "Пятница",
        "format": "Пост",
        "topic": topic,
        "idea": "Идея",
        "free_slots": "",
        "status": "draft",
        "publication_id": "",
        "notes": "",
    }


def _dated_rows() -> list[dict]:
    return [
        _plan_row_for("plan-past", "2026-12-12", "Прошлая тема"),
        _plan_row_for("plan-today", "2026-12-17", "Тема на сегодня"),
        _plan_row_for("plan-tomorrow", "2026-12-18", "Тема на завтра"),
        _plan_row_for("plan-after", "2026-12-19", "Тема на послезавтра"),
    ]


def _dialog_bot(*, rows=None, assistant=None, transcriber=None, fetcher=None):
    generator = _RecordingGenerator()
    bot = TelegramBot(
        assistant=assistant,
        writer_factory=lambda: _FakeWriter(
            rows if rows is not None else _dated_rows()
        ),
        post_generator_factory=lambda: generator,
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        visual_gate=False,
        media_resolver_factory=lambda: _FakeResolver(),
        voice_fetcher_factory=(lambda: fetcher) if fetcher is not None else None,
        voice_transcriber_factory=(
            (lambda: transcriber) if transcriber is not None else None
        ),
        allowed_user_ids=(USER_ID,),
    )
    return bot, generator


def _button_data(markup: dict | None) -> list[str]:
    if not markup:
        return []
    return [
        button.get("callback_data", "")
        for row in markup.get("inline_keyboard", [])
        for button in row
    ]


class DateDialogTests(unittest.TestCase):
    """Даты в «Готовом посте» и «Черновике поста»: цепочка handle(update) → ответ."""

    def test_post_mode_date_phrases_use_project_today(self) -> None:
        cases = (
            ("на завтра", "2026-12-18"),
            ("послезавтра", "2026-12-19"),
            ("на 19 декабря", "2026-12-19"),
            ("Сделай готовый пост на завтра", "2026-12-18"),
            ("Сделай черновик поста на завтра по точке красоты", "2026-12-18"),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                bot, generator = _dialog_bot()
                with _freeze_today(FROZEN_EVENING_MSK), _env():
                    bot.handle(_cb("mode:post"))
                    bot.handle(_cb("loc:TK"))
                    messages = bot.handle(_msg(text))
                self.assertEqual(len(generator.calls), 1)
                self.assertEqual(generator.calls[0]["date"], expected)
                self.assertIn(f"Дата: {expected}", messages[0].text)
                session = bot._sessions.get(CHAT_ID)
                self.assertEqual(session.pending_post.date, expected)

    def test_draft_mode_date_phrases_use_project_today(self) -> None:
        cases = (
            ("на завтра", "2026-12-18"),
            ("послезавтра", "2026-12-19"),
            ("на 19 декабря", "2026-12-19"),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                bot, generator = _dialog_bot()
                with _freeze_today(FROZEN_EVENING_MSK), _env():
                    bot.handle(_cb("mode:draft"))
                    shown = bot.handle(_cb("loc:TK"))
                    messages = bot.handle(_msg(text))
                self.assertIn("gp:plan-tomorrow", _button_data(shown[0].reply_markup))
                self.assertEqual(len(generator.calls), 1)
                self.assertEqual(generator.calls[0]["date"], expected)
                self.assertIn(f"Дата: {expected}", messages[0].text)
                session = bot._sessions.get(CHAT_ID)
                self.assertEqual(session.pending_post.date, expected)

    def test_late_evening_msk_tomorrow_is_next_day(self) -> None:
        self.assertEqual(project_today(now=FROZEN_LATE_MSK), date(2026, 12, 17))
        for mode in ("post", "draft"):
            with self.subTest(mode=mode):
                bot, generator = _dialog_bot()
                with _freeze_today(FROZEN_LATE_MSK), _env():
                    bot.handle(_cb(f"mode:{mode}"))
                    bot.handle(_cb("loc:TK"))
                    messages = bot.handle(_msg("на завтра"))
                self.assertEqual(generator.calls[0]["date"], "2026-12-18")
                self.assertIn("Дата: 2026-12-18", messages[0].text)


    def test_draft_mode_hides_past_rows_and_defaults_to_future(self) -> None:
        bot, _generator = _dialog_bot()
        with _freeze_today(FROZEN_EVENING_MSK), _env():
            bot.handle(_cb("mode:draft"))
            shown = bot.handle(_cb("loc:TK"))

        data = _button_data(shown[0].reply_markup)
        self.assertNotIn("gp:plan-past", data)
        self.assertNotIn("2026-12-12", str(shown[0].reply_markup))
        choices = [item for item in data if item.startswith("gp:")]
        self.assertEqual(
            choices, ["gp:plan-today", "gp:plan-tomorrow", "gp:plan-after"]
        )

    def test_past_row_is_not_offered_in_draft_mode(self) -> None:
        rows = [_plan_row_for("plan-past", "2026-12-12", "Прошлая тема")]
        bot, generator = _dialog_bot(rows=rows)
        with _freeze_today(FROZEN_EVENING_MSK), _env():
            bot.handle(_cb("mode:draft"))
            shown = bot.handle(_cb("loc:TK"))

        self.assertIn("Нет draft-планов", shown[0].text)
        self.assertNotIn("plan-past", str(shown[0].reply_markup))
        self.assertEqual(generator.calls, [])

    def test_past_row_is_not_default_for_plan_request(self) -> None:
        rows = [_plan_row_for("plan-past", "2026-12-12", "Прошлая тема")]
        bot, generator = _dialog_bot(rows=rows)
        with _freeze_today(FROZEN_EVENING_MSK), _env():
            bot.handle(_cb("mode:draft"))
            bot.handle(_cb("loc:TK"))
            messages = bot.handle(_msg("по плану"))

        self.assertEqual(generator.calls, [])
        self.assertIn("строки плана нет", messages[0].text)


class _VoiceAssistant:
    """Фейковый ассистент: запоминает, куда ушёл распознанный текст."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def quick(self, location_id, request):
        self.calls.append(("quick", location_id, request))
        return Reply(
            mode="quick",
            location_id=location_id,
            text="Ответ ассистента",
            status="Готов к проверке",
        )


class VoiceGuardTests(unittest.TestCase):
    """Защита от галлюцинаций Whisper: диалог handle(update) → ответ."""

    def _run_voice(self, text: str, *, duration=4):
        assistant = _VoiceAssistant()
        fetcher = _FakeFetcher(content=b"OggS")
        transcriber_calls: list = []

        def transcriber(audio, filename="voice.ogg"):
            transcriber_calls.append((audio, filename))
            return text

        bot, _generator = _dialog_bot(
            assistant=assistant, transcriber=transcriber, fetcher=fetcher
        )
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:TK"))
        update = {
            "message": {
                "chat": {"id": CHAT_ID},
                "from": {"id": USER_ID},
                "voice": {"file_id": "voice-1", "duration": duration},
            }
        }
        messages = bot.handle(update)
        return bot, messages, assistant, fetcher, transcriber_calls

    def _assert_refused(self, text: str, *, duration=4):
        bot, messages, assistant, fetcher, transcriber_calls = self._run_voice(
            text, duration=duration
        )
        self.assertEqual(messages[0].text, VOICE_UNRECOGNIZED_TEXT)
        self.assertEqual(assistant.calls, [])
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.mode, "quick")
        self.assertEqual(session.location_id, "TK")
        self.assertTrue(session.awaiting_text)
        return fetcher, transcriber_calls

    def test_text_shorter_than_three_words_is_refused(self) -> None:
        self._assert_refused("Привет")
        self._assert_refused("два слова")

    def test_known_hallucination_phrases_are_refused(self) -> None:
        for text in (
            "Редактор субтитров А.Синецкая Корректор А.Егорова",
            "РЕДАКТОР СУБТИТРОВ И.Иванов",
            "Текст проверил корректор издания",
            "Скоро будет продолжение следует тут",
            "Субтитры сделал наш мастер",
            "Спасибо за просмотр дорогие друзья",
        ):
            with self.subTest(text=text):
                self._assert_refused(text)

    def test_voice_shorter_than_one_second_is_refused_without_audio(self) -> None:
        for duration in (0, 0.5):
            with self.subTest(duration=duration):
                fetcher, transcriber_calls = self._assert_refused(
                    "что нового в салоне", duration=duration
                )
                self.assertEqual(fetcher.calls, [])
                self.assertEqual(transcriber_calls, [])

    def test_meaningful_phrase_is_recognised_and_routed(self) -> None:
        bot, messages, assistant, _fetcher, _calls = self._run_voice(
            "что нового в салоне", duration=4
        )

        self.assertEqual(
            messages[0].text, f"{VOICE_RECOGNIZED_PREFIX}что нового в салоне"
        )
        self.assertEqual(assistant.calls, [("quick", "TK", "что нового в салоне")])

    def test_voice_command_is_not_treated_as_hallucination(self) -> None:
        _bot, messages, _assistant, _fetcher, _calls = self._run_voice(
            "/start", duration=4
        )

        self.assertEqual(messages[0].text, f"{VOICE_RECOGNIZED_PREFIX}/start")
        self.assertIn("Контент-ассистент", messages[1].text)


class _FakeTranscriptionClient:
    """Фейковый OpenAI-клиент: запоминает аргументы transcriptions.create."""

    def __init__(self, text: str = "на завтра") -> None:
        self.text = text
        self.calls: list[dict] = []
        self.audio = SimpleNamespace(
            transcriptions=SimpleNamespace(create=self._create)
        )

    def _create(self, **kwargs):
        self.calls.append(dict(kwargs))
        return SimpleNamespace(text=self.text)


PROMPT_VOCABULARY = (
    "Жидкий хлеб",
    "Лукьяново",
    "Скрипово",
    "Точка Красоты",
    "свободные окошки",
    "раки",
    "разливное пиво",
    "маникюр",
    "пост на завтра",
    "утверждаю",
)


class VoicePromptTests(unittest.TestCase):
    """Подсказка Whisper и язык распознавания уходят в клиент."""

    def test_default_prompt_contains_vocabulary(self) -> None:
        for word in PROMPT_VOCABULARY:
            self.assertIn(word, DEFAULT_TRANSCRIBE_PROMPT)

    def test_transcribe_passes_language_and_prompt(self) -> None:
        client = _FakeTranscriptionClient()

        result = transcribe_voice(b"OggS", client=client, model="whisper-1")

        self.assertEqual(result.text, "на завтра")
        call = client.calls[0]
        self.assertEqual(call["language"], "ru")
        self.assertEqual(call["prompt"], TRANSCRIBE_PROMPT)
        self.assertEqual(call["model"], "whisper-1")

    def test_prompt_can_be_overridden(self) -> None:
        client = _FakeTranscriptionClient()

        transcribe_voice(b"OggS", client=client, prompt="раки и Лукьяново")

        self.assertEqual(client.calls[0]["prompt"], "раки и Лукьяново")


def _voice_message_update(file_id: str = "voice-1", duration=4) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "voice": {"file_id": file_id, "duration": duration},
        }
    }


def _voice_bot(phrase: str):
    bot, generator = _dialog_bot(
        fetcher=_FakeFetcher(content=b"OggS"),
        transcriber=lambda audio, filename="voice.ogg": phrase,
    )
    return bot, generator


def _idea_env():
    """Патчи путей «идея → черновик»: без базы знаний и проверок ниши."""
    stack = ExitStack()
    stack.enter_context(
        patch("rag_assistant.bot.handlers.foreign_niche_markers", return_value=())
    )
    stack.enter_context(
        patch(
            "rag_assistant.bot.handlers.assess_request_coverage",
            return_value=SimpleNamespace(covered=True),
        )
    )
    return stack


def _visual_bot(*, rows=None, visual_gate: bool = True):
    generator = _RecordingGenerator()
    if rows is None:
        tomorrow = project_today() + timedelta(days=1)
        rows = [
            _plan_row_for("plan-tomorrow", tomorrow.isoformat(), "Тема на завтра")
        ]
    bot = TelegramBot(
        writer_factory=lambda: _FakeWriter(rows),
        post_generator_factory=lambda: generator,
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        visual_gate=visual_gate,
        media_resolver_factory=lambda: _FakeResolver(),
        image_generator_factory=lambda draft, crop_story=False: SimpleNamespace(
            path=Path(tempfile.gettempdir()) / "gen.png",
            model="gpt-image-2",
            size="1024x1536",
            variant=1,
        ),
        allowed_user_ids=(USER_ID,),
    )
    return bot, generator


class VoiceModeLocationTests(unittest.TestCase):
    """Голос: режим и локация из фразы (пункт 4)."""

    PHRASE = "Сделай пост на завтра про раков"

    def test_post_phrase_switches_mode_in_any_current_mode(self) -> None:
        for mode in ("ideas", "draft", "quick"):
            with self.subTest(mode=mode):
                bot, generator = _voice_bot(self.PHRASE)
                bot.handle(_cb(f"mode:{mode}"))
                bot.handle(_cb("loc:TK"))
                with _env(), _idea_env():
                    messages = bot.handle(_voice_message_update())
                texts = "\n".join(message.text for message in messages)
                self.assertNotIn("Сначала выберите режим и локацию", texts)
                session = bot._sessions.get(CHAT_ID)
                self.assertEqual(session.mode, "post")
                self.assertEqual(session.location_id, "TK")
                self.assertEqual(len(generator.calls), 1)

    def test_post_phrase_without_mode_asks_location_not_mode(self) -> None:
        bot, generator = _voice_bot(self.PHRASE)
        with _env(), _idea_env():
            messages = bot.handle(_voice_message_update())

        texts = "\n".join(message.text for message in messages)
        self.assertNotIn("Сначала выберите режим и локацию", texts)
        self.assertIn("Выберите локацию", texts)
        self.assertIn("loc:TK", str(messages[-1].reply_markup))
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.mode, "post")
        self.assertIsNone(session.location_id)
        self.assertEqual(generator.calls, [])

        bot.handle(_cb("loc:TK"))
        with _env(), _idea_env():
            bot.handle(_voice_message_update())
        self.assertEqual(len(generator.calls), 1)

    def test_location_clarification_last_one_wins(self) -> None:
        bot, generator = _voice_bot(
            "Для Лукьянова, точнее Скрипова нам нужен пост про раков на завтра"
        )
        bot.handle(_cb("mode:ideas"))
        bot.handle(_cb("loc:TK"))
        with _env(), _idea_env():
            messages = bot.handle(_voice_message_update())

        texts = "\n".join(message.text for message in messages)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.location_id, "ZH_S")
        self.assertEqual(session.mode, "post")
        self.assertIn("Скрипово", texts)
        self.assertEqual(len(generator.calls), 1)
        self.assertEqual(generator.calls[0]["location_id"], "ZH_S")

    def test_zh_without_village_asks_village(self) -> None:
        bot, generator = _voice_bot(
            "Сделай пост на завтра про раков в жидкий хлеб"
        )
        bot.handle(_cb("mode:ideas"))
        bot.handle(_cb("loc:TK"))
        with _env(), _idea_env():
            messages = bot.handle(_voice_message_update())

        self.assertEqual(messages[1].text, VOICE_LOCATION_AMBIGUOUS_TEXT)
        self.assertEqual(bot._sessions.get(CHAT_ID).mode, "post")
        self.assertEqual(generator.calls, [])


class VisualToDraftTests(unittest.TestCase):
    """«Сделай/подготовь/сформируй визуал» — действие над текущим черновиком."""

    @staticmethod
    def _open_post(bot) -> None:
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))

    def _make_draft(self, bot) -> None:
        self._open_post(bot)
        with _env():
            bot.handle(_msg("на завтра"))
            bot.handle(_msg("предоставлю материалы"))

    def test_visual_request_without_draft_asks_for_draft(self) -> None:
        bot, generator = _visual_bot(visual_gate=False)
        self._open_post(bot)
        with _env():
            messages = bot.handle(_msg("Подготовь визуал к этому посту"))

        self.assertEqual(messages[0].text, VISUAL_NEEDS_DRAFT_TEXT)
        self.assertEqual(generator.calls, [])

    def test_visual_request_works_on_current_draft_without_new_draft(self) -> None:
        bot, generator = _visual_bot()
        self._make_draft(bot)
        self.assertEqual(len(generator.calls), 1)
        draft = bot._sessions.get(CHAT_ID).pending_post

        with _env():
            question = bot.handle(
                _msg("Сделай визуал к посту на завтра про раков для Лукьянова")
            )
        self.assertIn(VISUAL_QUESTION_TEXT, question[0].text)
        self.assertIn("visual:own", _button_data(question[0].reply_markup))
        self.assertEqual(len(generator.calls), 1)
        self.assertEqual(
            bot._sessions.get(CHAT_ID).pending_post.publication_id,
            draft.publication_id,
        )

        with _env():
            applied = bot.handle(_msg("предоставлю материалы"))

        self.assertIn(VISUAL_OWN_TEXT, applied[0].text)
        self.assertEqual(len(generator.calls), 1)
        self.assertEqual(
            bot._sessions.get(CHAT_ID).pending_post.publication_id,
            draft.publication_id,
        )

    def test_prepare_visual_for_this_post_asks_visual_question(self) -> None:
        bot, generator = _visual_bot()
        self._make_draft(bot)

        with _env():
            messages = bot.handle(_msg("Подготовь визуал к этому посту"))

        self.assertIn(VISUAL_QUESTION_TEXT, messages[0].text)
        self.assertIn("visual:bank", _button_data(messages[0].reply_markup))
        self.assertEqual(len(generator.calls), 1)

    def test_approve_with_visual_does_visual_first_then_approves(self) -> None:
        bot, generator = _visual_bot()
        self._make_draft(bot)
        approved: list = []

        with _env(), patch(
            "rag_assistant.bot.handlers.approve_post",
            side_effect=lambda draft, writer, **kwargs: (
                approved.append(draft) or {"publication_id": "pub-test"}
            ),
        ):
            question = bot.handle(
                _msg("Черновик утверждаю, нужно сформировать визуал")
            )
            self.assertIn(VISUAL_QUESTION_TEXT, question[0].text)
            self.assertEqual(approved, [])
            self.assertEqual(len(generator.calls), 1)

            applied = bot.handle(_msg("предоставлю материалы"))

        texts = "\n".join(message.text for message in applied)
        self.assertIn(VISUAL_OWN_TEXT, texts)
        self.assertIn("Пост утверждён", texts)
        self.assertEqual(len(approved), 1)
        self.assertEqual(len(generator.calls), 1)


class VisualQuestionOrderTests(unittest.TestCase):
    """Порядок вопроса о визуале и повторное «Перегенерировать» (пункт 10)."""

    @staticmethod
    def _open_post(bot) -> None:
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))

    def test_visual_question_comes_before_draft(self) -> None:
        bot, generator = _visual_bot()
        self._open_post(bot)

        with _env():
            question = bot.handle(_msg("на завтра"))
            self.assertTrue(question)
            self.assertIn(VISUAL_QUESTION_TEXT, question[0].text)
            for message in question:
                self.assertNotIn("Черновик поста", message.text)
            self.assertEqual(generator.calls, [])

            answer = bot.handle(_msg("предоставлю материалы"))

        self.assertIn("Черновик поста", answer[0].text)
        self.assertEqual(len(generator.calls), 1)

    def test_repeated_regen_does_not_reask_visual_or_duplicate(self) -> None:
        bot, generator = _visual_bot()
        self._open_post(bot)
        with _env():
            bot.handle(_msg("на завтра"))
            bot.handle(_msg("предоставлю материалы"))
        self.assertEqual(len(generator.calls), 1)

        with _env():
            first = bot.handle(_cb("post:regen"))
            second = bot.handle(_cb("post:regen"))

        for messages in (first, second):
            texts = "\n".join(message.text for message in messages)
            self.assertIn("Черновик поста", texts)
            self.assertNotIn(VISUAL_QUESTION_TEXT, texts)
            markup = str(messages[0].reply_markup)
            for data in ("visual:own", "visual:bank", "visual:brief"):
                self.assertNotIn(data, markup)
            self.assertEqual(texts.count("Черновик поста"), 1)

        # Каждое нажатие — ровно одна перегенерация, лишних дублей нет.
        self.assertEqual(len(generator.calls), 3)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.pending_post_plan["plan_id"], "plan-tomorrow")
        self.assertTrue(session.awaiting_post_confirmation)
        self.assertEqual(
            session.pending_post.date, generator.calls[-1]["date"]
        )


class StaleDraftTests(unittest.TestCase):
    """Устаревший черновик при смене режима и локации (пункт 11)."""

    def _make_zh_draft(self, bot, generator) -> str:
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:ZH_L"))
        with _env(), _idea_env():
            messages = bot.handle(_msg("пост про раков"))
        self.assertEqual(len(generator.calls), 1)
        self.assertIn("Черновик поста", messages[0].text)
        draft = bot._sessions.get(CHAT_ID).pending_post
        self.assertEqual(draft.location_id, "ZH_L")
        return draft.publication_id

    def test_mode_and_location_change_resets_draft_for_new_request(self) -> None:
        bot, generator = _dialog_bot()
        old_pub = self._make_zh_draft(bot, generator)

        switch = bot.handle(_cb("mode:post"))
        self.assertIn(
            f"Черновик {old_pub} не утверждён и сброшен",
            "\n".join(message.text for message in switch),
        )
        session = bot._sessions.get(CHAT_ID)
        self.assertIsNone(session.pending_post)
        self.assertIsNone(session.pending_post_plan)
        self.assertIsNone(session.pending_post_report)
        self.assertIsNone(session.pending_post_path)
        self.assertFalse(session.awaiting_post_confirmation)
        self.assertFalse(session.pending_visual_approve)
        self.assertEqual(session.mode, "post")
        self.assertIsNone(bot._visual_states.get(CHAT_ID))

        # Повторная смена режима не предупреждает второй раз.
        again = bot.handle(_cb("mode:post"))
        self.assertNotIn(
            "не утверждён и сброшен", "\n".join(m.text for m in again)
        )

        bot.handle(_cb("loc:TK"))
        with _freeze_today(FROZEN_EVENING_MSK), _env():
            messages = bot.handle(_msg("по плану на завтра"))

        self.assertEqual(len(generator.calls), 2)
        row = generator.calls[-1]
        self.assertEqual(row["location_id"], "TK")
        self.assertEqual(row["date"], "2026-12-18")
        self.assertEqual(row["plan_id"], "plan-tomorrow")
        self.assertIn("Черновик поста", messages[0].text)
        self.assertIn("Дата: 2026-12-18", messages[0].text)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.pending_post.location_id, "TK")
        self.assertEqual(session.pending_post.date, "2026-12-18")

    def test_location_change_resets_draft_with_warning(self) -> None:
        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _freeze_today(FROZEN_EVENING_MSK), _env():
            bot.handle(_msg("на завтра"))
        old_pub = bot._sessions.get(CHAT_ID).pending_post.publication_id

        switched = bot.handle(_cb("loc:ZH_L"))

        self.assertIn(
            f"Черновик {old_pub} не утверждён и сброшен",
            "\n".join(message.text for message in switched),
        )
        session = bot._sessions.get(CHAT_ID)
        self.assertIsNone(session.pending_post)
        self.assertEqual(session.location_id, "ZH_L")
        self.assertIsNone(bot._visual_states.get(CHAT_ID))

    def test_date_phrase_with_active_draft_is_new_request(self) -> None:
        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _freeze_today(FROZEN_EVENING_MSK), _env():
            bot.handle(_msg("на завтра"))
            first_pub = bot._sessions.get(CHAT_ID).pending_post.publication_id
            self.assertEqual(len(generator.calls), 1)

            edited = bot.handle(_msg("перепиши короче"))
            self.assertIn("Черновик готов", edited[0].text)
            self.assertEqual(len(generator.calls), 1)

            messages = bot.handle(_msg("на 19 декабря"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn(f"Черновик {first_pub} не утверждён и сброшен", texts)
        self.assertEqual(len(generator.calls), 2)
        self.assertEqual(generator.calls[-1]["date"], "2026-12-19")
        self.assertEqual(
            bot._sessions.get(CHAT_ID).pending_post.date, "2026-12-19"
        )


class VisualRequestModeTests(unittest.TestCase):
    """Просьба о визуале раньше названия режима (пункт 12)."""

    def test_voice_visual_request_does_not_switch_mode(self) -> None:
        for phrase in (
            "Сделай визуал к готовому посту",
            "Подготовь визуал к готовому посту на завтра",
        ):
            with self.subTest(phrase=phrase):
                bot, _generator = _voice_bot(phrase)
                bot.handle(_cb("mode:ideas"))
                bot.handle(_cb("loc:TK"))
                with _env():
                    messages = bot.handle(_voice_message_update())
                session = bot._sessions.get(CHAT_ID)
                self.assertEqual(session.mode, "ideas")
                texts = "\n".join(message.text for message in messages)
                self.assertIn(VISUAL_NEEDS_DRAFT_TEXT, texts)

    def test_text_visual_request_does_not_switch_mode(self) -> None:
        bot, generator = _visual_bot()
        bot.handle(_cb("mode:ideas"))
        bot.handle(_cb("loc:TK"))

        with _env():
            messages = bot.handle(_msg("Сделай визуал к готовому посту"))

        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.mode, "ideas")
        self.assertIn(VISUAL_NEEDS_DRAFT_TEXT, messages[0].text)
        self.assertEqual(generator.calls, [])


class ApprovedVisualTests(unittest.TestCase):
    """Визуал к последнему утверждённому посту (пункт 13)."""

    def test_visual_for_last_approved_post_updates_draft_json(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        saved: list = []

        def save(draft):
            saved.append(draft)
            return real_save_post_draft(draft, directory=Path(directory.name))

        bot, generator = _visual_bot()
        with _env(), patch(
            "rag_assistant.bot.handlers.save_post_draft", side_effect=save
        ):
            bot.handle(_cb("mode:post"))
            bot.handle(_cb("loc:TK"))
            bot.handle(_msg("на завтра"))
            bot.handle(_msg("подготовить визуал самому"))
        draft = bot._sessions.get(CHAT_ID).pending_post
        self.assertEqual(draft.visual_source, "brief")
        pub_id = draft.publication_id

        with _env(), patch(
            "rag_assistant.bot.handlers.save_post_draft", side_effect=save
        ), patch(
            "rag_assistant.bot.handlers.approve_post",
            side_effect=lambda approved, writer, **kwargs: {
                "publication_id": approved.publication_id
            },
        ) as approve:
            approved = bot.handle(_msg("утверждаю"))

        self.assertIn("Пост утверждён", approved[0].text)
        self.assertEqual(approve.call_count, 1)
        session = bot._sessions.get(CHAT_ID)
        self.assertIsNotNone(session.last_approved)
        self.assertEqual(session.last_approved["publication_id"], pub_id)
        self.assertEqual(session.last_approved["location_id"], "TK")

        with _env(), patch(
            "rag_assistant.bot.handlers.save_post_draft", side_effect=save
        ):
            question = bot.handle(_msg("Сделай визуал к посту"))
            self.assertIn(VISUAL_QUESTION_TEXT, question[0].text)
            applied = bot.handle(_msg("предоставлю материалы"))

        self.assertIn(VISUAL_OWN_TEXT, applied[0].text)
        self.assertEqual(approve.call_count, 1)
        self.assertEqual(len(generator.calls), 1)
        payload = json.loads(
            (Path(directory.name) / f"{pub_id}.json").read_text(encoding="utf-8")
        )
        self.assertEqual(payload["visual_source"], "user")
        self.assertEqual(payload["visual_paths"], [])
        self.assertEqual(payload["publication_id"], pub_id)
        self.assertEqual(payload["title"], draft.title)

    def test_visual_request_without_draft_or_approved_asks_draft(self) -> None:
        bot, _generator = _visual_bot(visual_gate=False)
        bot.handle(_cb("mode:post"))

        with _env():
            messages = bot.handle(_msg("Сделай визуал к посту"))

        self.assertEqual(messages[0].text, VISUAL_NEEDS_DRAFT_TEXT)


class DeferredRequestTests(unittest.TestCase):
    """Запрос не теряется при выборе локации (пункт 14)."""

    def test_voice_request_runs_after_location_button(self) -> None:
        bot, generator = _voice_bot("Сделай пост про раков на завтра")
        bot.handle(_cb("mode:ideas"))
        with _env(), _idea_env():
            ask = bot.handle(_voice_message_update())

        self.assertIn("Выберите локацию", "\n".join(m.text for m in ask))
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(
            session.deferred_request, "Сделай пост про раков на завтра"
        )
        self.assertEqual(generator.calls, [])

        with _env(), _idea_env():
            messages = bot.handle(_cb("loc:ZH_L"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn("Черновик поста", texts)
        self.assertEqual(len(generator.calls), 1)
        self.assertEqual(generator.calls[0]["location_id"], "ZH_L")
        session = bot._sessions.get(CHAT_ID)
        self.assertIsNone(session.deferred_request)
        self.assertEqual(session.location_id, "ZH_L")

    def test_zh_ambiguity_waits_for_village_and_then_runs(self) -> None:
        bot, generator = _voice_bot("Сделай пост про раков на завтра в жидкий хлеб")
        bot.handle(_cb("mode:ideas"))
        with _env(), _idea_env():
            ask = bot.handle(_voice_message_update())

        self.assertEqual(ask[1].text, VOICE_LOCATION_AMBIGUOUS_TEXT)
        self.assertEqual(
            bot._sessions.get(CHAT_ID).deferred_request,
            "Сделай пост про раков на завтра в жидкий хлеб",
        )

        with _env(), _idea_env():
            messages = bot.handle(_cb("loc:ZH_S"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn("Черновик поста", texts)
        self.assertEqual(len(generator.calls), 1)
        self.assertEqual(generator.calls[0]["location_id"], "ZH_S")


    def test_text_request_runs_after_location_button(self) -> None:
        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:post"))
        with _freeze_today(FROZEN_EVENING_MSK), _env():
            ask = bot.handle(_msg("на завтра"))
            self.assertIn("Выберите локацию", ask[0].text)
            self.assertEqual(
                bot._sessions.get(CHAT_ID).deferred_request, "на завтра"
            )
            picked = bot.handle(_cb("loc:TK"))

        texts = "\n".join(message.text for message in picked)
        self.assertIn("Черновик поста", texts)
        self.assertIn("Дата: 2026-12-18", texts)
        self.assertEqual(len(generator.calls), 1)


class StaleVisualButtonTests(unittest.TestCase):
    """Устаревшая кнопка визуала (пункт 15)."""

    def test_repeated_visual_own_says_already_chosen(self) -> None:
        bot, generator = _visual_bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            question = bot.handle(_msg("на завтра"))
            self.assertIn(VISUAL_QUESTION_TEXT, question[0].text)
            draft = bot.handle(_cb("visual:own"))
        self.assertIn("Черновик поста", draft[0].text)
        self.assertEqual(len(generator.calls), 1)
        publication_id = bot._sessions.get(CHAT_ID).pending_post.publication_id

        with _env():
            again = bot.handle(_cb("visual:own"))

        self.assertEqual(again[0].text, VISUAL_ALREADY_CHOSEN_TEXT)
        self.assertEqual(again[0].text, "Визуал для этого поста уже выбран")
        self.assertEqual(len(generator.calls), 1)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.pending_post.publication_id, publication_id)
        self.assertEqual(session.pending_post.visual_source, "user")
        self.assertIsNotNone(bot._visual_states.get(CHAT_ID))


class ApprovedPostLifetimeTests(unittest.TestCase):
    """Пункт 16: last_approved переживает смену режима/локации и меню."""

    def _approve_last_post(self):
        bot, generator = _visual_bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            bot.handle(_msg("на завтра"))
            bot.handle(_msg("предоставлю материалы"))
        with _env(), patch(
            "rag_assistant.bot.handlers.approve_post",
            side_effect=lambda draft, writer, **kwargs: {
                "publication_id": draft.publication_id
            },
        ):
            approved = bot.handle(_msg("утверждаю"))
        self.assertIn("Пост утверждён", approved[0].text)
        session = bot._sessions.get(CHAT_ID)
        self.assertIsNotNone(session.last_approved)
        return bot, generator, session

    def test_last_approved_survives_mode_and_location_change(self) -> None:
        bot, _generator, session = self._approve_last_post()
        self.assertEqual(session.last_approved["location_id"], "TK")

        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:ZH_L"))
        with _env():
            messages = bot.handle(_msg("Сделай визуал к готовому посту"))

        self.assertIn(VISUAL_QUESTION_TEXT, messages[0].text)
        self.assertEqual(session.last_approved["location_id"], "TK")

    def test_last_approved_survives_menu_open(self) -> None:
        bot, _generator, _session = self._approve_last_post()

        bot.handle(_cb("menu"))
        with _env():
            messages = bot.handle(_msg("Сделай визуал к готовому посту"))

        self.assertIn(VISUAL_QUESTION_TEXT, messages[0].text)

    def test_last_approved_expires_after_25_hours(self) -> None:
        bot, _generator, session = self._approve_last_post()
        session.last_approved["approved_at"] = (
            datetime.now(timezone.utc) - timedelta(hours=25)
        ).isoformat()

        with _env():
            messages = bot.handle(_msg("Сделай визуал к готовому посту"))

        self.assertEqual(messages[0].text, VISUAL_NEEDS_DRAFT_TEXT)
        self.assertIsNone(session.last_approved)


class ApprovedDateBeforeVisualTests(unittest.TestCase):
    """Пункт 17: «уже утверждён» раньше вопроса о визуале."""

    def test_approved_date_reported_without_visual_question(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        draft = valid_post_tk(
            plan_id="plan-approved",
            date="2026-12-19",
            topic="Утверждённая тема",
            title="Утверждённая тема",
        )
        real_save_post_draft(draft, directory=Path(directory.name))
        row = dict(
            _plan_row_for("plan-approved", "2026-12-19", "Утверждённая тема")
        )
        row["status"] = "approved"
        row["publication_id"] = draft.publication_id
        bot, _generator = _visual_bot(rows=[row])
        moment = datetime(2026, 12, 18, 16, 9, tzinfo=timezone.utc)

        with patch(
            "rag_assistant.bot.handlers.POST_DRAFTS_DIR", Path(directory.name)
        ), _freeze_today(moment), _env():
            bot.handle(_cb("mode:post"))
            bot.handle(_cb("loc:TK"))
            messages = bot.handle(_msg("На завтра"))

            self.assertIn("уже утверждён", messages[0].text)
            self.assertNotIn(VISUAL_QUESTION_TEXT, messages[0].text)
            markup = str(messages[0].reply_markup)
            for data in (
                "post:other_date",
                "post:approved_visual",
                "post:new_date",
            ):
                self.assertIn(data, markup)

            question = bot.handle(_cb("post:approved_visual"))

        self.assertIn(VISUAL_QUESTION_TEXT, question[0].text)


class MedicalClaimGateTests(unittest.TestCase):
    """Пункт 20: медицинские обещания без подтверждения — rejected."""

    def _validate(self, text: str, facts):
        from quality_fixtures import (
            PLAN_ZH,
            good_judge,
            plan_row,
            valid_post_zh,
        )

        from rag_assistant.content.quality_gate import validate_post_draft

        return validate_post_draft(
            valid_post_zh(text=text),
            plan_row=plan_row(PLAN_ZH),
            facts=facts,
            judge=good_judge,
            today=date(2026, 12, 1),
        )

    def test_cold_help_claim_is_rejected(self) -> None:
        from quality_fixtures import ZH_TEXT, facts_zh

        report = self._validate(
            f"{ZH_TEXT} Наш напиток помогает при простудах.", facts_zh()
        )

        self.assertEqual(report.decision, "rejected")
        codes = {(issue.code, issue.severity) for issue in report.issues}
        self.assertIn(("medical_claim", "error"), codes)

    def test_antiseptic_claim_is_rejected(self) -> None:
        from quality_fixtures import ZH_TEXT, facts_zh

        report = self._validate(
            f"{ZH_TEXT} Эвкалиптовый веник известен антисептическими свойствами.",
            facts_zh(),
        )

        self.assertEqual(report.decision, "rejected")
        codes = {issue.code for issue in report.issues}
        self.assertIn("medical_claim", codes)

    def test_plain_broom_price_is_approved(self) -> None:
        from dataclasses import replace

        from quality_fixtures import ZH_TEXT, facts_zh

        facts = replace(
            facts_zh(),
            products=(
                *facts_zh().products,
                {
                    "entity_name": "Веник для бани берёзовый",
                    "price_value": 550,
                    "category": "веники",
                },
            ),
        )
        report = self._validate(f"{ZH_TEXT} Берёзовый веник, 550 ₽.", facts)

        self.assertEqual(report.decision, "approve")
        codes = {issue.code for issue in report.issues}
        self.assertNotIn("medical_claim", codes)


class GenerateImageButtonTests(unittest.TestCase):
    """Пункт 22: «Сгенерировать картинку» вызывает реальную генерацию."""

    def _make_bot(self, image_generator):
        today = project_today()
        tomorrow = today + timedelta(days=1)
        rows = [
            {
                "plan_id": "plan-22",
                "location_id": "TK",
                "period_start": tomorrow.isoformat(),
                "period_end": tomorrow.isoformat(),
                "date": tomorrow.isoformat(),
                "day_of_week": "Пятница",
                "format": "Пост",
                "topic": "Тема плана",
                "idea": "Идея",
                "free_slots": "",
                "status": "draft",
                "publication_id": "",
                "notes": "",
            }
        ]
        generator = _RecordingGenerator()
        bot = TelegramBot(
            writer_factory=lambda: _FakeWriter(rows),
            post_generator_factory=lambda: generator,
            facts_factory=lambda location_id, platform="Telegram": facts_tk(),
            visual_gate=True,
            media_resolver_factory=lambda: _FakeResolver(),
            image_generator_factory=image_generator,
            allowed_user_ids=(USER_ID,),
        )
        return bot, generator

    def _open_template_miss(self, bot) -> None:
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            bot.handle(_msg("на завтра"))
            miss = bot.handle(_cb("visual:bank"))
        self.assertTrue(
            any("Шаблон в медиабанке не найден" in message.text for message in miss)
        )

    def test_generate_button_generates_after_visual_state_lost(self) -> None:
        calls: list[str] = []

        def image_generator(draft, crop_story=False):
            calls.append(draft.publication_id)
            return SimpleNamespace(
                path=Path(tempfile.gettempdir()) / "gen-22.png",
                model="gpt-image-2",
                size="1024x1536",
                variant=1,
            )

        bot, _generator = self._make_bot(image_generator)
        self._open_template_miss(bot)
        # Перезапуск процесса или истечение TTL визуала: снимок состояния
        # потерян, а черновик в сессии остался.
        bot._visual_states.clear(CHAT_ID)

        with _env():
            generated = bot.handle(_cb("visual:generate"))

        from rag_assistant.bot.handlers import VISUAL_BRIEF_TEXT

        self.assertEqual(len(calls), 1)
        self.assertIn("Картинка сгенерирована", generated[0].text)
        self.assertTrue(generated[0].photo_paths)
        self.assertNotIn(VISUAL_BRIEF_TEXT, generated[0].text)

    def test_generation_error_is_shown_as_text(self) -> None:
        from rag_assistant.bot.handlers import VISUAL_BRIEF_TEXT
        from rag_assistant.content.visuals import VisualError

        def failing_generator(draft, crop_story=False):
            raise VisualError("нет доступа к модели изображений")

        bot, _generator = self._make_bot(failing_generator)
        self._open_template_miss(bot)

        with _env():
            messages = bot.handle(_cb("visual:generate"))

        self.assertEqual(len(messages), 1)
        self.assertIn("Не удалось сгенерировать картинку: ", messages[0].text)
        self.assertIn("нет доступа к модели изображений", messages[0].text)
        self.assertNotIn(VISUAL_BRIEF_TEXT, messages[0].text)
        session = bot._sessions.get(CHAT_ID)
        self.assertNotEqual(
            getattr(session.pending_post, "visual_source", ""), "generated"
        )


class SecondPostOnApprovedDateTests(unittest.TestCase):
    """Пункт 24: «Новый пост на эту дату» — второй пост с подтверждением."""

    def _make_bot(self, generator=None):
        today = project_today()
        tomorrow = today + timedelta(days=1)
        row = {
            "plan_id": "plan-TK-approved",
            "location_id": "TK",
            "period_start": tomorrow.isoformat(),
            "period_end": tomorrow.isoformat(),
            "date": tomorrow.isoformat(),
            "day_of_week": "Пятница",
            "format": "Пост",
            "topic": "Утверждённая тема",
            "idea": "Идея",
            "free_slots": "",
            "status": "approved",
            "publication_id": "pub-old-approved",
            "notes": "",
        }
        generator = generator or _RecordingGenerator()
        bot = TelegramBot(
            writer_factory=lambda: _FakeWriter([row]),
            post_generator_factory=lambda: generator,
            facts_factory=lambda location_id, platform="Telegram": facts_tk(),
            visual_gate=True,
            media_resolver_factory=lambda: _FakeResolver(),
            allowed_user_ids=(USER_ID,),
        )
        return bot, generator, tomorrow

    def _open_occupied_date(self, bot) -> None:
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            occupied = bot.handle(_msg("на завтра"))
        self.assertIn("уже утверждён", occupied[0].text)

    def test_new_date_creates_second_draft_without_no_plan_text(self) -> None:
        calls: list[dict] = []

        def generator(plan_row, **kwargs):
            calls.append({"row": dict(plan_row), "kwargs": dict(kwargs)})
            return valid_post_tk(
                plan_id=plan_row.get("plan_id", ""),
                date=plan_row.get("date", ""),
                location_id=plan_row.get("location_id", "TK"),
                topic=plan_row.get("topic", "Тема"),
                title=plan_row.get("topic", "Тема"),
            )

        bot, _generator, tomorrow = self._make_bot(generator)
        self._open_occupied_date(bot)

        with _env():
            created = bot.handle(_cb("post:new_date"))
            repeated = bot.handle(_cb("post:new_date"))

        self.assertEqual(len(created), 1)
        self.assertIn("Черновик поста", created[0].text)
        self.assertIn(f"Дата: {tomorrow.isoformat()}", created[0].text)
        self.assertNotIn("строки плана нет", created[0].text)
        self.assertNotIn("строки плана нет", repeated[0].text)
        self.assertNotIn("не в статусе draft", created[0].text)
        self.assertEqual(len(calls), 2)
        # Реальная генерация разрешена именно для утверждённой строки плана.
        self.assertEqual(calls[0]["row"]["status"], "approved")
        self.assertTrue(calls[0]["kwargs"]["allow_approved_date"])
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.pending_post.date, tomorrow.isoformat())
        self.assertNotEqual(session.pending_post.publication_id, "pub-old-approved")

    def test_confirm_writes_second_publication_without_relinking_plan(self) -> None:
        bot, _generator, tomorrow = self._make_bot()
        self._open_occupied_date(bot)
        with _env():
            bot.handle(_cb("post:new_date"))
            with patch(
                "rag_assistant.bot.handlers.approve_post",
                side_effect=lambda draft, writer, **kwargs: {
                    "publication_id": draft.publication_id
                },
            ) as approve:
                question = bot.handle(_cb("post:approve"))
                self.assertEqual(len(question), 1)
                self.assertIn(
                    "На эту дату уже есть утверждённый пост pub-old-approved",
                    question[0].text,
                )
                self.assertIn("Создать второй?", question[0].text)
                markup = str(question[0].reply_markup)
                self.assertIn("post:second_yes", markup)
                self.assertIn("post:second_cancel", markup)
                self.assertEqual(approve.call_count, 0)
                done = bot.handle(_cb("post:second_yes"))

        self.assertEqual(approve.call_count, 1)
        draft = approve.call_args.args[0]
        self.assertNotEqual(draft.publication_id, "pub-old-approved")
        self.assertEqual(draft.date, tomorrow.isoformat())
        self.assertIn(f"Пост утверждён: {draft.publication_id}", done[0].text)
        self.assertFalse(approve.call_args.kwargs.get("link_plan", True))

    def test_cancel_writes_nothing(self) -> None:
        bot, _generator, tomorrow = self._make_bot()
        self._open_occupied_date(bot)
        with _env():
            bot.handle(_cb("post:new_date"))
            with patch("rag_assistant.bot.handlers.approve_post") as approve:
                bot.handle(_cb("post:approve"))
                cancelled = bot.handle(_cb("post:second_cancel"))

        self.assertEqual(approve.call_count, 0)
        self.assertIn("В таблицу ничего не записано", cancelled[0].text)
        session = bot._sessions.get(CHAT_ID)
        self.assertIsNotNone(session.pending_post)
        self.assertEqual(session.pending_post.date, tomorrow.isoformat())


class CheckModeMedicalClaimTests(unittest.TestCase):
    """Пункт 25: «Проверка текста» применяет medical_claim к присланному тексту."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self._counter = 0

    def _check(self, facts, text: str, answer: str):
        from rag_assistant.cache import SQLiteAnswerCache
        from rag_assistant.content import assistant as assistant_module
        from rag_assistant.content.assistant import ContentAssistant
        from rag_assistant.content.registry import ContentRegistry

        self._counter += 1
        directory = Path(self._temporary.name)
        assistant = ContentAssistant(
            cache=SQLiteAnswerCache(directory / f"cache-{self._counter}.sqlite3"),
            chat=lambda system, request, temperature: answer,
            system_prompt="Ты контент-ассистент. Работай только по базе знаний.",
            registry=ContentRegistry(directory / f"registry-{self._counter}.sqlite3"),
        )
        with patch.object(assistant_module, "collect_facts", lambda *a, **k: facts):
            return assistant.check(facts.location_id, text)

    def test_medical_claim_text_requires_fix(self) -> None:
        from quality_fixtures import facts_zh

        text = (
            "Эвкалиптовый веник — помощник в борьбе с простудами. "
            "Он известен антисептическими свойствами и помогает "
            "очистить дыхательные пути."
        )
        answer = (
            "| Проблема | Фрагмент | Как исправить | Критичность |\n"
            "| --- | --- | --- | --- |\n"
            "| Медицинское обещание | «антисептическими свойствами» | Убрать | Высокая |"
        )

        reply = self._check(facts_zh(), text, answer)

        self.assertEqual(reply.status, "Требует правки")
        self.assertIn("medical_claim", {issue.code for issue in reply.issues})
        rendered = reply.render()
        self.assertIn("Требует правки", rendered)
        self.assertIn("Замечания проверки", rendered)

    def test_plain_broom_price_is_ready_without_false_warnings(self) -> None:
        from dataclasses import replace

        from quality_fixtures import facts_zh

        facts = replace(
            facts_zh(),
            products=(
                *facts_zh().products,
                {
                    "entity_name": "Веник для бани берёзовый",
                    "price_value": 550,
                    "category": "веники",
                },
            ),
        )
        answer = (
            "| Проблема | Фрагмент | Как исправить | Критичность |\n"
            "| --- | --- | --- | --- |\n"
            "| Нет замечаний | «аромат берёзы» | — | Низкая |"
        )

        reply = self._check(facts, "Берёзовый веник, 550 ₽.", answer)

        self.assertEqual(reply.status, "Готов к проверке")
        self.assertNotIn("medical_claim", {issue.code for issue in reply.issues})
        self.assertNotIn("не найдено в базе знаний", reply.render())


class _LinkWriter(_FakeWriter):
    """Писатель с фиксацией публикаций и связей листа 12."""

    def __init__(self, rows=None) -> None:
        super().__init__(rows)
        self.publications: list[dict] = []
        self.links: list[tuple] = []

    def append_publication(self, record):
        self.publications.append(dict(record))
        return SimpleNamespace(created=(record["publication_id"],))

    def update_plan_link(self, plan_id, date, topic, publication_id, status):
        self.links.append((plan_id, date, topic, publication_id, status))
        return True


def _freeze_day(day: date):
    return patch(
        "rag_assistant.bot.handlers.project_today",
        side_effect=lambda now=None: day,
    )


def _idea_date_bot(rows=None):
    writer = _LinkWriter(rows or [])
    generator = _RecordingGenerator()
    bot = TelegramBot(
        writer_factory=lambda: writer,
        post_generator_factory=lambda: generator,
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        visual_gate=False,
        allowed_user_ids=(USER_ID,),
    )
    return bot, generator, writer


class IdeaPostDateTests(unittest.TestCase):
    """Пункт 31: дата из идеи попадает в черновик, лист 11 и связывание."""

    def test_idea_tomorrow_uses_tomorrow_date(self) -> None:
        bot, generator, _writer = _idea_date_bot()
        with _freeze_day(date(2026, 12, 18)), _env(), _idea_env():
            bot.handle(_cb("mode:post"))
            bot.handle(_cb("loc:TK"))
            messages = bot.handle(_msg("Пост про акции на завтра"))

        self.assertEqual(len(generator.calls), 1)
        self.assertEqual(generator.calls[0]["date"], "2026-12-19")
        self.assertEqual(bot._sessions.get(CHAT_ID).pending_post.date, "2026-12-19")
        self.assertIn("Дата: 2026-12-19", messages[0].text)

    def test_idea_without_date_uses_today(self) -> None:
        bot, generator, _writer = _idea_date_bot()
        with _freeze_day(date(2026, 12, 18)), _env(), _idea_env():
            bot.handle(_cb("mode:post"))
            bot.handle(_cb("loc:TK"))
            messages = bot.handle(_msg("Пост про акции"))

        self.assertEqual(generator.calls[0]["date"], "2026-12-18")
        self.assertIn("Дата: 2026-12-18", messages[0].text)

    def test_idea_date_phrases_are_parsed(self) -> None:
        cases = (
            ("Пост про акции послезавтра", "2026-12-20"),
            ("Пост про акции на 25 декабря", "2026-12-25"),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                bot, generator, _writer = _idea_date_bot()
                with _freeze_day(date(2026, 12, 18)), _env(), _idea_env():
                    bot.handle(_cb("mode:post"))
                    bot.handle(_cb("loc:TK"))
                    bot.handle(_msg(text))
                self.assertEqual(generator.calls[0]["date"], expected)

    def test_approve_links_plan_row_on_idea_date_only(self) -> None:
        from rag_assistant.content import sheet_writer

        rows = [
            _plan_row_for("plan-18", "2026-12-18", "Тема 18"),
            _plan_row_for("plan-19", "2026-12-19", "Тема 19"),
        ]
        bot, _generator, writer = _idea_date_bot(rows)
        with _freeze_day(date(2026, 12, 18)), _env(), _idea_env(), patch.object(
            sheet_writer,
            "validate_post_draft",
            return_value=SimpleNamespace(decision="approve", score=95.0, issues=[]),
        ), patch.object(
            sheet_writer, "save_validation_report", return_value="report.json"
        ), patch.object(
            sheet_writer, "format_validation_summary", return_value="CQG: approve"
        ):
            bot.handle(_cb("mode:post"))
            bot.handle(_cb("loc:TK"))
            bot.handle(_msg("Пост про акции на завтра"))
            approved = bot.handle(_msg("утверждаю"))

        self.assertEqual(writer.publications[-1]["date"], "2026-12-19")
        self.assertEqual(len(writer.links), 1)
        plan_id, link_date, _topic, publication_id, status = writer.links[0]
        self.assertEqual(plan_id, "plan-19")
        self.assertEqual(link_date, "2026-12-19")
        self.assertEqual(publication_id, writer.publications[-1]["publication_id"])
        self.assertEqual(status, "approved")
        self.assertIn("лист 12 связан", approved[0].text)

    def test_approve_without_row_on_date_does_not_link_foreign_row(self) -> None:
        from rag_assistant.content import sheet_writer

        rows = [_plan_row_for("plan-18", "2026-12-18", "Тема 18")]
        bot, _generator, writer = _idea_date_bot(rows)
        with _freeze_day(date(2026, 12, 18)), _env(), _idea_env(), patch.object(
            sheet_writer,
            "validate_post_draft",
            return_value=SimpleNamespace(decision="approve", score=95.0, issues=[]),
        ), patch.object(
            sheet_writer, "save_validation_report", return_value="report.json"
        ), patch.object(
            sheet_writer, "format_validation_summary", return_value="CQG: approve"
        ):
            bot.handle(_cb("mode:post"))
            bot.handle(_cb("loc:TK"))
            bot.handle(_msg("Пост про акции на завтра"))
            approved = bot.handle(_msg("утверждаю"))

        self.assertEqual(writer.links, [])
        self.assertEqual(writer.publications[-1]["date"], "2026-12-19")
        self.assertIn("лист 12 не менялся", approved[0].text)


class ForbiddenPhrasePostTests(unittest.TestCase):
    """Пункт 32: запрещённые фразы удаляются и в «Готовом посте»."""

    def _generate_post(self, text: str):
        import json as _json

        from quality_fixtures import facts_tk

        from rag_assistant.content.post_generator import generate_post

        payload = _json.dumps(
            {
                "title": "Зимний уход за волосами",
                "text": text,
                "hashtags": "#БьютиМенжинского",
                "cta": "Запишитесь через онлайн-запись салона.",
                "visual_description": "Нейтральный фон.",
                "notes": "",
            },
            ensure_ascii=False,
        )
        plan = {
            "plan_id": "plan-TK-test",
            "location_id": "TK",
            "date": "2026-12-08",
            "format": "Пост",
            "topic": "Уход за волосами",
            "idea": "Уход",
            "status": "draft",
        }
        with patch(
            "rag_assistant.content.post_generator.save_post_draft",
            return_value=None,
        ):
            return generate_post(
                plan,
                facts=facts_tk(),
                llm=lambda system, user, temperature: payload,
                today=date(2026, 12, 8),
            )

    def test_forbidden_sentence_is_removed(self) -> None:
        from quality_fixtures import TK_TEXT

        draft = self._generate_post(
            f"{TK_TEXT} Не упустите шанс воспользоваться этими выгодными "
            "предложениями."
        )

        self.assertNotIn("Не упустите", draft.text)
        self.assertIn("Зимой волосы требуют бережного внимания", draft.text)
        self.assertIn("удалено предложение", draft.notes)

    def test_neutral_text_is_unchanged(self) -> None:
        from quality_fixtures import TK_TEXT

        draft = self._generate_post(TK_TEXT)

        self.assertEqual(draft.text, TK_TEXT)

    def test_incoherent_after_removal_raises_error(self) -> None:
        from rag_assistant.content.post_generator import PostGenerationError

        with self.assertRaises(PostGenerationError):
            self._generate_post(
                "Не упустите шанс воспользоваться этими выгодными предложениями."
            )


class _ClarifyingAssistant:
    """Фейковый ассистент: первый запрос просит уточнение по базе."""

    def __init__(self) -> None:
        self.drafts: list[tuple] = []

    def draft(self, location_id, idea, count=3):
        from rag_assistant.content.safety import Issue

        self.drafts.append((location_id, idea))
        if "раковую неделю" in idea.lower():
            return Reply(
                mode="clarification",
                location_id=location_id,
                text=(
                    "Требуется уточнение: в базе знаний нет подтверждённых данных "
                    "по запросу «Анонсировать раковую неделю».\n"
                    "Ближайшее подтверждённое в базе: Раки живые крупные.\n"
                    "Уточните товар, услугу или тему — и я подготовлю идеи."
                ),
                status="Требует правки",
                issues=(
                    Issue(
                        code="no_confirmed_data",
                        severity="critical",
                        message="нет подтверждённых данных",
                    ),
                ),
            )
        return Reply(
            mode="draft",
            location_id=location_id,
            text=f"Черновик поста по «{idea}».",
            status="Готов к проверке",
        )


def _clarification_bot(*, visual_gate: bool = False):
    assistant = _ClarifyingAssistant()
    bot = TelegramBot(
        assistant=assistant,
        writer_factory=lambda: _FakeWriter([]),
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        visual_gate=visual_gate,
        allowed_user_ids=(USER_ID,),
    )
    return bot, assistant


def _button_labels(markup: dict | None) -> list[str]:
    if not markup:
        return []
    return [
        button.get("text", "")
        for row in markup.get("inline_keyboard", [])
        for button in row
    ]


def _start_clarification(*, visual_gate: bool = False):
    bot, assistant = _clarification_bot(visual_gate=visual_gate)
    bot.handle(_cb("mode:draft"))
    bot.handle(_cb("loc:ZH_S"))
    messages = bot.handle(_msg("Анонсировать раковую неделю"))
    return bot, assistant, messages


class ClarificationDialogTests(unittest.TestCase):
    """Пункт 26: уточнение не рвёт диалог и хранит режим/локацию."""

    def test_clarification_keeps_mode_and_offers_buttons(self) -> None:
        bot, _assistant, messages = _start_clarification()

        text = messages[0].text
        self.assertIn("Режим: уточнение", text)
        self.assertNotIn("Режим: clarification", text)
        labels = _button_labels(messages[0].reply_markup)
        self.assertIn("Использовать: Раки живые крупные", labels)
        self.assertIn("Отмена", labels)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.mode, "draft")
        self.assertEqual(session.location_id, "ZH_S")
        self.assertIsNotNone(session.pending_clarification)
        self.assertEqual(
            session.pending_clarification["idea"], "Анонсировать раковую неделю"
        )
        self.assertIn(
            "Раки живые крупные", session.pending_clarification["matches"]
        )

    def test_position_name_answer_starts_generation(self) -> None:
        bot, assistant, _messages = _start_clarification()

        reply = bot.handle(_msg("Раки живые крупные"))

        self.assertIn("Черновик поста", reply[0].text)
        self.assertEqual(assistant.drafts[-1], ("ZH_S", "Раки живые крупные"))
        session = bot._sessions.get(CHAT_ID)
        self.assertIsNone(session.pending_clarification)

    def test_confirm_word_starts_generation(self) -> None:
        for answer in ("подтверждаю", "подверждаю", "да"):
            with self.subTest(answer=answer):
                bot, assistant, _messages = _start_clarification()
                reply = bot.handle(_msg(answer))
                self.assertIn("Черновик поста", reply[0].text)
                self.assertEqual(
                    assistant.drafts[-1], ("ZH_S", "Раки живые крупные")
                )


    def test_use_button_and_cancel_button(self) -> None:
        bot, assistant, messages = _start_clarification()
        data = None
        for row in messages[0].reply_markup["inline_keyboard"]:
            for button in row:
                if button["text"] == "Использовать: Раки живые крупные":
                    data = button["callback_data"]
        self.assertIsNotNone(data)

        reply = bot.handle(_cb(data))

        self.assertIn("Черновик поста", reply[0].text)
        self.assertEqual(assistant.drafts[-1], ("ZH_S", "Раки живые крупные"))

        bot, _assistant, _messages = _start_clarification()
        cancelled = bot.handle(_cb("clar:cancel"))
        self.assertIn("Выберите режим", cancelled[0].text)
        session = bot._sessions.get(CHAT_ID)
        self.assertIsNone(session.pending_clarification)
        self.assertIsNone(session.mode)
        self.assertIsNone(session.location_id)

    def test_cancel_text_resets_clarification(self) -> None:
        bot, assistant, _messages = _start_clarification()

        reply = bot.handle(_msg("Отмена"))

        self.assertIn("Выберите режим", reply[0].text)
        self.assertEqual(assistant.drafts, [("ZH_S", "Анонсировать раковую неделю")])
        self.assertIsNone(bot._sessions.get(CHAT_ID).pending_clarification)

    def test_base_check_runs_before_visual_question(self) -> None:
        bot, assistant = _clarification_bot(visual_gate=True)
        calls: list[str] = []

        def coverage(request, location_id, **kwargs):
            calls.append(request)
            return SimpleNamespace(
                covered="раковую неделю" not in request.lower(),
                best_entity="Раки живые крупные",
            )

        with patch(
            "rag_assistant.bot.handlers.assess_request_coverage",
            side_effect=coverage,
        ):
            bot.handle(_cb("mode:draft"))
            bot.handle(_cb("loc:ZH_S"))
            messages = bot.handle(_msg("Анонсировать раковую неделю"))

        texts = "\n".join(message.text for message in messages)
        self.assertTrue(calls)
        self.assertIn("Требуется уточнение", texts)
        self.assertIn("Режим: уточнение", texts)
        self.assertNotIn(VISUAL_QUESTION_TEXT, texts)
        self.assertTrue(assistant.drafts)
        self.assertEqual(bot._sessions.get(CHAT_ID).mode, "draft")
        self.assertEqual(bot._sessions.get(CHAT_ID).location_id, "ZH_S")


class _CaptureChat:
    def __init__(self, answer: str = "") -> None:
        self.answer = answer
        self.prompts: list[str] = []
        self.calls = 0

    def __call__(self, system: str, request: str, temperature: float) -> str:
        self.calls += 1
        self.prompts.append(request)
        return self.answer


def _promo_facts():
    from dataclasses import replace

    from quality_fixtures import facts_zh

    return replace(
        facts_zh(),
        promotions=(
            {
                "entity_name": "От 3 литров пенного дешевле",
                "promo_available": True,
                "valid_until": "2027-01-14",
                "conditions": "Скидка 10%",
                "restrictions": "При одновременной покупке 3 литров разливного пива",
            },
            {
                "entity_name": "Экономия при предзаказе",
                "promo_available": True,
                "valid_until": "2027-01-14",
                "conditions": "Скидка 10%",
                "restrictions": "При заказе ящика пива за 7 дней",
            },
        ),
    )


PROMO_ANSWER = (
    "От 3 литров пенного дешевле — скидка 10% до 14.01.2027.\n"
    "Экономия при предзаказе — скидка 10% до 14.01.2027."
)


class DraftIdeasPromotionTests(unittest.TestCase):
    """Пункт 27: «Черновик» и «Идеи» видят те же действующие акции."""

    def setUp(self) -> None:
        from rag_assistant.cache import SQLiteAnswerCache
        from rag_assistant.content import assistant as assistant_module
        from rag_assistant.content.assistant import ContentAssistant
        from rag_assistant.content.registry import ContentRegistry

        self.assistant_module = assistant_module
        self._content_assistant = ContentAssistant
        self._cache_cls = SQLiteAnswerCache
        self._registry_cls = ContentRegistry
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self._counter = 0

    def _assistant(self, chat):
        self._counter += 1
        directory = Path(self._temporary.name)
        return self._content_assistant(
            cache=self._cache_cls(directory / f"cache-{self._counter}.sqlite3"),
            chat=chat,
            system_prompt="Ты контент-ассистент. Работай только по базе знаний.",
            registry=self._registry_cls(
                directory / f"registry-{self._counter}.sqlite3"
            ),
        )

    def _patches(self, facts, day):
        stack = ExitStack()
        stack.enter_context(
            patch.object(
                self.assistant_module, "collect_facts", lambda *a, **k: facts
            )
        )
        stack.enter_context(
            patch.object(
                self.assistant_module,
                "assess_request_coverage",
                lambda *a, **k: SimpleNamespace(covered=True, best_entity=""),
            )
        )
        stack.enter_context(
            patch.object(
                self.assistant_module, "project_today", return_value=day
            )
        )
        return stack

    def test_draft_uses_same_two_promotions_and_deadline(self) -> None:
        chat = _CaptureChat(PROMO_ANSWER)
        assistant = self._assistant(chat)
        with self._patches(_promo_facts(), date(2026, 12, 18)):
            assistant.draft("ZH_L", "пост про акции", 3)

        prompt = chat.prompts[0]
        self.assertIn("От 3 литров пенного дешевле", prompt)
        self.assertIn("Экономия при предзаказе", prompt)
        self.assertIn("Скидка 10%", prompt)
        self.assertIn("Действует до: 14.01.2027", prompt)
        self.assertIn("Действующие акции", prompt)

    def test_ideas_use_same_two_promotions_and_deadline(self) -> None:
        chat = _CaptureChat(PROMO_ANSWER)
        assistant = self._assistant(chat)
        with self._patches(_promo_facts(), date(2026, 12, 18)):
            assistant.ideas("ZH_L", source_plan="пост про акции")

        prompt = chat.prompts[0]
        self.assertIn("От 3 литров пенного дешевле", prompt)
        self.assertIn("Экономия при предзаказе", prompt)
        self.assertIn("Действует до: 14.01.2027", prompt)

    def test_expired_promotions_on_date_return_explicit_message(self) -> None:
        chat = _CaptureChat("варианты не должны генерироваться")
        assistant = self._assistant(chat)
        with self._patches(_promo_facts(), date(2027, 1, 15)):
            draft = assistant.draft("ZH_L", "пост про акции", 3)
            ideas = assistant.ideas("ZH_L", source_plan="пост про акции")

        self.assertIn("Действующих акций на 2027-01-15 в базе нет", draft.text)
        self.assertIn("Действующих акций на 2027-01-15 в базе нет", ideas.text)
        self.assertEqual(chat.calls, 0)


class AutofixTests(unittest.TestCase):
    """Пункт 28: автоисправление CTA, «Серпухова» и акционных хештегов."""

    def setUp(self) -> None:
        from rag_assistant.cache import SQLiteAnswerCache
        from rag_assistant.content import assistant as assistant_module
        from rag_assistant.content.assistant import ContentAssistant
        from rag_assistant.content.registry import ContentRegistry

        self.assistant_module = assistant_module
        self._content_assistant = ContentAssistant
        self._cache_cls = SQLiteAnswerCache
        self._registry_cls = ContentRegistry
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self._counter = 0

    def _assistant(self, chat):
        self._counter += 1
        directory = Path(self._temporary.name)
        return self._content_assistant(
            cache=self._cache_cls(directory / f"cache-{self._counter}.sqlite3"),
            chat=chat,
            system_prompt="Ты контент-ассистент. Работай только по базе знаний.",
            registry=self._registry_cls(
                directory / f"registry-{self._counter}.sqlite3"
            ),
        )

    def _patches(self, facts, day=date(2026, 12, 18)):
        stack = ExitStack()
        stack.enter_context(
            patch.object(
                self.assistant_module, "collect_facts", lambda *a, **k: facts
            )
        )
        stack.enter_context(
            patch.object(
                self.assistant_module,
                "assess_request_coverage",
                lambda *a, **k: SimpleNamespace(covered=True, best_entity=""),
            )
        )
        stack.enter_context(
            patch.object(
                self.assistant_module, "project_today", return_value=day
            )
        )
        return stack

    def test_foreign_cta_and_unknown_phone_replaced(self) -> None:
        chat = _CaptureChat(
            "Текст поста про уход. **CTA:** Звоните +7 (999) 123-45-67 "
            "**Хештеги:** #БьютиМенжинского"
        )
        assistant = self._assistant(chat)
        with self._patches(facts_tk()):
            reply = assistant.draft("TK", "уход за волосами", 3)

        self.assertIn("Запишитесь через онлайн-запись салона.", reply.text)
        self.assertNotIn("999", reply.text)
        self.assertNotIn("cta_not_allowed", {issue.code for issue in reply.issues})
        self.assertTrue(any("CTA «" in fix for fix in reply.fixes))

    def test_allowed_cta_with_unknown_phone_is_cleaned(self) -> None:
        chat = _CaptureChat(
            "Текст поста. CTA: Запишитесь через онлайн-запись салона. "
            "+7 (999) 123-45-67"
        )
        assistant = self._assistant(chat)
        with self._patches(facts_tk()):
            reply = assistant.draft("TK", "уход за волосами", 3)

        self.assertNotIn("999", reply.text)
        self.assertEqual(
            reply.text.count("Запишитесь через онлайн-запись салона."), 1
        )
        self.assertTrue(any("CTA «" in fix for fix in reply.fixes))

    def test_serpukhov_as_place_is_replaced(self) -> None:
        from quality_fixtures import facts_zh

        chat = _CaptureChat(
            "Наш магазин в Серпухове, улица Лесная. "
            "Наличие уточняйте перед поездкой."
        )
        assistant = self._assistant(chat)
        with self._patches(facts_zh()):
            reply = assistant.ideas("ZH_L", source_plan="идея")

        self.assertIn("рядом с Серпуховом, за рекой", reply.text)
        self.assertNotIn("в Серпухове", reply.text)
        self.assertNotIn(
            "forbidden_location", {issue.code for issue in reply.issues}
        )
        self.assertTrue(
            any("«Серпухов» как место заменён" in fix for fix in reply.fixes)
        )

    def test_promo_hashtag_not_substituted_without_active_promotion(self) -> None:
        from dataclasses import replace

        facts = replace(
            _promo_facts(),
            hashtags=(
                *_promo_facts().hashtags,
                ("#АкцииМосковскаяОбласть", "ZH_REGION"),
            ),
        )
        chat = _CaptureChat("Текст поста без акций. #НеизвестныйТег")
        assistant = self._assistant(chat)
        with self._patches(facts):
            reply = assistant.ideas("ZH_L", source_plan="пост без акций")

        self.assertNotIn("#АкцииМосковскаяОбласть", reply.text)
        self.assertNotIn("#АкцииМосковскаяОбласть", chat.prompts[0])
        self.assertIn("#РазливноеЛукьяново", reply.text)

    def test_post_prompt_excludes_promo_hashtag_for_no_promo_request(self) -> None:
        from dataclasses import replace

        from rag_assistant.content.post_prompt import build_post_prompt

        facts = replace(
            _promo_facts(),
            hashtags=(
                *_promo_facts().hashtags,
                ("#АкцииМосковскаяОбласть", "ZH_REGION"),
            ),
        )
        plan = {
            "plan_id": "",
            "location_id": "ZH_L",
            "date": "2026-12-08",
            "format": "Пост",
            "topic": "пост без акций",
            "idea": "без акций",
            "status": "draft",
        }

        _system, user = build_post_prompt(
            plan, facts, platform="Telegram", today=date(2026, 12, 8)
        )

        self.assertNotIn("#АкцииМосковскаяОбласть", user)


class ProductLemmaClaimTests(unittest.TestCase):
    """Пункт 29: товары в множественном числе подтверждаются по основе/категории."""

    def _facts_with_brooms(self):
        from dataclasses import replace

        from quality_fixtures import facts_zh

        return replace(
            facts_zh(),
            products=(
                {
                    "entity_name": "IPA Starovar",
                    "price_value": 350,
                    "unit": "л.",
                    "category": "розлив",
                },
                {
                    "entity_name": "Веник для бани берёзовый",
                    "price_value": 550,
                    "category": "веники",
                },
                {
                    "entity_name": "Шапка для бани",
                    "price_value": 400,
                    "category": "шапки",
                },
                {"entity_name": "Дрова", "price_value": 500, "category": "дрова"},
            ),
        )

    def test_plural_products_are_confirmed_by_stem_and_category(self) -> None:
        from dataclasses import replace

        from rag_assistant.content.claims import extract_claims
        from rag_assistant.content.policies import load_content_policy

        policy = replace(
            load_content_policy("drinks"),
            product_markers=("веники", "шапки", "дрова"),
            specific_product_markers=(),
        )
        claims = extract_claims(
            "Веники, шапки и дрова.",
            self._facts_with_brooms(),
            policy,
            post_date=date(2026, 12, 8),
        )
        unconfirmed = [
            claim
            for claim in claims
            if claim.claim_type == "product" and not claim.confirmed
        ]

        self.assertEqual(unconfirmed, [])
        confirmed_values = {
            claim.value
            for claim in claims
            if claim.claim_type == "product" and claim.confirmed
        }
        self.assertTrue(confirmed_values)

    def test_brooms_are_not_product_error_in_gate(self) -> None:
        from quality_fixtures import PLAN_ZH, plan_row, valid_post_zh

        from rag_assistant.content.quality_gate import validate_post_draft

        report = validate_post_draft(
            valid_post_zh(text="Веники для бани. 18+"),
            plan_row=plan_row(PLAN_ZH),
            facts=self._facts_with_brooms(),
            today=date(2026, 12, 8),
            with_judge=False,
        )
        product_errors = [
            issue
            for issue in report.errors()
            if issue.code == "unconfirmed_claim"
            and "product" in issue.message
        ]

        self.assertEqual(product_errors, [])

    def test_missing_product_stays_error(self) -> None:
        from quality_fixtures import PLAN_ZH, facts_zh, plan_row, valid_post_zh

        from rag_assistant.content.quality_gate import validate_post_draft

        report = validate_post_draft(
            valid_post_zh(text="Веники для бани. 18+"),
            plan_row=plan_row(PLAN_ZH),
            facts=facts_zh(),
            today=date(2026, 12, 8),
            with_judge=False,
        )
        product_errors = [
            issue
            for issue in report.errors()
            if issue.code == "unconfirmed_claim"
            and "product" in issue.message
            and "веники" in issue.message.lower()
        ]

        self.assertTrue(product_errors)


class SupplyClaimGateTests(unittest.TestCase):
    """Пункт 30: выдуманная поставка — supply_claim severity=error."""

    def test_tomorrow_appear_claim_is_error(self) -> None:
        from quality_fixtures import PLAN_ZH, facts_zh, plan_row, valid_post_zh

        from rag_assistant.content.quality_gate import validate_post_draft

        report = validate_post_draft(
            valid_post_zh(text="Завтра появятся живые раки. 18+"),
            plan_row=plan_row(PLAN_ZH),
            facts=facts_zh(),
            today=date(2026, 12, 8),
            with_judge=False,
        )
        codes = {(issue.code, issue.severity) for issue in report.issues}

        self.assertIn(("supply_claim", "error"), codes)
        self.assertEqual(report.decision, "rejected")

    def test_allowed_availability_phrase_has_no_supply_claim(self) -> None:
        from quality_fixtures import facts_zh, valid_post_zh

        from rag_assistant.content.policies import load_content_policy
        from rag_assistant.content.quality_gate import check_supply_claims

        draft = valid_post_zh(text="Наличие уточняйте перед поездкой. 18+")

        issues = check_supply_claims(
            draft, facts_zh(), load_content_policy("drinks")
        )

        self.assertEqual(issues, [])

    def test_check_mode_reports_supply_claim(self) -> None:
        from rag_assistant.cache import SQLiteAnswerCache
        from rag_assistant.content import assistant as assistant_module
        from rag_assistant.content.assistant import ContentAssistant
        from rag_assistant.content.registry import ContentRegistry
        from quality_fixtures import facts_zh

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            chat = _CaptureChat("| Проблема | Фрагмент | Как исправить | Критичность |")
            assistant = ContentAssistant(
                cache=SQLiteAnswerCache(directory / "cache.sqlite3"),
                chat=chat,
                system_prompt="Ты контент-ассистент. Работай только по базе знаний.",
                registry=ContentRegistry(directory / "registry.sqlite3"),
            )
            with patch.object(
                assistant_module, "collect_facts", lambda *a, **k: facts_zh()
            ):
                reply = assistant.check(
                    "ZH_L", "Завтра появятся живые раки."
                )

        self.assertIn("supply_claim", {issue.code for issue in reply.issues})
        self.assertEqual(reply.status, "Требует правки")


# --- Пункт 18: просьба о визуале — глаголы, объекты, повтор при выбранном визуале ---


def _visual_run_bot(*, template: bool = False, image_generator=None):
    """Бот для пунктов 18 и 33: визуал-гейт, генерация и шаблон под контролем."""
    from rag_assistant.content.media_bank import MediaEntry, MediaFile

    generator = _RecordingGenerator()
    generated: list[str] = []

    def default_image_generator(draft, crop_story=False):
        generated.append(draft.publication_id)
        return SimpleNamespace(
            path=Path(tempfile.gettempdir()) / "gen-run.png",
            model="gpt-image-2",
            size="1024x1536",
            variant=1,
        )

    class _Resolver:
        def resolve(self, *args, **kwargs):
            if not template:
                return MediaResolution()
            return MediaResolution(
                entries=(MediaEntry(entry_id="entry-1", location_ids=("TK",)),),
                files=(
                    MediaFile(
                        file_id="file-1",
                        name="template.png",
                        local_path=Path(tempfile.gettempdir()) / "template.png",
                        entry_id="entry-1",
                    ),
                ),
            )

    tomorrow = project_today() + timedelta(days=1)
    rows = [
        _plan_row_for("plan-tomorrow", tomorrow.isoformat(), "Тема на завтра"),
    ]
    bot = TelegramBot(
        writer_factory=lambda: _FakeWriter(rows),
        post_generator_factory=lambda: generator,
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        visual_gate=True,
        media_resolver_factory=lambda: _Resolver(),
        image_generator_factory=image_generator or default_image_generator,
        allowed_user_ids=(USER_ID,),
    )
    return bot, generator, generated


class VisualRequestMarkersTests(unittest.TestCase):
    """Пункт 18: «создай/нарисуй фото/макет/баннер» — просьба о визуале."""

    def test_new_verbs_and_objects_are_visual_requests(self) -> None:
        from rag_assistant.bot.actions import is_visual_request

        for phrase in (
            "Создай визуал к посту на сегодня для Точки Красоты",
            "Создать макет к посту",
            "Создайте баннер для поста",
            "Нарисуй фото к посту",
            "Нарисовать картинку к посту",
            "Сгенерируй картинку к этому посту",
        ):
            with self.subTest(phrase=phrase):
                self.assertTrue(is_visual_request(phrase))

    def test_text_visual_request_with_location_keeps_location(self) -> None:
        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:ZH_L"))
        with _env():
            messages = bot.handle(
                _msg("Создай визуал к посту на сегодня для Точки Красоты")
            )

        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.location_id, "ZH_L")
        self.assertEqual(session.mode, "quick")
        self.assertIn("Сначала нужен черновик", messages[0].text)
        self.assertEqual(generator.calls, [])

    def test_voice_visual_request_with_location_keeps_location(self) -> None:
        phrase = "Создай визуал к посту на сегодня для Точки Красоты"
        bot, generator = _voice_bot(phrase)
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:ZH_L"))
        with _env():
            messages = bot.handle(_voice_message_update())

        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(messages[0].text, f"{VOICE_RECOGNIZED_PREFIX}{phrase}")
        self.assertEqual(session.location_id, "ZH_L")
        self.assertEqual(session.mode, "quick")
        self.assertEqual(generator.calls, [])

    def test_generate_image_phrase_works_on_ready_draft(self) -> None:
        bot, generator = _bot(visual_gate=False)
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            bot.handle(_msg("на завтра"))
            messages = bot.handle(_msg("Сгенерируй картинку к этому посту"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn("Картинка сгенерирована", texts)
        self.assertTrue(any(message.photo_paths for message in messages))
        self.assertEqual(len(generator.calls), 1)

    def test_draw_photo_phrase_asks_visual_question(self) -> None:
        bot, generator = _bot(visual_gate=False)
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            bot.handle(_msg("на завтра"))
            messages = bot.handle(_msg("Нарисуй фото к посту"))

        self.assertIn(VISUAL_QUESTION_TEXT, messages[0].text)
        self.assertIn("visual:generate", _button_data(messages[0].reply_markup))
        self.assertEqual(len(generator.calls), 1)


class VisualChangeConfirmTests(unittest.TestCase):
    """Пункт 18: повтор при выбранном визуале — «Изменить?» с кнопками."""

    def _draft_with_generated_visual(self):
        bot, generator, generated = _visual_run_bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            bot.handle(_msg("на завтра"))
            drafted = bot.handle(_cb("visual:generate"))
        self.assertIn(
            "Картинка сгенерирована",
            "\n".join(message.text for message in drafted),
        )
        self.assertEqual(len(generated), 1)
        return bot, generator, generated

    def test_repeat_visual_request_asks_change_or_keep(self) -> None:
        bot, _generator, generated = self._draft_with_generated_visual()
        with _env():
            confirm = bot.handle(
                _msg("Создай визуал к посту на сегодня для Точки Красоты")
            )

        self.assertIn("Визуал уже выбран", confirm[0].text)
        self.assertIn("Изменить?", confirm[0].text)
        self.assertEqual(
            _button_data(confirm[0].reply_markup), ["visual:change", "visual:keep"]
        )
        self.assertTrue(bot._sessions.get(CHAT_ID).awaiting_visual_change_confirm)
        self.assertEqual(len(generated), 1)

    def test_change_button_reopens_visual_question_without_generation(self) -> None:
        bot, _generator, generated = self._draft_with_generated_visual()
        with _env():
            bot.handle(
                _msg("Создай визуал к посту на сегодня для Точки Красоты")
            )
            question = bot.handle(_cb("visual:change"))

        self.assertIn(VISUAL_QUESTION_TEXT, question[0].text)
        data = _button_data(question[0].reply_markup)
        for expected in ("visual:own", "visual:bank", "visual:brief", "visual:generate"):
            self.assertIn(expected, data)
        self.assertEqual(len(generated), 1)
        self.assertFalse(bot._sessions.get(CHAT_ID).awaiting_visual_change_confirm)

    def test_keep_button_keeps_visual_without_generation(self) -> None:
        bot, generator, generated = self._draft_with_generated_visual()
        with _env():
            bot.handle(
                _msg("Создай визуал к посту на сегодня для Точки Красоты")
            )
            kept = bot.handle(_cb("visual:keep"))

        self.assertEqual(kept[0].text, "Оставил текущий визуал.")
        self.assertEqual(len(generated), 1)
        self.assertEqual(len(generator.calls), 1)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.pending_post.visual_source, "generated")
        self.assertFalse(session.awaiting_visual_change_confirm)


# --- Пункт 19: фраза-локация не затирает отложенный запрос ---


def _location_rows() -> list[dict]:
    """Строки плана «Жидкого хлеба» на завтра и послезавтра (18-19.12)."""
    rows: list[dict] = []
    for plan_id, location_id, date_value, topic in (
        ("plan-zh-s-18", "ZH_S", "2026-12-18", "Раки"),
        ("plan-zh-s-19", "ZH_S", "2026-12-19", "Коты"),
        ("plan-zh-l-18", "ZH_L", "2026-12-18", "Раки"),
        ("plan-zh-l-19", "ZH_L", "2026-12-19", "Коты"),
    ):
        row = _plan_row_for(plan_id, date_value, topic)
        row["location_id"] = location_id
        rows.append(row)
    return rows


class DeferredLocationPhraseTests(unittest.TestCase):
    """Пункт 19: «Пост для Скрипова»/«Лукьяново» выполняет отложенный запрос."""

    REQUEST = "Создай пост про раков на завтра"

    def _voice_bot_for(self, rows, phrases):
        pending = list(phrases)
        bot, generator = _dialog_bot(
            rows=rows,
            fetcher=_FakeFetcher(content=b"OggS"),
            transcriber=lambda audio, filename="voice.ogg": pending.pop(0),
        )
        return bot, generator

    def test_text_location_phrase_runs_deferred_request(self) -> None:
        from rag_assistant.knowledge.locations import LOCATION_NAMES

        cases = (
            ("Пост для Скрипова", "ZH_S"),
            ("для салона", "TK"),
            ("Лукьяново", "ZH_L"),
        )
        for phrase, location_id in cases:
            with self.subTest(phrase=phrase):
                bot, generator = _dialog_bot(
                    rows=_location_rows() + _dated_rows()
                )
                bot.handle(_cb("mode:post"))
                with _freeze_today(FROZEN_EVENING_MSK), _env(), _idea_env():
                    ask = bot.handle(_msg(self.REQUEST))
                    self.assertIn("Выберите локацию", ask[0].text)
                    messages = bot.handle(_msg(phrase))

                texts = "\n".join(message.text for message in messages)
                self.assertIn(f"Локация: {LOCATION_NAMES[location_id]}.", texts)
                self.assertIn("Черновик поста", texts)
                self.assertEqual(len(generator.calls), 1)
                self.assertEqual(generator.calls[0]["location_id"], location_id)
                self.assertEqual(generator.calls[0]["date"], "2026-12-18")
                self.assertIn("раков", generator.calls[0]["topic"].lower())
                session = bot._sessions.get(CHAT_ID)
                self.assertEqual(session.location_id, location_id)
                self.assertIsNone(session.deferred_request)

    def test_voice_short_location_phrase_runs_deferred_request(self) -> None:
        cases = (
            ("Пост для Скрипова", "ZH_S"),
            ("для салона", "TK"),
            ("Лукьяново", "ZH_L"),
        )
        for phrase, location_id in cases:
            with self.subTest(phrase=phrase):
                bot, generator = self._voice_bot_for(
                    _location_rows() + _dated_rows(), [self.REQUEST, phrase]
                )
                bot.handle(_cb("mode:post"))
                with _freeze_today(FROZEN_EVENING_MSK), _env(), _idea_env():
                    ask = bot.handle(_voice_message_update())
                    self.assertIn("Выберите локацию", ask[-1].text)
                    messages = bot.handle(_voice_message_update())

                self.assertEqual(
                    messages[0].text, f"{VOICE_RECOGNIZED_PREFIX}{phrase}"
                )
                texts = "\n".join(message.text for message in messages)
                self.assertIn("Черновик поста", texts)
                self.assertEqual(len(generator.calls), 1)
                self.assertEqual(generator.calls[0]["location_id"], location_id)
                self.assertEqual(generator.calls[0]["date"], "2026-12-18")
                self.assertIn("раков", generator.calls[0]["topic"].lower())
                session = bot._sessions.get(CHAT_ID)
                self.assertEqual(session.location_id, location_id)
                self.assertIsNone(session.deferred_request)

    def test_new_topic_replaces_deferred_request(self) -> None:
        bot, generator = _dialog_bot(
            rows=_location_rows() + _dated_rows()
        )
        bot.handle(_cb("mode:post"))
        with _freeze_today(FROZEN_EVENING_MSK), _env(), _idea_env():
            bot.handle(_msg(self.REQUEST))
            replaced = bot.handle(_msg("Создай пост про котов на 19 декабря"))
            self.assertEqual(
                bot._sessions.get(CHAT_ID).deferred_request,
                "Создай пост про котов на 19 декабря",
            )
            messages = bot.handle(_msg("Лукьяново"))

        self.assertIn("Выберите локацию", replaced[0].text)
        texts = "\n".join(message.text for message in messages)
        self.assertIn("Черновик поста", texts)
        self.assertEqual(len(generator.calls), 1)
        self.assertEqual(generator.calls[0]["location_id"], "ZH_L")
        self.assertEqual(generator.calls[0]["date"], "2026-12-19")
        self.assertIn("котов", generator.calls[0]["topic"].lower())
        self.assertNotIn("раков", generator.calls[0]["topic"].lower())


# --- Пункт 21а: двойное нажатие loc: не дублирует «Локация: …» ---


class _DraftAssistant:
    """Фейковый ассистент для режима «Черновик поста»."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def draft(self, location_id, idea, count=3):
        self.calls.append((location_id, idea, count))
        return Reply(
            mode="draft",
            location_id=location_id,
            text="Черновик подготовлен.",
            status="Готов к проверке",
        )


class LocationDoubleClickTests(unittest.TestCase):
    """Пункт 21а: повторный loc: той же локации не дублирует сообщение."""

    def test_repeated_location_click_is_ignored(self) -> None:
        bot, _generator = _dialog_bot(rows=_location_rows())
        bot.handle(_cb("mode:draft"))
        with _freeze_today(FROZEN_EVENING_MSK), _env():
            picked = bot.handle(_cb("loc:ZH_L"))
            again = bot.handle(_cb("loc:ZH_L"))

        self.assertEqual(len(picked), 1)
        self.assertIn("Локация: Жидкий хлеб — Лукьяново.", picked[0].text)
        self.assertIn("Выберите строку контент-плана", picked[0].text)
        self.assertEqual(again, [])

    def test_deferred_draft_reply_has_single_location_line(self) -> None:
        assistant = _DraftAssistant()
        bot, _generator = _dialog_bot(rows=_dated_rows(), assistant=assistant)
        bot.handle(_cb("mode:draft"))
        with _freeze_today(FROZEN_EVENING_MSK), _env():
            bot.handle(_msg("Идея про раков"))
            messages = bot.handle(_cb("loc:TK"))

        texts = "\n".join(message.text for message in messages)
        self.assertEqual(texts.count("Локация:"), 1)
        self.assertIn("Выберите строку контент-плана", texts)
        self.assertIn("Черновик подготовлен.", texts)
        self.assertEqual(assistant.calls[0][0], "TK")


# --- Пункт 21б: дисклеймер для тем про цвет ---


class ColorChangeDisclaimerTests(unittest.TestCase):
    """Пункт 21б: смена цвета/окрашивание требуют дисклеймер."""

    def test_color_change_texts_get_disclaimer(self) -> None:
        from rag_assistant.content.safety import (
            DISCLAIMER,
            check_text,
            requires_disclaimer,
            sanitize_text,
        )
        from rag_assistant.knowledge.locations import LOCATION_TK

        for text in (
            "Смена цвета: подберём оттенок на консультации.",
            "Хотите изменить длину или цвет волос? Начнём с консультации.",
            "Окрашивание в блонд после консультации мастера.",
        ):
            with self.subTest(text=text):
                self.assertTrue(requires_disclaimer(text))
                before = {
                    issue.code
                    for issue in check_text(text, location_id=LOCATION_TK)
                }
                self.assertIn("missing_disclaimer", before)

                result = sanitize_text(text, location_id=LOCATION_TK)

                self.assertIn(DISCLAIMER, result.text)
                after = {
                    issue.code
                    for issue in check_text(result.text, location_id=LOCATION_TK)
                }
                self.assertNotIn("missing_disclaimer", after)

    def test_haircut_or_styling_still_has_no_disclaimer(self) -> None:
        from rag_assistant.content.safety import (
            DISCLAIMER,
            requires_disclaimer,
            sanitize_text,
        )
        from rag_assistant.knowledge.locations import LOCATION_TK

        text = "Женская стрижка и укладка."
        self.assertFalse(requires_disclaimer(text))
        result = sanitize_text(text, location_id=LOCATION_TK)
        self.assertNotIn(DISCLAIMER, result.text)

    def test_microneedling_still_gets_disclaimer(self) -> None:
        from rag_assistant.content.safety import DISCLAIMER, sanitize_text
        from rag_assistant.knowledge.locations import LOCATION_TK

        result = sanitize_text(
            "Микронидлинг для лица после консультации.", location_id=LOCATION_TK
        )

        self.assertIn(DISCLAIMER, result.text)

    def test_ideal_color_sentence_is_removed(self) -> None:
        from rag_assistant.content.safety import sanitize_text
        from rag_assistant.knowledge.locations import LOCATION_TK

        result = sanitize_text(
            "Сделаем идеальный цвет волос. Запишитесь на консультацию.",
            location_id=LOCATION_TK,
        )

        self.assertNotIn("идеальный цвет", result.text.lower())
        self.assertIn("Запишитесь на консультацию", result.text)
        self.assertTrue(
            any("удалено предложение" in fix for fix in result.fixes)
        )


# --- Пункт 33: «Сгенерировать картинку» — явный вариант вопроса о макетах ---


class VisualChoiceGenerateTests(unittest.TestCase):
    """Пункт 33: генерация картинки как четвёртый вариант вопроса о макетах."""

    def test_choice_question_has_generate_button(self) -> None:
        data = _button_data(keyboards.visual_choice())

        self.assertIn("visual:generate", data)
        self.assertEqual(
            data, ["visual:own", "visual:bank", "visual:brief", "visual:generate"]
        )

    def test_generate_choice_creates_draft_and_image(self) -> None:
        bot, generator, generated = _visual_run_bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            question = bot.handle(_msg("на завтра"))
            self.assertIn(VISUAL_QUESTION_TEXT, question[0].text)
            self.assertIn(
                "visual:generate", _button_data(question[0].reply_markup)
            )
            messages = bot.handle(_cb("visual:generate"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn("Черновик поста", texts)
        self.assertIn("Картинка сгенерирована", texts)
        self.assertTrue(any(message.photo_paths for message in messages))
        self.assertEqual(len(generated), 1)
        self.assertEqual(len(generator.calls), 1)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.pending_post.visual_source, "generated")
        self.assertTrue(session.pending_post.visual_paths)

    def test_generate_choice_wins_over_found_template(self) -> None:
        bot, generator, generated = _visual_run_bot(template=True)
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            bot.handle(_msg("на завтра"))
            messages = bot.handle(_cb("visual:generate"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn("Картинка сгенерирована", texts)
        self.assertNotIn("Шаблон из медиабанка приложен", texts)
        self.assertEqual(len(generated), 1)
        self.assertEqual(len(generator.calls), 1)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.pending_post.visual_source, "generated")
        self.assertFalse(session.visual_template_found)

    def test_bank_choice_with_template_still_attaches_template(self) -> None:
        bot, generator, generated = _visual_run_bot(template=True)
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            bot.handle(_msg("на завтра"))
            messages = bot.handle(_cb("visual:bank"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn("Шаблон из медиабанка приложен", texts)
        self.assertEqual(generated, [])
        self.assertEqual(len(generator.calls), 1)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.pending_post.visual_source, "drive")
        self.assertTrue(session.pending_post.visual_paths)

    def test_text_generate_command_at_question_stage(self) -> None:
        bot, generator, generated = _visual_run_bot()
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            bot.handle(_msg("на завтра"))
            messages = bot.handle(_msg("сгенерируй картинку"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn("Черновик поста", texts)
        self.assertIn("Картинка сгенерирована", texts)
        self.assertNotIn("Нет черновика для генерации картинки", texts)
        self.assertEqual(len(generated), 1)
        self.assertEqual(len(generator.calls), 1)

    def test_generate_choice_error_is_shown_as_text(self) -> None:
        from rag_assistant.content.visuals import VisualError

        def failing_generator(draft, crop_story=False):
            raise VisualError("нет доступа к модели изображений")

        bot, generator, _generated = _visual_run_bot(
            image_generator=failing_generator
        )
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _env():
            bot.handle(_msg("на завтра"))
            messages = bot.handle(_cb("visual:generate"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn(
            "Не удалось сгенерировать картинку: нет доступа к модели изображений",
            texts,
        )
        self.assertEqual(len(generator.calls), 1)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.pending_post.visual_source, "none")
        self.assertFalse(session.pending_post.visual_paths)


# --- Пункт 5: свободные окна мастеров из таблицы расписания ---


def _schedule_xlsx(rows=None) -> bytes:
    import io

    from openpyxl import Workbook as _Workbook

    workbook = _Workbook()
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
    default_rows = [
        [
            "183947",
            "18.12.2026",
            "Карина",
            "10:00–22:00",
            720,
            60,
            "8%",
            "10:00–11:00 (60 мин), 11:30–15:00 (210 мин), "
            "15:30–22:00 (390 мин)",
        ],
        [
            "183947",
            "18.12.2026",
            "Анна",
            "10:00–12:00",
            120,
            0,
            "0%",
            "10:00–12:00 (120 мин)",
        ],
    ]
    for row in rows if rows is not None else default_rows:
        sheet.append(list(row))
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


class ScheduleQuestionBotTests(unittest.TestCase):
    """Пункт 5: вопрос о свободных окнах отвечает по расписанию, не генерацией."""

    HEADER = "Свободные окна на 18.12 (пятница, Точка Красоты):"

    def _data(self, rows=None):
        from rag_assistant import schedule as schedule_module

        return schedule_module.parse_schedule(_schedule_xlsx(rows))

    def _schedule_env(self, data):
        from rag_assistant import schedule as schedule_module

        stack = ExitStack()
        stack.enter_context(
            patch.object(schedule_module, "SCHEDULE_SHEET_ID", "sheet-1")
        )
        stack.enter_context(
            patch.object(schedule_module, "load_schedule", lambda **kwargs: data)
        )
        stack.enter_context(
            patch.object(
                schedule_module,
                "branch_for_location",
                lambda location_id, path=None: {
                    "TK": "183947",
                    "TK_BB": "183947",
                    "TK_BL": "99817",
                }.get(str(location_id or "")),
            )
        )
        return stack

    def test_text_question_with_location_answers_from_schedule(self) -> None:
        bot, generator = _visual_bot(visual_gate=False)
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:TK"))

        with _freeze_today(FROZEN_EVENING_MSK), _env(), self._schedule_env(
            self._data()
        ):
            messages = bot.handle(_msg("Есть свободные окна на завтра?"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn(self.HEADER, texts)
        self.assertIn("Карина: 10:00–11:00, 11:30–15:00, 15:30–22:00", texts)
        self.assertIn("Анна: 10:00–12:00", texts)
        self.assertNotIn("183947", texts)
        self.assertEqual(generator.calls, [])

    def test_voice_question_with_location_answers_from_schedule(self) -> None:
        bot, generator = _voice_bot("Есть свободные окна на завтра?")
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:TK"))

        with _freeze_today(FROZEN_EVENING_MSK), _env(), self._schedule_env(
            self._data()
        ):
            messages = bot.handle(_voice_message_update())

        self.assertEqual(
            messages[0].text,
            f"{VOICE_RECOGNIZED_PREFIX}Есть свободные окна на завтра?",
        )
        texts = "\n".join(message.text for message in messages)
        self.assertIn(self.HEADER, texts)
        self.assertIn("Карина:", texts)
        self.assertEqual(generator.calls, [])

    def test_question_without_location_asks_location(self) -> None:
        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:quick"))

        with _freeze_today(FROZEN_EVENING_MSK), _env(), self._schedule_env(
            self._data()
        ):
            ask = bot.handle(_msg("Есть свободные окна на завтра?"))
            session = bot._sessions.get(CHAT_ID)
            self.assertIn("Выберите локацию", ask[0].text)
            self.assertIn("loc:TK", str(ask[0].reply_markup))
            self.assertEqual(
                session.deferred_request, "Есть свободные окна на завтра?"
            )
            picked = bot.handle(_cb("loc:TK"))

        texts = "\n".join(message.text for message in picked)
        self.assertIn(self.HEADER, texts)
        self.assertEqual(generator.calls, [])

    def test_question_with_location_name_keeps_session_location(self) -> None:
        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:ZH_L"))

        with _freeze_today(FROZEN_EVENING_MSK), _env(), self._schedule_env(
            self._data()
        ):
            ask = bot.handle(
                _msg("Есть свободные окна в Точке Красоты на завтра?")
            )
            session = bot._sessions.get(CHAT_ID)
            # Сессия не переключается молча на общий код TK: у «Точки Красоты»
            # две локации, поэтому бренд без филиала уточняется одной кнопкой.
            self.assertEqual(session.location_id, "ZH_L")
            self.assertIn("Уточните", ask[0].text)
            self.assertIn("loc:TK_BB", str(ask[0].reply_markup))
            self.assertIn("loc:TK_BL", str(ask[0].reply_markup))
            messages = bot.handle(_cb("loc:TK_BB"))

        texts = "\n".join(message.text for message in messages)
        # Ответ по расписанию — временами начала, без интервалов. Запуск 12Б-6:
        # утренний якорь 11:00, дневной 14:30, вечерний 18:30 — Карина без
        # самого раннего 10:00 (ближайшее к 11:00 — 11:30).
        self.assertIn("Карина: 11:30, 14:30, 18:30, 21:30", texts)
        self.assertNotIn("10:00–11:00", texts)
        self.assertEqual(generator.calls, [])

    def test_question_does_not_overwrite_open_deferred_request(self) -> None:
        bot, _generator = _dialog_bot()
        bot.handle(_cb("mode:post"))

        with _freeze_today(FROZEN_EVENING_MSK), _env(), self._schedule_env(
            self._data()
        ):
            first = bot.handle(_msg("Сделай пост про раков на завтра"))
            self.assertIn("Выберите локацию", first[0].text)
            ask = bot.handle(_msg("Есть свободные окна на завтра?"))

        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(
            session.deferred_request, "Сделай пост про раков на завтра"
        )
        self.assertIn("Выберите локацию", ask[0].text)


    def test_disabled_feature_reports_not_connected(self) -> None:
        from rag_assistant import schedule as schedule_module

        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:TK"))

        with _freeze_today(FROZEN_EVENING_MSK), patch.object(
            schedule_module, "SCHEDULE_SHEET_ID", ""
        ):
            messages = bot.handle(_msg("Есть свободные окна на завтра?"))

        self.assertIn("расписание не подключено", messages[0].text.lower())
        self.assertEqual(generator.calls, [])

    def test_location_without_branch_reports_not_connected(self) -> None:
        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:ZH_L"))

        with _freeze_today(FROZEN_EVENING_MSK), self._schedule_env(self._data()):
            messages = bot.handle(_msg("Есть свободные окна на завтра?"))

        self.assertEqual(
            messages[0].text, "Для этой локации расписание не подключено."
        )
        self.assertEqual(generator.calls, [])

    def test_no_rows_on_date_reports_no_data(self) -> None:
        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:TK"))

        with _freeze_today(FROZEN_EVENING_MSK), self._schedule_env(self._data()):
            messages = bot.handle(_msg("Есть свободные окна на 25 декабря?"))

        self.assertEqual(
            messages[0].text, "На эту дату в расписании нет данных."
        )
        self.assertEqual(generator.calls, [])

    def test_rows_without_windows_report_no_windows(self) -> None:
        rows = [
            ["183947", "18.12.2026", "Карина", "10:00–11:00", 0, 0, "0%", ""]
        ]
        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:TK"))

        with _freeze_today(FROZEN_EVENING_MSK), self._schedule_env(
            self._data(rows)
        ):
            messages = bot.handle(_msg("Есть свободные окна на завтра?"))

        self.assertEqual(messages[0].text, "Свободных окон нет.")
        self.assertEqual(generator.calls, [])

    def test_network_error_uses_saved_copy_with_time(self) -> None:
        import tempfile
        from datetime import datetime as _datetime, timezone as _timezone
        from pathlib import Path as _Path

        from rag_assistant import schedule as schedule_module
        from rag_assistant.drive.models import DownloadedFile
        from rag_assistant.drive.public_provider import DriveUnavailable

        class _Provider:
            def __init__(self, data: bytes = b"", error: Exception | None = None):
                self.data = data
                self.error = error

            def export_spreadsheet_xlsx(self, file_id: str) -> DownloadedFile:
                if self.error is not None:
                    raise self.error
                return DownloadedFile(
                    content=self.data, sha256="sha", content_type="xlsx"
                )

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        cache_dir = _Path(directory.name)
        first_now = _datetime(2026, 12, 17, 9, 0, tzinfo=_timezone.utc)
        schedule_module.clear_schedule_cache()
        self.addCleanup(schedule_module.clear_schedule_cache)
        schedule_module.load_schedule(
            sheet_id="sheet-1",
            provider=_Provider(data=_schedule_xlsx()),
            cache_dir=cache_dir,
            now=first_now,
        )
        real_load = schedule_module.load_schedule

        bot, generator = _dialog_bot()
        bot.handle(_cb("mode:quick"))
        bot.handle(_cb("loc:TK"))
        with _freeze_today(FROZEN_EVENING_MSK), patch.object(
            schedule_module, "SCHEDULE_SHEET_ID", "sheet-1"
        ), patch.object(
            schedule_module,
            "branch_for_location",
            lambda location_id, path=None: (
                "183947" if location_id == "TK" else None
            ),
        ), patch.object(
            schedule_module,
            "load_schedule",
            lambda **kwargs: real_load(
                provider=_Provider(error=DriveUnavailable("нет сети")),
                cache_dir=cache_dir,
                force=True,
            ),
        ):
            messages = bot.handle(_msg("Есть свободные окна на завтра?"))

        texts = "\n".join(message.text for message in messages)
        self.assertIn(self.HEADER, texts)
        self.assertIn("Карина: 10:00–11:00, 11:30–15:00, 15:30–22:00", texts)
        self.assertIn("сохранённой копии расписания от 17.12 12:00", texts)
        self.assertEqual(generator.calls, [])


class DeferredScheduleLocationTests(unittest.TestCase):
    """Пункт 5а: отложенный вопрос о расписании после выбора локации."""

    HEADER = "Свободные окна на 18.12 (пятница, Точка Красоты):"

    def _data(self):
        from rag_assistant import schedule as schedule_module

        return schedule_module.parse_schedule(_schedule_xlsx())

    def test_after_location_choice_schedule_answer_has_no_text_hint(self) -> None:
        from rag_assistant import schedule as schedule_module

        bot, generator = _dialog_bot()
        with _freeze_today(FROZEN_EVENING_MSK), _env(), patch.object(
            schedule_module, "SCHEDULE_SHEET_ID", "sheet-1"
        ), patch.object(
            schedule_module, "load_schedule", lambda **kwargs: self._data()
        ), patch.object(
            schedule_module,
            "branch_for_location",
            lambda location_id, path=None: {"TK": "183947"}.get(
                str(location_id or "")
            ),
        ):
            ask = bot.handle(_msg("Есть свободные окна на завтра?"))
            self.assertIn("Выберите локацию", ask[0].text)
            picked = bot.handle(_cb("loc:TK"))

        texts = "\n".join(message.text for message in picked)
        self.assertNotIn("Пришлите запрос текстом.", texts)
        self.assertIn(self.HEADER, texts)
        self.assertIn("Карина: 10:00–11:00, 11:30–15:00, 15:30–22:00", texts)
        self.assertEqual(generator.calls, [])


if __name__ == "__main__":
    unittest.main()

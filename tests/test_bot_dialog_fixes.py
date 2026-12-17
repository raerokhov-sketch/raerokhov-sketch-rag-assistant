"""Регрессии диалога: визуал, фото, голос, даты, собственные сообщения бота."""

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
    VISUAL_NEEDS_DRAFT_TEXT,
    VISUAL_OWN_TEXT,
    VISUAL_QUESTION_TEXT,
)
from rag_assistant.config import DEFAULT_TRANSCRIBE_PROMPT, TRANSCRIBE_PROMPT
from rag_assistant.content.assistant import Reply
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


if __name__ == "__main__":
    unittest.main()

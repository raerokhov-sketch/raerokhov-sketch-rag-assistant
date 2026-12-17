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


if __name__ == "__main__":
    unittest.main()

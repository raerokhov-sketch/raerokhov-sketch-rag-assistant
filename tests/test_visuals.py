"""Визуал: промпт, размеры форматов, генерация, медиабанк, Telegram, бот."""

import base64
import tempfile
import unittest
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from quality_fixtures import facts_tk, valid_post_tk, valid_post_zh

from rag_assistant.bot.client import TelegramClient, TelegramError
from rag_assistant.bot.handlers import TelegramBot, VISUAL_QUESTION_TEXT
from rag_assistant.content.drafts import PostDraft
from rag_assistant.content.media_bank import MediaEntry, MediaFile, MediaResolution
from rag_assistant.content.post_source import project_today
from rag_assistant.content.visuals import (
    VisualError,
    build_image_prompt,
    find_media_template,
    generate_image,
    is_forbidden_model,
    next_image_path,
    size_for_format,
)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"generated-image"


class FakeImagesClient:
    """Фейковый OpenAI-клиент: images.generate без сети."""

    def __init__(self, *, error: Exception | None = None, payload: bytes = PNG_BYTES):
        self.error = error
        self.payload = payload
        self.calls: list[dict] = []
        self.images = SimpleNamespace(generate=self._generate)

    def _generate(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.error is not None:
            raise self.error
        encoded = base64.b64encode(self.payload).decode("ascii")
        return SimpleNamespace(data=[SimpleNamespace(b64_json=encoded, url=None)])


class ImagePromptTests(unittest.TestCase):
    def test_prompt_contains_post_essence_format_and_constraints(self) -> None:
        draft = valid_post_tk(
            title="Зимний уход",
            visual_description="Светлый салон, кресло мастера.",
            text="Зимой волосы требуют бережного ухода. Подберём уход и укладку.",
        )

        prompt = build_image_prompt(draft, niche="beauty")

        self.assertIn("Зимний уход", prompt)
        self.assertIn("Светлый салон, кресло мастера.", prompt)
        self.assertIn("Зимой волосы требуют бережного ухода", prompt)
        self.assertIn("Формат: Пост", prompt)
        self.assertIn("1024x1536", prompt)
        self.assertIn("без лиц", prompt)
        self.assertIn("до/после", prompt)
        self.assertIn("без цен", prompt)
        self.assertIn("без цен, скидок и контактных данных", prompt)
        self.assertNotIn("распития", prompt)

    def test_drinks_prompt_forbids_people_and_drinking(self) -> None:
        draft = valid_post_zh()

        prompt = build_image_prompt(draft, niche="drinks")

        self.assertIn("без людей и без сцен распития алкоголя", prompt)

    def test_prompt_truncates_long_text(self) -> None:
        draft = valid_post_tk(text="Слово " * 400)

        prompt = build_image_prompt(draft, niche="beauty")

        self.assertIn("…", prompt)
        self.assertLess(len(prompt), 2500)

    def test_format_sizes(self) -> None:
        self.assertEqual(size_for_format("Пост"), "1024x1536")
        self.assertEqual(size_for_format("Сторис-серия"), "1024x1536")
        self.assertEqual(size_for_format("Reels"), "1024x1536")
        self.assertEqual(size_for_format("Свободные окошки"), "1024x1536")
        self.assertEqual(size_for_format("Карусель"), "1024x1024")
        self.assertEqual(size_for_format(""), "1024x1536")

    def test_forbidden_models(self) -> None:
        self.assertTrue(is_forbidden_model("flux-flare-1"))
        self.assertTrue(is_forbidden_model("SUNBURST"))
        self.assertFalse(is_forbidden_model("gpt-image-2"))


class GenerateImageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.images_dir = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_generates_variant_one_with_n_one(self) -> None:
        client = FakeImagesClient()
        draft = valid_post_tk()

        result = generate_image(
            draft,
            client=client,
            images_dir=self.images_dir,
            model="gpt-image-2",
        )

        self.assertEqual(result.model, "gpt-image-2")
        self.assertEqual(result.size, "1024x1536")
        self.assertEqual(result.variant, 1)
        self.assertEqual(
            result.path, self.images_dir / f"{draft.publication_id}-v1.png"
        )
        self.assertEqual(result.path.read_bytes(), PNG_BYTES)
        call = client.calls[0]
        self.assertEqual(call["model"], "gpt-image-2")
        self.assertEqual(call["n"], 1)
        self.assertEqual(call["size"], "1024x1536")

    def test_carousel_uses_square_size_and_second_variant(self) -> None:
        client = FakeImagesClient()
        draft = valid_post_tk(format="Карусель", text="Другой текст для нового id.")

        first = generate_image(
            draft, client=client, images_dir=self.images_dir, model="gpt-image-2"
        )
        second = generate_image(
            draft, client=client, images_dir=self.images_dir, model="gpt-image-2"
        )

        self.assertEqual(client.calls[0]["size"], "1024x1024")
        self.assertEqual(first.variant, 1)
        self.assertEqual(second.variant, 2)
        self.assertTrue(second.path.name.endswith("-v2.png"))

    def test_forbidden_model_is_rejected_before_api_call(self) -> None:
        client = FakeImagesClient()
        with self.assertRaises(VisualError):
            generate_image(
                valid_post_tk(),
                client=client,
                images_dir=self.images_dir,
                model="google/flux-flare",
            )
        with self.assertRaises(VisualError):
            generate_image(
                valid_post_tk(),
                client=client,
                images_dir=self.images_dir,
                model="sunburst-image",
            )
        self.assertEqual(client.calls, [])

    def test_api_error_becomes_visual_error(self) -> None:
        client = FakeImagesClient(error=RuntimeError("quota exceeded"))
        with self.assertRaises(VisualError):
            generate_image(
                valid_post_tk(),
                client=client,
                images_dir=self.images_dir,
                model="gpt-image-2",
            )

    def test_next_image_path_increments(self) -> None:
        first, variant = next_image_path("pub-1", images_dir=self.images_dir)
        self.assertEqual((first.name, variant), ("pub-1-v1.png", 1))
        first.write_bytes(PNG_BYTES)
        second, variant2 = next_image_path("pub-1", images_dir=self.images_dir)
        self.assertEqual((second.name, variant2), ("pub-1-v2.png", 2))


class FakeResolver:
    def __init__(self, resolution: MediaResolution) -> None:
        self.resolution = resolution
        self.calls: list[dict] = []

    def resolve(self, location_id, **kwargs):
        self.calls.append({"location_id": location_id, **kwargs})
        return self.resolution


class MediaTemplateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.png = Path(self._temporary.name) / "slot.png"
        self.png.write_bytes(PNG_BYTES)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_finds_template_by_location_topic_and_format(self) -> None:
        entry = MediaEntry(
            entry_id="M-01",
            location_ids=("TK",),
            topic="Зимний уход",
            format_name="Пост",
        )
        resolver = FakeResolver(
            MediaResolution(
                entries=(entry,),
                files=(
                    MediaFile(
                        file_id="f1",
                        name="slot.png",
                        local_path=self.png,
                        entry_id="M-01",
                    ),
                ),
            )
        )

        resolution = find_media_template(valid_post_tk(), resolver=resolver)

        self.assertEqual([item.name for item in resolution.files], ["slot.png"])
        call = resolver.calls[0]
        self.assertEqual(call["location_id"], "TK")
        self.assertEqual(call["topic"], "Зимний уход за волосами")
        self.assertEqual(call["format_name"], "Пост")

    def test_missing_registry_returns_warning_not_error(self) -> None:
        resolution = find_media_template(
            valid_post_tk(),
            registry_path=Path(self._temporary.name) / "nope.xlsx",
        )

        self.assertEqual(resolution.files, ())
        self.assertTrue(resolution.warnings)

    def test_resolver_error_returns_warning(self) -> None:
        class BrokenResolver:
            def resolve(self, *args, **kwargs):
                raise RuntimeError("диск недоступен")

        resolution = find_media_template(valid_post_tk(), resolver=BrokenResolver())

        self.assertEqual(resolution.files, ())
        self.assertTrue(
            any("недоступен" in item for item in resolution.warnings)
        )

    def test_draft_visual_fields_roundtrip(self) -> None:
        draft = valid_post_tk(
            visual_source="drive", visual_paths=("a.png", "b.png")
        )

        restored = PostDraft.from_dict(draft.to_dict())

        self.assertEqual(restored.visual_source, "drive")
        self.assertEqual(restored.visual_paths, ("a.png", "b.png"))
        data = draft.to_dict()
        self.assertEqual(data["visual_source"], "drive")
        self.assertEqual(data["visual_paths"], ["a.png", "b.png"])


class TelegramPhotoClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.png = Path(self._temporary.name) / "image.png"
        self.png.write_bytes(PNG_BYTES)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    @staticmethod
    def _response() -> Mock:
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"ok": True, "result": {"message_id": 1}}
        response.text = '{"ok": true}'
        return response

    def test_send_photo_uploads_file(self) -> None:
        session = Mock()
        session.post.return_value = self._response()
        client = TelegramClient("token", session=session)

        client.send_photo(123, self.png)

        args, kwargs = session.post.call_args
        self.assertTrue(args[0].endswith("/sendPhoto"))
        self.assertEqual(kwargs["data"]["chat_id"], 123)
        self.assertIn("photo", kwargs["files"])

    def test_send_photo_missing_file_raises(self) -> None:
        client = TelegramClient("token", session=Mock())
        with self.assertRaises(TelegramError):
            client.send_photo(123, Path(self._temporary.name) / "nope.png")

    def test_send_media_group_attaches_all_photos(self) -> None:
        second = Path(self._temporary.name) / "image2.png"
        second.write_bytes(PNG_BYTES)
        session = Mock()
        session.post.return_value = self._response()
        client = TelegramClient("token", session=session)

        client.send_media_group(123, [self.png, second])

        args, kwargs = session.post.call_args
        self.assertTrue(args[0].endswith("/sendMediaGroup"))
        self.assertIn("photo0", kwargs["files"])
        self.assertIn("photo1", kwargs["files"])
        self.assertIn("attach://photo0", kwargs["data"]["media"])


def _message(text: str) -> dict:
    return {
        "message": {
            "chat": {"id": 100},
            "from": {"id": 1},
            "text": text,
        }
    }


def _callback(data: str) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": 1},
            "message": {"chat": {"id": 100}},
            "data": data,
        }
    }


class _FakeWriter:
    def __init__(self, rows) -> None:
        self.rows = [dict(row) for row in rows]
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


class _FakeAssistant:
    def __init__(self) -> None:
        self.draft_calls: list[tuple] = []

    def draft(self, location_id, idea, count=3):
        from rag_assistant.content.assistant import Reply

        self.draft_calls.append((location_id, idea))
        return Reply(
            mode="draft",
            location_id=location_id,
            text="Черновики готовы",
            status="Готов к проверке",
        )


def _visual_env():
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


class BotVisualGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.png = Path(self._temporary.name) / "template.png"
        self.png.write_bytes(PNG_BYTES)
        self.today = project_today()
        self.tomorrow = self.today + timedelta(days=1)
        self.rows = [
            {
                "plan_id": "plan-1",
                "location_id": "TK",
                "period_start": self.tomorrow.isoformat(),
                "period_end": self.tomorrow.isoformat(),
                "date": self.tomorrow.isoformat(),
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

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _found_resolution(self) -> MediaResolution:
        entry = MediaEntry(
            entry_id="M-01",
            location_ids=("TK",),
            topic="Тема плана",
            format_name="Пост",
        )
        return MediaResolution(
            entries=(entry,),
            files=(
                MediaFile(
                    file_id="f1",
                    name="template.png",
                    local_path=self.png,
                    entry_id="M-01",
                ),
            ),
        )

    def _bot(self, *, resolver=None, image_generator=None, visual_gate=True):
        generator = _RecordingGenerator()
        bot = TelegramBot(
            writer_factory=lambda: _FakeWriter(self.rows),
            post_generator_factory=lambda: generator,
            facts_factory=lambda location_id, platform="Telegram": facts_tk(),
            visual_gate=visual_gate,
            media_resolver_factory=(lambda: resolver) if resolver is not None else None,
            image_generator_factory=image_generator,
            allowed_user_ids=(1,),
        )
        bot.handle(_callback("mode:post"))
        bot.handle(_callback("loc:TK"))
        return bot, generator

    def test_question_is_asked_before_post_generation(self) -> None:
        bot, generator = self._bot()

        messages = bot.handle(_message("на завтра"))

        self.assertIn(VISUAL_QUESTION_TEXT, messages[0].text)
        self.assertIn("visual:bank", str(messages[0].reply_markup))
        self.assertEqual(generator.calls, [])
        session = bot._sessions.get(100)
        self.assertTrue(session.awaiting_visual_answer)
        self.assertIsNone(session.pending_post)

    def test_brief_choice_generates_draft_without_image(self) -> None:
        bot, generator = self._bot()
        bot.handle(_message("на завтра"))

        with _visual_env():
            messages = bot.handle(_callback("visual:brief"))

        self.assertIn("Черновик поста", messages[0].text)
        self.assertIn("подготовит пользователь", messages[0].text)
        self.assertEqual(len(generator.calls), 1)
        session = bot._sessions.get(100)
        self.assertEqual(session.pending_post.visual_source, "brief")

    def test_bank_choice_sends_template_from_mediabank(self) -> None:
        bot, _generator = self._bot(resolver=FakeResolver(self._found_resolution()))
        bot.handle(_message("на завтра"))

        with _visual_env():
            messages = bot.handle(_callback("visual:bank"))

        self.assertEqual(messages[0].photo_paths, (str(self.png),))
        self.assertTrue(any("Шаблон из медиабанка" in m.text for m in messages))
        session = bot._sessions.get(100)
        self.assertEqual(session.pending_post.visual_source, "drive")
        self.assertEqual(session.pending_post.visual_paths, (str(self.png),))
        self.assertTrue(session.visual_template_found)

    def test_bank_without_template_offers_generation_and_waits_consent(self) -> None:
        image_calls: list = []

        def image_generator(draft, crop_story=False):
            image_calls.append(draft)
            return SimpleNamespace(
                path=self.png, model="gpt-image-2", size="1024x1536", variant=1
            )

        bot, _generator = self._bot(
            resolver=FakeResolver(MediaResolution()),
            image_generator=image_generator,
        )
        bot.handle(_message("на завтра"))

        with _visual_env():
            messages = bot.handle(_callback("visual:bank"))

        self.assertEqual(image_calls, [])
        self.assertTrue(
            any("Шаблон в медиабанке не найден" in m.text for m in messages)
        )
        offer = [m for m in messages if m.reply_markup]
        self.assertIn("visual:generate", str(offer[-1].reply_markup))
        session = bot._sessions.get(100)
        self.assertEqual(session.pending_post.visual_source, "none")

    def test_generate_button_returns_photo_and_another_makes_new_variant(self) -> None:
        calls: list[Path] = []

        def image_generator(draft, crop_story=False):
            calls.append(self.png)
            return SimpleNamespace(
                path=self.png,
                model="gpt-image-2",
                size="1024x1536",
                variant=len(calls),
            )

        bot, _generator = self._bot(
            resolver=FakeResolver(MediaResolution()),
            image_generator=image_generator,
        )
        bot.handle(_message("на завтра"))

        with _visual_env():
            bot.handle(_callback("visual:bank"))
            generated = bot.handle(_callback("visual:generate"))
            another = bot.handle(_callback("visual:another"))

        self.assertEqual(len(calls), 2)
        self.assertEqual(generated[0].photo_paths, (str(self.png),))
        self.assertIn("visual:another", str(generated[0].reply_markup))
        self.assertEqual(another[0].photo_paths, (str(self.png),))
        session = bot._sessions.get(100)
        self.assertEqual(session.pending_post.visual_source, "generated")
        self.assertEqual(session.pending_post.visual_paths, (str(self.png),))
        self.assertTrue(session.visual_generated)

    def test_generation_error_is_reported_without_crash(self) -> None:
        def failing_generator(draft, crop_story=False):
            raise VisualError("недостаточно средств")

        bot, _generator = self._bot(
            resolver=FakeResolver(MediaResolution()),
            image_generator=failing_generator,
        )
        bot.handle(_message("на завтра"))

        with _visual_env():
            bot.handle(_callback("visual:bank"))
            messages = bot.handle(_callback("visual:generate"))

        self.assertIn("Не удалось сгенерировать картинку", messages[0].text)

    def test_text_answer_is_accepted_for_visual_question(self) -> None:
        resolver = FakeResolver(self._found_resolution())
        bot, _generator = self._bot(resolver=resolver)
        bot.handle(_message("на завтра"))

        with _visual_env():
            messages = bot.handle(_message("выберем из медиабанка"))

        self.assertTrue(resolver.calls)
        self.assertTrue(any("Шаблон из медиабанка" in m.text for m in messages))

    def test_media_error_is_warning_not_failure(self) -> None:
        class BrokenResolver:
            def resolve(self, *args, **kwargs):
                raise RuntimeError("диск недоступен")

        bot, _generator = self._bot(resolver=BrokenResolver())
        bot.handle(_message("на завтра"))

        with _visual_env():
            messages = bot.handle(_callback("visual:bank"))

        self.assertIn("Черновик поста", messages[0].text)
        self.assertTrue(any("Медиабанк недоступен" in m.text for m in messages))

    def test_free_slots_action_also_asks_visual_question(self) -> None:
        from datetime import time as time_cls

        from rag_assistant.content.free_slots import BusyInterval, OccupancyReport

        today = project_today()
        report = OccupancyReport(
            day=today,
            open_time=time_cls(9, 0),
            close_time=time_cls(21, 0),
            masters=("Анна",),
            busy=(BusyInterval("Анна", time_cls(9, 0), time_cls(11, 0)),),
        )
        bot = TelegramBot(
            writer_factory=lambda: _FakeWriter([]),
            facts_factory=lambda location_id, platform="Telegram": facts_tk(),
            schedule_loader_factory=lambda day: (report, None),
            visual_gate=True,
            media_resolver_factory=lambda: FakeResolver(MediaResolution()),
            allowed_user_ids=(1,),
        )
        bot.handle(_callback("mode:post"))
        bot.handle(_callback("loc:TK"))

        question = bot.handle(_message("свободные окна на сегодня"))

        self.assertIn(VISUAL_QUESTION_TEXT, question[0].text)
        with _visual_env():
            messages = bot.handle(_callback("visual:bank"))
        self.assertIn("Черновик поста", messages[0].text)
        self.assertTrue(
            any("Шаблон в медиабанке не найден" in m.text for m in messages)
        )

    def test_draft_mode_also_asks_visual_question(self) -> None:
        assistant = _FakeAssistant()
        bot = TelegramBot(
            assistant=assistant,
            visual_gate=True,
            allowed_user_ids=(1,),
        )
        bot.handle(_callback("mode:draft"))
        messages = bot.handle(_callback("loc:TK"))
        self.assertIn("Опишите идею", messages[0].text)

        question = bot.handle(_message("идея поста про уход"))
        self.assertIn(VISUAL_QUESTION_TEXT, question[0].text)
        self.assertEqual(assistant.draft_calls, [])

        bot.handle(_callback("visual:brief"))
        self.assertEqual(assistant.draft_calls, [("TK", "идея поста про уход")])


if __name__ == "__main__":
    unittest.main()

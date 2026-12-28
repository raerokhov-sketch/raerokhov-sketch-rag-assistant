"""Пункт 6: формат поста (пост / сторис / пост и сторис), лимиты, картинка, место."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from quality_fixtures import facts_tk, valid_post_tk

from rag_assistant.bot import keyboards
from rag_assistant.bot.actions import (
    POST_FORMAT_CALLBACK_DATA,
    post_format_action,
)
from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.bot.intents import parse_voice_intent
from rag_assistant.config import PROJECT_ROOT
from rag_assistant.content import story as story_module
from rag_assistant.content.dates import project_today
from rag_assistant.content.facts import Facts
from rag_assistant.content.media_bank import MediaFile, MediaResolution
from rag_assistant.content.place_names import (
    CANONICAL_LOCATION_NAMES,
    canonicalize_place_names,
)
from rag_assistant.content.post_generator import generate_post
from rag_assistant.content.quality_gate import validate_post_draft
from rag_assistant.content.registry import ContentRegistry, Publication
from rag_assistant.content.sheet_writer import build_publication_record
from rag_assistant.content.story import (
    FONT_BOLD,
    FONT_MISSING_TEXT,
    FONT_REGULAR,
    SHORT_DISCLAIMER,
    STORY_CAPTION_LIMIT,
    STORY_CTA_LIMIT,
    STORY_OFFER_LIMIT,
    STORY_TITLE_LIMIT,
    StoryText,
    compute_story_layout,
    detect_post_format,
    generate_story_text,
    render_story_image,
    shorten_cta,
    shorten_to_limit,
)

CHAT_ID = 100
USER_ID = 1
FROZEN_EVENING_MSK = datetime(2026, 12, 17, 16, 9, tzinfo=timezone.utc)
TK_TEXT = (
    "Зимой волосы требуют бережного внимания. Мастер подберёт подходящий "
    "вариант и ответит на вопросы. В салоне помогут выбрать формат визита "
    "и подскажут, что подготовить заранее. Запишитесь через онлайн-запись "
    "салона."
)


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


def _voice_update() -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "voice": {"file_id": "voice-1", "duration": 4},
        }
    }


def _freeze_today(moment: datetime = FROZEN_EVENING_MSK):
    return patch(
        "rag_assistant.bot.handlers.project_today",
        side_effect=lambda now=None: project_today(now=moment),
    )


class _FakeFetcher:
    def fetch_voice(self, file_id: str):
        return "voice.ogg", b"OggS"


class _FakeWriter:
    def __init__(self, rows=None) -> None:
        self.rows = [dict(row) for row in (rows or [])]
        self.client = None
        self.publications: list[dict] = []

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

    def append_publication(self, record):
        self.publications.append(dict(record))


class _RecordingGenerator:
    def __init__(self, *, text: str | None = None) -> None:
        self.calls: list[dict] = []
        self.text = text

    def __call__(self, plan_row, **kwargs):
        self.calls.append(dict(plan_row))
        topic = plan_row.get("topic", "Тема")
        base = valid_post_tk(
            plan_id=plan_row.get("plan_id", ""),
            date=plan_row.get("date", ""),
            location_id=plan_row.get("location_id", "TK"),
            topic=topic,
            title=topic,
        )
        return replace(
            base,
            topic=topic,
            title=topic,
            text=self.text or f"{topic}. Запись онлайн.",
        )


class _FakeResolver:
    def __init__(self, files=()) -> None:
        self.files = tuple(files)

    def resolve(self, *args, **kwargs):
        if not self.files:
            return MediaResolution()
        return MediaResolution(files=self.files)


class _FakeImageGenerator:
    """Пишет реальный PNG-фон через Pillow (без сети)."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.calls: list[dict] = []

    def __call__(self, draft, crop_story=False):
        from PIL import Image

        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f"{draft.publication_id}-v{len(self.calls) + 1}.png"
        Image.new("RGB", (800, 1200), (110, 140, 170)).save(target, "PNG")
        self.calls.append({"draft": draft, "crop_story": crop_story})
        return SimpleNamespace(
            path=target,
            model="gpt-image-2",
            size="1024x1536",
            variant=len(self.calls),
        )


def _env(decision: str = "approve", score: float = 95.0):
    stack = ExitStack()
    stack.enter_context(
        patch(
            "rag_assistant.bot.handlers.validate_post_draft",
            return_value=SimpleNamespace(
                decision=decision, score=score, issues=[]
            ),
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


def _idea_env():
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


def _default_story(draft) -> StoryText:
    topic = str(getattr(draft, "topic", "") or "")
    caption = "Подпись сторис"
    if "окраш" in topic.lower():
        caption = f"Окрашивание волос. {SHORT_DISCLAIMER}"
    return StoryText(
        title="Заголовок сторис",
        offer="Оффер сторис",
        cta="Записаться",
        caption=caption,
    )


def _bot(
    *,
    generator=None,
    visual_gate: bool = True,
    story_factory=None,
    image_generator=None,
    resolver=None,
    transcriber=None,
    images_dir=None,
):
    generator = generator or _RecordingGenerator()
    bot = TelegramBot(
        writer_factory=lambda: _FakeWriter([]),
        post_generator_factory=lambda: generator,
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        visual_gate=visual_gate,
        media_resolver_factory=lambda: resolver or _FakeResolver(),
        image_generator_factory=image_generator,
        voice_fetcher_factory=(lambda: _FakeFetcher()) if transcriber else None,
        voice_transcriber_factory=(
            (lambda: transcriber) if transcriber else None
        ),
        allowed_user_ids=(USER_ID,),
        story_text_factory=story_factory or _default_story,
        story_images_dir=images_dir,
    )
    return bot, generator


def _story_layout_texts(layout) -> str:
    return "\n".join(
        line.text for block in layout.blocks for line in block.lines
    )


class FormatDetectionTests(unittest.TestCase):
    """Пункт 6.1: формат из фразы запроса (текст и голос)."""

    def test_detect_post_format_phrases(self) -> None:
        self.assertEqual(detect_post_format("Сделай сторис про раков"), "story")
        self.assertEqual(
            detect_post_format("Пост и сторис про окрашивание"), "both"
        )
        self.assertEqual(detect_post_format("Сделай пост про раков"), "post")
        self.assertEqual(detect_post_format("на завтра"), "post")
        self.assertEqual(detect_post_format(""), "post")

    def test_voice_intent_has_post_format(self) -> None:
        self.assertEqual(
            parse_voice_intent("Сделай сторис про раков", today=date(2026, 12, 17)).mode,
            "post",
        )
        self.assertEqual(
            parse_voice_intent(
                "Сделай сторис про раков", today=date(2026, 12, 17)
            ).post_format,
            "story",
        )
        self.assertEqual(
            parse_voice_intent(
                "Пост и сторис про окрашивание", today=date(2026, 12, 17)
            ).post_format,
            "both",
        )
        self.assertEqual(
            parse_voice_intent(
                "Сделай пост про раков", today=date(2026, 12, 17)
            ).post_format,
            "post",
        )

    def test_text_request_sets_format_story_and_both(self) -> None:
        for phrase, expected in (
            ("Сделай сторис про раков", "story"),
            ("Пост и сторис про окрашивание", "both"),
            ("Сделай пост про раков", "post"),
        ):
            with self.subTest(phrase=phrase):
                bot, generator = _bot(visual_gate=False)
                bot.handle(_cb("mode:post"))
                bot.handle(_cb("loc:TK"))
                with _freeze_today(), _env(), _idea_env():
                    messages = bot.handle(_msg(phrase))
                session = bot._sessions.get(CHAT_ID)
                self.assertEqual(session.post_format, expected)
                self.assertEqual(session.pending_post.post_format, expected)
                self.assertEqual(len(generator.calls), 1)
                texts = "\n".join(m.text for m in messages)
                if expected == "post":
                    self.assertIn("Черновик поста", texts)
                    self.assertNotIn("Сторис: поля для проверки", texts)

    def test_voice_request_sets_format_story_and_both(self) -> None:
        for phrase, expected in (
            ("Сделай сторис про раков", "story"),
            ("Пост и сторис про окрашивание", "both"),
            ("Сделай пост про раков", "post"),
        ):
            with self.subTest(phrase=phrase):
                bot, generator = _bot(
                    visual_gate=False, transcriber=lambda audio, filename="": phrase
                )
                bot.handle(_cb("mode:post"))
                bot.handle(_cb("loc:TK"))
                with _freeze_today(), _env(), _idea_env():
                    bot.handle(_voice_update())
                session = bot._sessions.get(CHAT_ID)
                self.assertEqual(session.mode, "post")
                self.assertEqual(session.post_format, expected)
                self.assertEqual(len(generator.calls), 1)


class StoryTextLimitsTests(unittest.TestCase):
    """Пункт 6.2: лимиты title/offer/cta/caption и жёсткое сокращение."""

    def _llm(self, payloads):
        calls: list[str] = []

        def call(system: str, user: str, temperature: float) -> str:
            calls.append(user)
            return payloads[min(len(calls) - 1, len(payloads) - 1)]

        return call, calls

    def _long_fields(self) -> dict[str, str]:
        return {
            "title": " ".join(f"слово{i}" for i in range(1, 30)),
            "offer": " ".join(f"оффер{i}" for i in range(1, 30)),
            "cta": " ".join(f"призыв{i}" for i in range(1, 20)),
            "caption": " ".join(f"подпись{i}" for i in range(1, 60)),
        }

    def test_shorten_to_limit_cuts_by_word_without_ellipsis(self) -> None:
        self.assertEqual(
            shorten_to_limit("Один два три четыре пять", 14), "Один два три"
        )
        self.assertEqual(shorten_to_limit("коротко", 20), "коротко")
        self.assertNotIn("…", shorten_to_limit("Один два три четыре пять", 14))

    def test_shorten_to_limit_has_no_unfinished_phrase(self) -> None:
        """Сторис про раков: «Уточните ассортимент по» — обрыв, а не призыв."""
        self.assertEqual(
            shorten_to_limit("Уточните ассортимент по телефону", 25),
            "Уточните ассортимент",
        )
        self.assertEqual(
            shorten_to_limit("Записаться можно по телефону", 25), "Записаться"
        )
        for limit in range(5, 40):
            cut = shorten_to_limit("Записаться можно по телефону", limit)
            self.assertFalse(cut.endswith(" по"), cut)
            self.assertFalse(cut.endswith(" можно"), cut)

    def test_shorten_cta_keeps_whole_phrase_and_takes_whole_clause(self) -> None:
        """Призыв на картинке — целая фраза: CTA из листа помещается целиком."""
        self.assertEqual(
            shorten_cta("Уточните ассортимент по телефону"),
            "Уточните ассортимент по телефону",
        )
        self.assertEqual(
            shorten_cta("Закажите по телефону или в магазине"),
            "Закажите по телефону",
        )
        # Не помещается даже целой частью — режем без висящего предлога.
        self.assertEqual(
            shorten_cta("Закажите речных раков с доставкой по телефону", 25),
            "Закажите речных раков",
        )
        for value in (
            "Уточните ассортимент по телефону",
            "Принимаем заказы по телефону или у нас в магазине",
            "Запишитесь онлайн",
        ):
            cut = shorten_cta(value, 20)
            self.assertLessEqual(len(cut), 20)
            self.assertFalse(cut.endswith((" по", " в", " на", " или")), cut)

    def test_story_cta_is_not_cut_mid_phrase(self) -> None:
        """Сторис про раков: «Уточните ассортимент по телефону» — целиком."""
        payload = json.dumps(
            {
                "title": "Зимние угощения для встреч",
                "offer": "Закажите речных раков для ужина!",
                "cta": "Уточните ассортимент по телефону",
                "caption": "Заказы принимаем по телефону или в магазине.",
            },
            ensure_ascii=False,
        )
        call, _calls = self._llm([payload, payload])

        story = generate_story_text(valid_post_tk(), llm=call)

        self.assertEqual(story.cta, "Уточните ассортимент по телефону")
        self.assertLessEqual(len(story.cta), STORY_CTA_LIMIT)
        self.assertFalse(story.cta.endswith(" по"))

    def test_limits_one_retry_then_hard_word_cut(self) -> None:
        fields = self._long_fields()
        payload = json.dumps(fields, ensure_ascii=False)
        call, calls = self._llm([payload, payload])

        story = generate_story_text(valid_post_tk(), llm=call)

        self.assertEqual(len(calls), 2)
        self.assertIn("Поля длиннее лимитов", calls[1])
        self.assertLessEqual(len(story.title), STORY_TITLE_LIMIT)
        self.assertLessEqual(len(story.offer), STORY_OFFER_LIMIT)
        self.assertLessEqual(len(story.cta), STORY_CTA_LIMIT)
        self.assertLessEqual(len(story.caption), STORY_CAPTION_LIMIT)
        for name, limit, source in (
            ("title", STORY_TITLE_LIMIT, fields["title"]),
            ("offer", STORY_OFFER_LIMIT, fields["offer"]),
            ("cta", STORY_CTA_LIMIT, fields["cta"]),
            ("caption", STORY_CAPTION_LIMIT, fields["caption"]),
        ):
            with self.subTest(field=name):
                value = getattr(story, name)
                self.assertTrue(value)
                self.assertLessEqual(len(value), limit)
                self.assertNotIn("…", value)
                self.assertNotIn("...", value)
                for word in value.split():
                    self.assertIn(word, source.split())

    def test_retry_accepts_model_shortened_reply(self) -> None:
        payload_long = json.dumps(self._long_fields(), ensure_ascii=False)
        payload_short = json.dumps(
            {
                "title": "Короткий заголовок",
                "offer": "Короткий оффер",
                "cta": "Записаться",
                "caption": "Короткая подпись сторис.",
            },
            ensure_ascii=False,
        )
        call, calls = self._llm([payload_long, payload_short])

        story = generate_story_text(valid_post_tk(), llm=call)

        self.assertEqual(len(calls), 2)
        self.assertEqual(story.title, "Короткий заголовок")
        self.assertEqual(story.offer, "Короткий оффер")
        self.assertEqual(story.cta, "Записаться")
        self.assertEqual(story.caption, "Короткая подпись сторис.")

    def test_disclaimer_in_caption_and_forbidden_phrases_removed(self) -> None:
        draft = replace(
            valid_post_tk(),
            topic="Окрашивание волос",
            title="Окрашивание волос",
            text="Окрашивание волос в салоне. Запись онлайн.",
        )
        payload = json.dumps(
            {
                "title": "Окрашивание волос — идеальный цвет",
                "offer": "Кадр до/после и гарантируем результат",
                "cta": "Записаться",
                "caption": (
                    "Окрашивание волос: идеальный цвет. Кадр до/после. "
                    "Гарантируем результат. Ждём вас в салоне."
                ),
            },
            ensure_ascii=False,
        )

        story = generate_story_text(draft, llm=lambda s, u, t: payload)

        self.assertTrue(story.disclaimer_added)
        self.assertIn(SHORT_DISCLAIMER, story.caption)
        self.assertLessEqual(len(story.caption), STORY_CAPTION_LIMIT)
        self.assertNotIn("необходимость и частоту", story.caption)
        for field in ("title", "offer", "cta", "caption"):
            value = getattr(story, field).lower()
            self.assertNotIn("идеальный цвет", value)
            self.assertNotIn("до/после", value)
            self.assertNotIn("гарантир", value)

    def test_disclaimer_fits_caption_limit(self) -> None:
        draft = replace(
            valid_post_tk(),
            topic="Окрашивание волос",
            title="Окрашивание волос",
            text="Окрашивание волос в салоне. Запись онлайн.",
        )
        long_caption = "Окрашивание волос. " + ("Очень длинная подпись " * 12)
        payload = json.dumps(
            {
                "title": "Окрашивание",
                "offer": "Уход",
                "cta": "Записаться",
                "caption": long_caption,
            },
            ensure_ascii=False,
        )

        story = generate_story_text(draft, llm=lambda s, u, t: payload)

        self.assertIn(SHORT_DISCLAIMER, story.caption)
        self.assertLessEqual(len(story.caption), STORY_CAPTION_LIMIT)
        self.assertTrue(story.caption.endswith(SHORT_DISCLAIMER))


class StoryImageTests(unittest.TestCase):
    """Пункт 6.3: картинка 1080×1920, текст в безопасных полях, шрифты репозитория."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.tmp = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _background(self, size=(800, 1200)) -> Path:
        from PIL import Image

        path = self.tmp / "bg.png"
        Image.new("RGB", size, (40, 80, 120)).save(path, "PNG")
        return path

    def test_render_1080x1920_text_within_safe_margins(self) -> None:
        from PIL import Image

        story = StoryText(
            title="Окрашивание волос в Точке Красоты",
            offer="Уход и стойкий цвет без лишних слов",
            cta="Записаться сегодня",
        )

        image = render_story_image(
            self._background(),
            story,
            output_dir=self.tmp,
            publication_id="pub-story",
        )

        with Image.open(image.path) as rendered:
            self.assertEqual(rendered.size, (1080, 1920))
        self.assertEqual((image.width, image.height), (1080, 1920))
        layout = image.layout
        self.assertGreaterEqual(layout.text_bbox[1], 250)
        self.assertLessEqual(layout.text_bbox[3], 1920 - 250)
        self.assertGreaterEqual(layout.text_bbox[0], 0)
        self.assertLessEqual(layout.text_bbox[2], 1080)
        for block in layout.blocks:
            for line in block.lines:
                self.assertGreaterEqual(line.bbox[0], 0)
                self.assertGreaterEqual(line.bbox[1], 250)
                self.assertLessEqual(line.bbox[2], 1080)
                self.assertLessEqual(line.bbox[3], 1920 - 250)
        title_blocks = [block for block in layout.blocks if block.role == "title"]
        self.assertEqual(len(title_blocks), 1)
        self.assertLessEqual(len(title_blocks[0].lines), 2)
        self.assertEqual(title_blocks[0].font_path, Path(FONT_BOLD))
        for block in layout.blocks:
            if block.role in {"offer", "cta"}:
                self.assertEqual(block.font_path, Path(FONT_REGULAR))
        self.assertGreater(image.path.stat().st_size, 1000)
        self.assertIn("Окрашивание", image.overlay_text)
        self.assertNotIn(SHORT_DISCLAIMER, image.overlay_text)

    def test_fonts_resolved_from_project_root(self) -> None:
        self.assertTrue(Path(FONT_BOLD).is_file())
        self.assertTrue(Path(FONT_REGULAR).is_file())
        self.assertEqual(
            Path(FONT_BOLD),
            PROJECT_ROOT / "assets" / "fonts" / "DejaVuSans-Bold.ttf",
        )
        self.assertEqual(
            Path(FONT_REGULAR),
            PROJECT_ROOT / "assets" / "fonts" / "DejaVuSans.ttf",
        )

    def test_missing_font_raises_clear_error(self) -> None:
        story = StoryText(title="Заголовок", offer="Оффер", cta="Записаться")
        missing = self.tmp / "missing.ttf"
        with patch.object(story_module, "FONT_BOLD", missing), patch.object(
            story_module, "FONT_REGULAR", missing
        ):
            with self.assertRaises(story_module.StoryFontMissingError) as ctx:
                render_story_image(self._background(), story, output_dir=self.tmp)
        self.assertIn("Шрифт для сторис не найден", str(ctx.exception))

    def test_layout_long_title_fits_two_lines(self) -> None:
        story = StoryText(
            title="Очень длинный заголовок для проверки переноса слов",
            offer="Оффер " * 6,
            cta="Записаться сейчас",
        )
        layout = compute_story_layout(story)
        title = next(block for block in layout.blocks if block.role == "title")
        self.assertLessEqual(len(title.lines), 2)
        self.assertGreaterEqual(layout.text_bbox[1], 250)
        self.assertLessEqual(layout.text_bbox[3], 1920 - 250)

    def test_max_limit_fields_fit_safe_area(self) -> None:
        story = StoryText(
            title="Окрашивание волос в Точке Красоты сегодня",
            offer="Уход за волосами и стойкий цвет без лишних слов каждый день",
            cta="Записаться онлайн сегодня",
        )
        layout = compute_story_layout(story)
        self.assertGreaterEqual(layout.text_bbox[1], 250)
        self.assertLessEqual(layout.text_bbox[3], 1920 - 250)
        for block in layout.blocks:
            title = block.role == "title"
            if title:
                self.assertLessEqual(len(block.lines), 2)
            for line in block.lines:
                self.assertGreaterEqual(line.bbox[0], 0)
                self.assertLessEqual(line.bbox[2], 1080)
                self.assertGreaterEqual(line.bbox[1], 250)
                self.assertLessEqual(line.bbox[3], 1920 - 250)


class CanonicalPlaceTests(unittest.TestCase):
    """Пункт 6.4: канонические названия мест в тексте поста."""

    def test_canonical_names_mapping(self) -> None:
        self.assertEqual(
            CANONICAL_LOCATION_NAMES["TK"], "Точка Красоты, Менжинского 27"
        )
        self.assertEqual(CANONICAL_LOCATION_NAMES["ZH_L"], "Жидкий хлеб")
        self.assertEqual(CANONICAL_LOCATION_NAMES["ZH_S"], "Жидкий хлеб")
        self.assertEqual(CANONICAL_LOCATION_NAMES["ZH_SHARED"], "Жидкий хлеб")

    def test_own_variants_replaced_with_canonical(self) -> None:
        cases = (
            ("Жидкий хлеб — Лукьяново приглашает", "ZH_L", "Жидкий хлеб приглашает"),
            ("Жидкий хлеб Скрипово приглашает", "ZH_S", "Жидкий хлеб приглашает"),
            (
                "Точка красоты ждёт гостей",
                "TK",
                "Точка Красоты, Менжинского 27 ждёт гостей",
            ),
            (
                "Точка Красоты, Менжинского 27 ждёт гостей",
                "TK",
                "Точка Красоты, Менжинского 27 ждёт гостей",
            ),
            ("Просто текст без места", "TK", "Просто текст без места"),
        )
        for text, location_id, expected in cases:
            with self.subTest(text=text):
                updated, _fixes = canonicalize_place_names(text, location_id)
                self.assertEqual(updated, expected)
        foreign, fixes = canonicalize_place_names(
            "Жидкий хлеб — Скрипово приглашает", "TK"
        )
        self.assertEqual(foreign, "Жидкий хлеб — Скрипово приглашает")
        self.assertEqual(fixes, ())

    def test_foreign_location_mention_gives_cgq_warning(self) -> None:
        draft = replace(
            valid_post_tk(),
            text=TK_TEXT + " Жидкий хлеб — Скрипово приглашает.",
        )
        report = validate_post_draft(
            draft, facts=facts_tk(), today=date(2026, 12, 1), with_judge=False
        )
        codes = {issue.code for issue in report.issues}
        self.assertIn("foreign_location_mention", codes)

    def test_generate_post_canonicalizes_own_place(self) -> None:
        plan = {
            "plan_id": "plan-zh-2026-12-08-test",
            "location_id": "ZH_L",
            "date": "2026-12-08",
            "format": "Пост",
            "topic": "Дрова к выходным",
            "idea": "Дрова",
            "status": "draft",
        }
        facts = Facts(
            location_id="ZH_L",
            profile={
                "location_id": "ZH_L",
                "entity_name": "Жидкий хлеб — Лукьяново",
                "address": "рядом с Серпуховом, за рекой",
                "hours": "10:00–20:00",
                "phone": "+7(900) 000-00-00",
                "booking_url": "",
            },
            services=(),
            products=(
                {"entity_name": "Дрова", "unit": "упаковка", "price_value": 700},
            ),
            promotions=(),
            cta=("Наличие уточняйте перед поездкой.",),
            hashtags=(("#РазливноеЛукьяново", "ZH_L"),),
            season_note="Дата: 08.12.2026, сезон: зима.",
        )
        payload = json.dumps(
            {
                "title": "Жидкий хлеб — Лукьяново к выходным",
                "text": (
                    "Жидкий хлеб — Лукьяново приглашает за дровами. "
                    "Дрова — 700 ₽. Наличие уточняйте перед поездкой. 18+"
                ),
                "hashtags": "#РазливноеЛукьяново",
                "cta": "Наличие уточняйте перед поездкой.",
                "visual_description": "Нейтральный фон.",
                "notes": "",
            },
            ensure_ascii=False,
        )
        with patch("rag_assistant.content.post_generator.save_post_draft"):
            draft = generate_post(
                plan,
                facts=facts,
                llm=lambda s, u, t: payload,
                today=date(2026, 12, 8),
            )
        self.assertEqual(draft.title, "Жидкий хлеб к выходным")
        self.assertIn("Жидкий хлеб приглашает", draft.text)
        self.assertNotIn("Жидкий хлеб — Лукьяново", draft.text)


class RegistryPostFormatTests(unittest.TestCase):
    """Пункт 6.5: реестр сохраняет формат и читает старые записи."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.tmp = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _publication(self, post_id: str, post_format: str) -> Publication:
        return Publication(
            post_id=post_id,
            published_at=date.today().isoformat(),
            location_id="TK",
            platform="Telegram",
            format="Пост",
            topic="Тема",
            title="Заголовок",
            cta="Записаться",
            hashtags="#a",
            source="bot",
            post_format=post_format,
        )

    def test_old_database_migrates_and_stores_post_format(self) -> None:
        db = self.tmp / "registry.sqlite3"
        connection = sqlite3.connect(db)
        connection.execute(
            """
            CREATE TABLE publications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id TEXT NOT NULL UNIQUE,
                published_at TEXT NOT NULL,
                location_id TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT '',
                format TEXT NOT NULL DEFAULT '',
                topic TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                cta TEXT NOT NULL DEFAULT '',
                hashtags TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Готов к проверке',
                source TEXT NOT NULL DEFAULT 'manual',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            INSERT INTO publications (
                post_id, published_at, location_id, platform, format,
                topic, title, cta, hashtags, status, source
            ) VALUES ('old-1', ?, 'TK', 'Telegram', 'Пост', 'Старая тема',
                      'Старый заголовок', 'CTA', '#a', 'Готов к проверке', 'sheet')
            """,
            (date.today().isoformat(),),
        )
        connection.commit()
        connection.close()

        registry = ContentRegistry(db)
        old = {item.post_id: item for item in registry.publications()}
        self.assertEqual(old["old-1"].post_format, "post")

        registry.add_publication(self._publication("new-story", "story"))
        registry.add_publication(self._publication("new-both", "both"))

        stored = {item.post_id: item for item in registry.publications()}
        self.assertEqual(stored["old-1"].post_format, "post")
        self.assertEqual(stored["new-story"].post_format, "story")
        self.assertEqual(stored["new-both"].post_format, "both")
        since = {item.post_id: item for item in registry.publications_since(days=30)}
        self.assertEqual(since["new-story"].post_format, "story")

    def test_publication_record_keeps_post_format(self) -> None:
        record = build_publication_record(
            valid_post_tk(post_format="both"),
            created_at="2026-12-18T10:00:00+00:00",
            notes="",
        )
        self.assertEqual(record["post_format"], "both")
        self.assertEqual(record["format"], "Пост")


class StoryDialogTests(unittest.TestCase):
    """Пункты 6.1, 6.3, 6.5: отдача сторис в диалоге."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.tmp = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _start(self, phrase: str, *, visual: str = "visual:generate",
               decision: str = "approve", score: float = 95.0,
               resolver=None, visual_gate: bool = True):
        image_gen = _FakeImageGenerator(self.tmp / "generated")
        bot, generator = _bot(
            visual_gate=visual_gate,
            image_generator=image_gen,
            resolver=resolver,
            images_dir=self.tmp / "stories",
        )
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _freeze_today(), _env(decision, score), _idea_env():
            ask = bot.handle(_msg(phrase))
            if visual_gate:
                self.assertIn("Какие макеты", ask[0].text)
                messages = bot.handle(_cb(visual))
            else:
                messages = ask
        return bot, generator, image_gen, messages

    def test_story_only_sends_image_caption_and_fields_not_post(self) -> None:
        from PIL import Image

        bot, generator, image_gen, messages = self._start("Сделай сторис про раков")

        texts = "\n".join(message.text for message in messages)
        self.assertNotIn("Черновик поста", texts)
        self.assertIn("Сторис: поля для проверки", texts)
        self.assertIn("Заголовок: Заголовок сторис", texts)
        self.assertIn("Оффер: Оффер сторис", texts)
        self.assertIn("Призыв: Записаться", texts)
        self.assertIn("Статус: Готов к проверке", texts)
        image_messages = [message for message in messages if message.photo_paths]
        self.assertEqual(len(image_messages), 1)
        image_message = image_messages[0]
        self.assertTrue(image_message.photo_caption)
        self.assertEqual(image_message.text, "Подпись сторис")
        story_path = Path(image_message.photo_paths[0])
        self.assertTrue(story_path.is_file())
        with Image.open(story_path) as rendered:
            self.assertEqual(rendered.size, (1080, 1920))
        self.assertEqual(len(generator.calls), 1)
        self.assertEqual(len(image_gen.calls), 1)
        self.assertTrue(image_gen.calls[0]["crop_story"])
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.post_format, "story")
        self.assertEqual(session.pending_post.post_format, "story")
        self.assertIn("fmt:post", str(messages[-1].reply_markup))

    def test_both_sends_post_card_and_story_with_disclaimer_in_caption(self) -> None:
        bot, generator, _image_gen, messages = self._start(
            "Пост и сторис про окрашивание"
        )

        texts = "\n".join(message.text for message in messages)
        self.assertIn("Черновик поста", texts)
        self.assertIn("Сторис: поля для проверки", texts)
        image_message = next(
            message
            for message in messages
            if message.photo_paths and message.photo_caption
        )
        self.assertIn(SHORT_DISCLAIMER, image_message.text)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.post_format, "both")
        self.assertEqual(session.pending_post.post_format, "both")
        overlay = compute_story_layout(session.pending_story).overlay_text
        self.assertNotIn(SHORT_DISCLAIMER, overlay)
        self.assertEqual(len(generator.calls), 1)

    def test_story_status_needs_revision(self) -> None:
        _bot_obj, _generator, _image_gen, messages = self._start(
            "Сделай сторис про раков", decision="needs_revision", score=50.0
        )
        texts = "\n".join(message.text for message in messages)
        self.assertIn("Статус: Требует правки", texts)
        self.assertTrue(any(message.photo_caption for message in messages))

    def test_story_uses_bank_template_as_background(self) -> None:
        from PIL import Image

        background = self.tmp / "template.png"
        Image.new("RGB", (1024, 1536), (20, 40, 60)).save(background, "PNG")
        resolver = _FakeResolver(
            files=(
                MediaFile(
                    file_id="file-1", name="template.png", local_path=background
                ),
            )
        )

        bot, generator, _image_gen, messages = self._start(
            "Сделай сторис про раков", visual="visual:bank", resolver=resolver
        )

        image_message = next(
            message
            for message in messages
            if message.photo_paths and message.photo_caption
        )
        self.assertNotEqual(Path(image_message.photo_paths[0]), background)
        with Image.open(image_message.photo_paths[0]) as rendered:
            self.assertEqual(rendered.size, (1080, 1920))
        self.assertEqual(len(generator.calls), 1)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.pending_post.visual_source, "drive")

    def test_font_missing_gives_caption_fields_as_text_without_photo(self) -> None:
        # Формат переключён кнопкой на карточке поста: фон генерируется,
        # но шрифты недоступны.
        bot, _generator, _image_gen, _messages = self._start(
            "Сделай пост про раков", visual_gate=False
        )
        missing = self.tmp / "missing.ttf"
        with patch.object(story_module, "FONT_BOLD", missing), patch.object(
            story_module, "FONT_REGULAR", missing
        ), _env():
            bot.handle(_cb("fmt:story"))
            messages = bot.handle(_cb("visual:generate"))
        texts = "\n".join(message.text for message in messages)
        self.assertIn(FONT_MISSING_TEXT, texts)
        self.assertIn("Подпись: Подпись сторис", texts)
        self.assertIn("Заголовок: Заголовок сторис", texts)
        self.assertIn("Оффер: Оффер сторис", texts)
        self.assertIn("Призыв: Записаться", texts)
        self.assertIn("Статус: Готов к проверке", texts)
        self.assertTrue(all(not message.photo_paths for message in messages))


class FormatButtonsTests(unittest.TestCase):
    """Пункт 6.1: кнопки fmt:… на карточке черновика."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.tmp = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_post_format_buttons_registry_and_keyboard_row(self) -> None:
        markup = keyboards.post_actions()
        buttons = [
            button
            for row in markup["inline_keyboard"]
            for button in row
        ]
        by_text = {button["text"]: button["callback_data"] for button in buttons}
        self.assertEqual(by_text["Пост"], "fmt:post")
        self.assertEqual(by_text["Сторис"], "fmt:story")
        self.assertEqual(by_text["Пост и сторис"], "fmt:both")
        for data in ("fmt:post", "fmt:story", "fmt:both"):
            self.assertIn(data, POST_FORMAT_CALLBACK_DATA)
            self.assertEqual(post_format_action(data), data.split(":", 1)[1])
        self.assertIsNone(post_format_action("post:approve"))

    def test_fmt_buttons_change_format_without_post_regeneration(self) -> None:
        bot, generator = _bot(visual_gate=False, images_dir=self.tmp / "stories")
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _freeze_today(), _env(), _idea_env():
            first = bot.handle(_msg("Сделай пост про раков"))
            self.assertIn("fmt:post", str(first[0].reply_markup))
            story = bot.handle(_cb("fmt:story"))
            both = bot.handle(_cb("fmt:both"))
            back = bot.handle(_cb("fmt:post"))
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(len(generator.calls), 1)
        self.assertEqual(session.post_format, "post")
        self.assertEqual(session.pending_post.post_format, "post")
        self.assertIn("Какие макеты", story[0].text)
        self.assertIn("Черновик поста", both[0].text)
        self.assertIn("Какие макеты", "\n".join(m.text for m in both))
        self.assertIn("Черновик поста", back[0].text)

    def test_fmt_story_then_visual_generate_overlays_without_post_regeneration(
        self,
    ) -> None:
        image_gen = _FakeImageGenerator(self.tmp / "generated")
        bot, generator = _bot(
            visual_gate=False,
            image_generator=image_gen,
            images_dir=self.tmp / "stories",
        )
        bot.handle(_cb("mode:post"))
        bot.handle(_cb("loc:TK"))
        with _freeze_today(), _env(), _idea_env():
            bot.handle(_msg("Сделай пост про раков"))
            question = bot.handle(_cb("fmt:story"))
            self.assertIn("Какие макеты", question[0].text)
            messages = bot.handle(_cb("visual:generate"))
        self.assertEqual(len(generator.calls), 1)
        image_message = next(
            message
            for message in messages
            if message.photo_paths and message.photo_caption
        )
        self.assertTrue(Path(image_message.photo_paths[0]).is_file())
        texts = "\n".join(message.text for message in messages)
        self.assertIn("Сторис: поля для проверки", texts)
        session = bot._sessions.get(CHAT_ID)
        self.assertEqual(session.post_format, "story")
        self.assertEqual(session.pending_post.post_format, "story")


if __name__ == "__main__":
    unittest.main()









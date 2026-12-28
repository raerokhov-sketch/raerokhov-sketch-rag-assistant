"""Запуск 12А: фон карточки «Свободные окошки» — без текста.

Проверяется: промпт окошек описывает только фон и запрещает текст; проверка
сгенерированного фона ``content.visual_text_check.has_text`` (один повтор,
предупреждение, устойчивость к ошибкам, выключатель ``SLOTS_BG_TEXT_CHECK``);
светлая плашка под логотипом карточки; другие форматы постов не затронуты.

Модель и проверка подменены: реальных обращений к сети и API нет.
"""

from __future__ import annotations

import base64
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from quality_fixtures import facts_tk, valid_post_tk

from rag_assistant import schedule as schedule_module
from rag_assistant.bot import handlers as handlers_module
from rag_assistant.bot.handlers import (
    SLOTS_BG_TEXT_WARNING,
    VISUAL_QUESTION_TEXT,
    TelegramBot,
)
from rag_assistant.config import CHAT_MODEL
from rag_assistant.content import free_slots as legacy_slots
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content import visual_text_check
from rag_assistant.content.media_bank import MediaResolution
from rag_assistant.content.slots_card import brand_plate_box, render_slots_card
from rag_assistant.content.visuals import (
    SLOTS_BG_CONSTRAINTS,
    build_image_prompt,
    generate_image,
    is_slots_background,
)

UTC = timezone.utc
TODAY = date(2026, 12, 25)
NOW = datetime(2026, 12, 25, 6, 40, tzinfo=UTC)  # 09:40 МСК
CHAT_ID = 1301
USER_ID = 1302
LOCATION = "TK"
# Слова прежнего описания визуала: их не должно быть ни в описании, ни в промпте.
OLD_VISUAL_WORDS = ("карточка", "заголовок", "список")


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Изоляция от .env: политика алкоголя и проверка фона задаются в тестах."""
    monkeypatch.setenv("ALCOHOL_POLICY", "")
    monkeypatch.setattr(handlers_module, "SLOTS_BG_TEXT_CHECK", True)
    monkeypatch.setattr(handlers_module, "SLOTS_BG_MAX_RETRIES", 1)
    # Эти тесты закрепляют режим photo из запуска 12А: фон от модели и панель
    # бота. Режим ai (запуск 12В) проверяется в tests/test_slots_ai_card.py.
    monkeypatch.setattr(handlers_module, "SLOTS_CARD_MODE", "photo")


def _slots(location_day: date = TODAY) -> slots_post.ScheduleSlots:
    """Окна двух мастеров Бабушкинской на дату."""
    return slots_post.ScheduleSlots(
        day=location_day,
        masters=(
            schedule_module.MasterWindows(
                master="Карина",
                windows=(schedule_module.FreeWindow(600, 1020),),
                position="Мастер маникюра и педикюра",
            ),
            schedule_module.MasterWindows(
                master="Ляля Ахметханова",
                windows=(schedule_module.FreeWindow(660, 780),),
                position="Мастер парикмахер",
            ),
        ),
        fetched_at=NOW,
    )


def _slots_draft():
    return slots_post.build_schedule_slots_draft(
        LOCATION, today=TODAY, slots=_slots(), facts=facts_tk()
    )



# --- промпт картинки ---------------------------------------------------------


def test_slots_prompt_is_background_only_without_text():
    """Промпт окошек: только фон, жёсткое ограничение на текст, без старых слов."""
    prompt = build_image_prompt(_slots_draft())

    assert SLOTS_BG_CONSTRAINTS[0] in prompt
    assert "только фон без текста" in prompt
    for fragment in (
        "букв",
        "цифр",
        "надписей",
        "вывесок",
        "табличек",
        "меню",
        "логотипов",
        "водяных знаков",
        "без людей",
    ):
        assert fragment in prompt, fragment
    lowered = prompt.lower()
    for word in OLD_VISUAL_WORDS:
        assert word not in lowered, word
    # Фон описан спокойным интерьером/текстурой со свободным местом под панель.
    assert "интерьер салона" in prompt
    assert "свободное место по центру и сверху справа" in prompt


def test_slots_prompt_excludes_post_text_with_times():
    """Текст публикации с временами в промпт окошек не попадает."""
    prompt = build_image_prompt(_slots_draft())

    assert "Карина" not in prompt
    assert "Мастер маникюра" not in prompt
    assert "Суть публикации" not in prompt


def test_slots_visual_descriptions_have_no_old_words():
    """Описания визуала обоих модулей окошек — фон, а не макет с текстом."""
    for visual in (slots_post.SLOTS_POST_VISUAL, legacy_slots.FREE_SLOTS_VISUAL):
        lowered = visual.lower()
        for word in OLD_VISUAL_WORDS:
            assert word not in lowered, (word, visual)
        assert "без людей" in lowered
        assert "мягкий свет" in lowered
        assert "приглушённые тона" in lowered
        assert "свободное место по центру и в правом верхнем углу" in lowered


def test_other_formats_keep_their_prompt():
    """Пост другого формата не получает ограничений фона окошек."""
    draft = valid_post_tk(visual_description="Светлый салон, кресло мастера.")

    prompt = build_image_prompt(draft, niche="beauty")

    assert not is_slots_background(draft)
    assert "только фон без текста" not in prompt
    assert "Иллюстрация для публикации" in prompt
    assert "Суть публикации" in prompt
    assert "Светлый салон, кресло мастера." in prompt


class _ImagesClient:
    """Фейковый клиент картинок: запоминает промпт, сети нет."""

    def __init__(self, payload: bytes = b"\x89PNG\r\n\x1a\nbackground") -> None:
        self.payload = payload
        self.calls: list[dict] = []
        self.images = SimpleNamespace(generate=self._generate)

    def _generate(self, **kwargs):
        self.calls.append(dict(kwargs))
        encoded = base64.b64encode(self.payload).decode("ascii")
        return SimpleNamespace(data=[SimpleNamespace(b64_json=encoded, url=None)])


def test_another_image_call_uses_the_same_slots_constraints(tmp_path):
    """«Другая картинка» и регенерация идут с теми же ограничениями промпта."""
    client = _ImagesClient()
    draft = _slots_draft()

    first = generate_image(
        draft, client=client, images_dir=tmp_path, model="gpt-image-2"
    )
    second = generate_image(
        draft, client=client, images_dir=tmp_path, model="gpt-image-2"
    )

    assert first.variant == 1 and second.variant == 2
    assert len(client.calls) == 2
    for call in client.calls:
        assert "только фон без текста" in call["prompt"]
        assert "Свободные окошки" in call["prompt"]
        for word in OLD_VISUAL_WORDS:
            assert word not in call["prompt"].lower(), word


# --- проверка текста на фоне (content.visual_text_check) ---------------------


def _png(tmp_path: Path, name: str = "bg.png") -> Path:
    path = tmp_path / name
    Image.new("RGB", (64, 96), (205, 200, 195)).save(path)
    return path


class _ChatClient:
    """Фейковая chat-модель с поддержкой изображений."""

    def __init__(self, *, answer: str = "", error: Exception | None = None) -> None:
        self.answer = answer
        self.error = error
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.answer))]
        )


def test_has_text_sends_image_and_reads_yes(tmp_path):
    client = _ChatClient(answer="Да.")

    verdict = visual_text_check.has_text(_png(tmp_path), client=client)

    assert verdict is True
    call = client.calls[0]
    assert call["model"] == CHAT_MODEL
    content = call["messages"][0]["content"]
    assert content[0]["type"] == "text"
    assert visual_text_check.VISION_QUESTION in content[0]["text"]
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_has_text_reads_no(tmp_path):
    client = _ChatClient(answer="нет")

    assert visual_text_check.has_text(_png(tmp_path), client=client) is False


def test_has_text_returns_none_on_api_error(tmp_path):
    client = _ChatClient(error=RuntimeError("model does not support images"))

    assert visual_text_check.has_text(_png(tmp_path), client=client) is None
    assert len(client.calls) == 1


def test_has_text_returns_none_for_missing_file(tmp_path):
    missing = tmp_path / "no-such-background.png"

    assert visual_text_check.has_text(missing) is None


def test_parse_answer_handles_unknown_reply():
    assert visual_text_check.parse_answer("Да.") is True
    assert visual_text_check.parse_answer("NO") is False
    assert visual_text_check.parse_answer("не уверен") is None
    assert visual_text_check.parse_answer("") is None



# --- бот: генерация фона окошек с проверкой ---------------------------------


class _Writer:
    client = None

    def read_plans(self):
        return []

    def read_publications(self):
        return []

    def find_plan_row(self, *args, **kwargs):
        return None


class _Resolver:
    def resolve(self, *args, **kwargs):
        return MediaResolution()


class _RecordingGenerator:
    """Фейковый генератор: настоящие PNG-файлы, без обращения к модели."""

    def __init__(self, directory: Path, *, fail_at: int | None = None) -> None:
        self.directory = directory
        self.fail_at = fail_at
        self.calls: list[dict] = []

    def __call__(self, draft, crop_story: bool = False):
        self.calls.append({"draft": draft, "crop_story": crop_story})
        number = len(self.calls)
        if self.fail_at is not None and number == self.fail_at:
            raise RuntimeError("генерация недоступна")
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"bg-{number}.png"
        Image.new("RGB", (1024, 1536), (210, 200, 190)).save(path)
        return SimpleNamespace(
            path=path, model="gpt-image-2", size="1024x1536", variant=number
        )


def _bot(monkeypatch, tmp_path, *, generator, checker=None, visual_gate: bool = True):
    monkeypatch.setattr(handlers_module, "project_today", lambda now=None: TODAY)
    monkeypatch.setattr(
        handlers_module,
        "collect_schedule_slots",
        lambda location_id, day: _slots() if day == TODAY else None,
    )
    monkeypatch.setattr(
        handlers_module,
        "validate_post_draft",
        lambda *args, **kwargs: SimpleNamespace(
            decision="approve", score=95.0, issues=()
        ),
    )
    monkeypatch.setattr(
        handlers_module,
        "save_validation_report",
        lambda *args, **kwargs: "report.json",
    )
    monkeypatch.setattr(
        handlers_module, "save_post_draft", lambda *args, **kwargs: None
    )
    return TelegramBot(
        writer_factory=lambda: _Writer(),
        facts_factory=lambda location_id, platform="Telegram": facts_tk(),
        media_resolver_factory=lambda: _Resolver(),
        image_generator_factory=generator,
        slots_bg_text_checker=checker,
        visual_gate=visual_gate,
        story_images_dir=tmp_path / "story",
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


def _texts(messages) -> str:
    return "\n".join(str(getattr(item, "text", "")) for item in messages)


def _first_image(bot: TelegramBot):
    """Просит окошки и жмёт «Сгенерировать картинку» (первая генерация)."""
    bot.handle(_cb("mode:post"))
    bot.handle(_cb("loc:TK"))
    question = bot.handle(_msg("Сделай свободные окошки на сегодня"))
    assert VISUAL_QUESTION_TEXT in question[0].text
    return bot.handle(_cb("visual:generate"))



def test_background_with_text_is_regenerated_once_with_warning(monkeypatch, tmp_path):
    """has_text=True: ровно один повтор, затем предупреждение (не падение)."""
    generator = _RecordingGenerator(tmp_path / "images")
    checks: list = []
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        checker=lambda path: checks.append(path) or True,
    )

    messages = _first_image(bot)

    assert len(generator.calls) == 2
    assert len(checks) == 2
    assert SLOTS_BG_TEXT_WARNING in _texts(messages)
    assert messages[0].photo_paths


def test_background_check_error_does_not_repeat_or_crash(monkeypatch, tmp_path):
    """has_text=None (модель без картинок, сеть): без повтора и предупреждения."""
    generator = _RecordingGenerator(tmp_path / "images")
    bot = _bot(monkeypatch, tmp_path, generator=generator, checker=lambda path: None)

    messages = _first_image(bot)

    assert len(generator.calls) == 1
    assert SLOTS_BG_TEXT_WARNING not in _texts(messages)
    assert "Картинка сгенерирована" in _texts(messages)


def test_background_check_exception_is_ignored(monkeypatch, tmp_path):
    """Упавшая проверка ведёт себя как ошибка: генерация продолжается."""

    def broken(path):
        raise RuntimeError("сеть недоступна")

    generator = _RecordingGenerator(tmp_path / "images")
    bot = _bot(monkeypatch, tmp_path, generator=generator, checker=broken)

    messages = _first_image(bot)

    assert len(generator.calls) == 1
    assert SLOTS_BG_TEXT_WARNING not in _texts(messages)


def test_background_without_text_has_no_warning(monkeypatch, tmp_path):
    """has_text=False: повтор не нужен, предупреждения нет."""
    generator = _RecordingGenerator(tmp_path / "images")
    bot = _bot(monkeypatch, tmp_path, generator=generator, checker=lambda path: False)

    messages = _first_image(bot)

    assert len(generator.calls) == 1
    assert SLOTS_BG_TEXT_WARNING not in _texts(messages)


def test_text_check_switch_off_skips_verification(monkeypatch, tmp_path):
    """SLOTS_BG_TEXT_CHECK=false: проверка не вызывается вовсе."""
    monkeypatch.setattr(handlers_module, "SLOTS_BG_TEXT_CHECK", False)
    generator = _RecordingGenerator(tmp_path / "images")
    checks: list = []
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        checker=lambda path: checks.append(path) or True,
    )

    messages = _first_image(bot)

    assert len(generator.calls) == 1
    assert checks == []
    assert SLOTS_BG_TEXT_WARNING not in _texts(messages)


def test_another_image_button_checks_background_too(monkeypatch, tmp_path):
    """«Другая картинка» проходит ту же проверку и даёт предупреждение."""
    generator = _RecordingGenerator(tmp_path / "images")
    bot = _bot(monkeypatch, tmp_path, generator=generator, checker=lambda path: True)

    _first_image(bot)
    assert len(generator.calls) == 2
    messages = bot.handle(_cb("visual:another"))

    assert len(generator.calls) == 4
    assert SLOTS_BG_TEXT_WARNING in _texts(messages)
    assert "visual:another" in str(messages[0].reply_markup)


def test_other_formats_are_not_checked(monkeypatch, tmp_path):
    """Фон обычного поста не проверяется: ограничение только для окошек."""
    generator = _RecordingGenerator(tmp_path / "images")
    checks: list = []
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        checker=lambda path: checks.append(path) or True,
        visual_gate=False,
    )

    result, warning = bot._generate_image_checked(valid_post_tk(), generator)

    assert warning == ""
    assert checks == []
    assert len(generator.calls) == 1
    assert Path(result.path).exists()



# --- карточка: плашка под логотипом ----------------------------------------


def _intersects(first, second) -> bool:
    return not (
        first[2] <= second[0]
        or first[0] >= second[2]
        or first[3] <= second[1]
        or first[1] >= second[3]
    )


def test_logo_plate_is_present_and_does_not_overlap_panel(tmp_path):
    """Светлая плашка под логотипом на светлом фоне; панель слотов не задета."""
    source = tmp_path / "light-bg.png"
    colour = (205, 200, 195)
    Image.new("RGB", (1024, 1536), colour).save(source)
    sections = slots_post.slots_sections(_slots())

    card = render_slots_card(source, sections, location_id="TK")

    assert card.brand_box is not None and card.panel_box is not None
    plate = brand_plate_box(card.brand_box, card.width)
    assert not _intersects(plate, card.panel_box)
    assert not _intersects(card.brand_box, card.panel_box)
    # Плашка светлее фона: проба по нижней кромке, где нет самого логотипа.
    probe = ((plate[0] + plate[2]) // 2, plate[3] - 3)
    with Image.open(card.path) as rendered:
        pixel = rendered.getpixel(probe)
        corner = rendered.getpixel((8, 8))
    assert all(pixel[index] > colour[index] for index in range(3)), pixel
    assert corner == colour


def test_card_without_brand_has_no_plate(tmp_path):
    """brand=False: плашки и логотипа нет, фон в углу не меняется."""
    source = tmp_path / "light-bg2.png"
    colour = (205, 200, 195)
    Image.new("RGB", (1024, 1536), colour).save(source)

    card = render_slots_card(
        source, slots_post.slots_sections(_slots()), location_id="TK", brand=False
    )

    with Image.open(card.path) as rendered:
        pixel = rendered.getpixel((card.width - 20, 20))
    assert pixel == colour


"""Запуск 12В: AI-карточка «Свободные окошки» — список окон и проверка цифр.

Проверяется: промпт ai-режима с дословными строками слотов и ограничениями;
бот не накладывает панель на AI-карточку (только бренд); проверка цифр
``verify_slots_card`` и повторы; предупреждение при непроверенной карточке;
единая функция построения карточки на всех трёх путях; пожелание по стилю
(``visual_wish``) и кнопка «Стиль»; правило дубля CQG для формата; режимы plain
и photo; плашка логотипа не пересекает карточку; другие форматы не затронуты.

Модель, проверка и генерация подменены: сети и реального API нет.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageChops
from quality_fixtures import facts_tk, valid_post_tk

from rag_assistant import schedule as schedule_module
from rag_assistant.bot import handlers as handlers_module
from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content import slots_card, slots_visual, visual_text_check
from rag_assistant.content.media_bank import MediaResolution
from rag_assistant.content.policies import DEFAULT_POLICY_DIR, load_content_policy
from rag_assistant.content.quality_gate import check_duplicate_recent
from rag_assistant.content.visuals import (
    SLOTS_AI_HEADER,
    build_slots_card_prompt,
    sanitize_visual_wish,
    size_for_format,
)

UTC = timezone.utc
TODAY = date(2026, 12, 25)
NOW = datetime(2026, 12, 25, 6, 40, tzinfo=UTC)  # 09:40 МСК
CHAT_ID = 1401
USER_ID = 1402
LOCATION = "TK"
POSITION_1 = "Мастер маникюра и педикюра"
POSITION_2 = "Мастер парикмахер"
# Ровно эти строки должны попасть в промпт и на карточку.
EXPECTED_LINES = (
    "Свободные окошки",
    "Сегодня, 25 декабря",
    POSITION_1,
    "Карина: 10:00",
    "Людмила: 10:00, 13:00",
    POSITION_2,
    "Ляля: 11:00",
)
BASE_COLOUR = (210, 200, 190)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Изоляция от .env: режим и проверки задаются только в тестах."""
    monkeypatch.setenv("ALCOHOL_POLICY", "")
    monkeypatch.setattr(handlers_module, "SLOTS_CARD_MODE", "ai")
    monkeypatch.setattr(handlers_module, "SLOTS_AI_MAX_RETRIES", 2)
    monkeypatch.setattr(handlers_module, "SLOTS_AI_ON_UNVERIFIED", "warn")
    monkeypatch.setattr(handlers_module, "SLOTS_BG_TEXT_CHECK", True)
    monkeypatch.setattr(handlers_module, "SLOTS_BG_MAX_RETRIES", 1)


def _slots(location_day: date = TODAY):
    """Окна двух должностей с предсказуемыми временами начала."""
    return slots_post.ScheduleSlots(
        day=location_day,
        masters=(
            schedule_module.MasterWindows(
                master="Карина",
                windows=(schedule_module.FreeWindow(600, 660),),
                position=POSITION_1,
            ),
            schedule_module.MasterWindows(
                master="Людмила",
                windows=(schedule_module.FreeWindow(600, 960),),
                position=POSITION_1,
            ),
            schedule_module.MasterWindows(
                master="Ляля Ахметханова",
                windows=(schedule_module.FreeWindow(660, 780),),
                position=POSITION_2,
            ),
        ),
        fetched_at=NOW,
    )


def _sections():
    return slots_post.slots_sections(_slots(), today=TODAY)


def _draft():
    return slots_post.build_schedule_slots_draft(
        LOCATION, today=TODAY, slots=_slots(), facts=facts_tk()
    )


# --- промпт ai-режима -------------------------------------------------------


def test_ai_prompt_lists_slot_lines_verbatim():
    prompt = build_slots_card_prompt(_draft(), EXPECTED_LINES)

    assert SLOTS_AI_HEADER in prompt
    for line in EXPECTED_LINES:
        assert line in prompt, line
    assert "дословно" in prompt
    assert "не меняй" in prompt


def test_ai_prompt_forbids_other_text_and_keeps_brand_corner_empty():
    prompt = build_slots_card_prompt(_draft(), EXPECTED_LINES)
    lowered = prompt.lower()

    assert "никакого другого текста" in lowered
    for fragment in ("логотипов", "телефонов", "адресов", "цен", "водяных знаков"):
        assert fragment in lowered, fragment
    assert "правый верхний угол" in lowered
    assert "25% ширины" in prompt and "12% высоты" in prompt
    assert "оставь пустым" in lowered
    assert "крупный" in lowered and "по центру" in lowered
    assert "вертикальный" in lowered
    # Режим ai — это карточка с текстом, а не фон 12А.
    assert "только фон без текста" not in lowered


def test_ai_prompt_style_wish_does_not_change_card_lines():
    prompt = build_slots_card_prompt(
        _draft(), EXPECTED_LINES, visual_wish="добавь новогоднее настроение"
    )

    assert "новогоднее настроение" in prompt
    assert "текст карточки не меняется" in prompt
    for line in EXPECTED_LINES:
        assert line in prompt, line
    assert slots_card.card_lines(_sections()) == EXPECTED_LINES


def test_style_wish_with_discount_is_not_put_on_the_card():
    wish, dropped = sanitize_visual_wish(
        "со скидкой 50%, добавь новогоднее настроение"
    )

    assert "скидк" not in wish.lower()
    assert "новогоднее настроение" in wish
    assert "скидкой" in dropped
    prompt = build_slots_card_prompt(
        _draft(), EXPECTED_LINES, visual_wish="со скидкой 50%"
    )
    # Блок пожелания не попадает в промпт: данных о скидке нет.
    assert "Пожелание по оформлению" not in prompt
    assert "50%" not in prompt
    assert "новогоднее настроение" not in prompt
    for line in EXPECTED_LINES:
        assert line in prompt, line


# --- проверка цифр (visual_text_check) -------------------------------------


def _png(tmp_path: Path, name: str = "card.png") -> Path:
    path = tmp_path / name
    Image.new("RGB", (1024, 1536), BASE_COLOUR).save(path)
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


def _expected():
    return slots_card.slots_expectation(_sections())


def _slots_json(*, names, times) -> str:
    payload = {
        "positions": [POSITION_1, POSITION_2],
        "names": list(names),
        "times": list(times),
    }
    return "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"


def test_verify_slots_card_true_on_exact_match(tmp_path):
    client = _ChatClient(
        answer=_slots_json(
            names=["Карина", "Людмила", "Ляля"],
            times=["10:00", "11:00", "13:00"],
        )
    )

    verdict = visual_text_check.verify_slots_card(
        _png(tmp_path), _expected(), client=client
    )

    assert verdict is True
    content = client.calls[0]["messages"][0]["content"]
    assert visual_text_check.SLOTS_QUESTION in content[0]["text"]
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_verify_slots_card_false_on_substituted_time(tmp_path):
    client = _ChatClient(
        answer=_slots_json(
            names=["Карина", "Людмила", "Ляля"],
            times=["10:00", "11:00", "15:00"],
        )
    )

    assert (
        visual_text_check.verify_slots_card(
            _png(tmp_path), _expected(), client=client
        )
        is False
    )


def test_verify_slots_card_false_on_extra_time(tmp_path):
    client = _ChatClient(
        answer=_slots_json(
            names=["Карина", "Людмила", "Ляля"],
            times=["10:00", "11:00", "13:00", "16:30"],
        )
    )

    assert (
        visual_text_check.verify_slots_card(
            _png(tmp_path), _expected(), client=client
        )
        is False
    )


def test_verify_slots_card_false_on_extra_name(tmp_path):
    client = _ChatClient(
        answer=_slots_json(
            names=["Карина", "Людмила", "Ляля", "Ольга"],
            times=["10:00", "11:00", "13:00"],
        )
    )

    assert (
        visual_text_check.verify_slots_card(
            _png(tmp_path), _expected(), client=client
        )
        is False
    )


def test_verify_slots_card_none_for_unrecognized_answer(tmp_path):
    client = _ChatClient(answer="не вижу никакого текста, извините")

    assert (
        visual_text_check.verify_slots_card(
            _png(tmp_path), _expected(), client=client
        )
        is None
    )


def test_verify_slots_card_none_on_model_error(tmp_path):
    client = _ChatClient(error=RuntimeError("model does not support images"))

    assert (
        visual_text_check.verify_slots_card(
            _png(tmp_path), _expected(), client=client
        )
        is None
    )


def test_verify_slots_card_ignores_case_dots_and_dashes(tmp_path):
    client = _ChatClient(
        answer=_slots_json(
            names=["КАРИНА", " людмила ", "Ляля"],
            times=["10.00", "11-00", "13:00"],
        )
    )

    assert (
        visual_text_check.verify_slots_card(
            _png(tmp_path), _expected(), client=client
        )
        is True
    )


def test_parse_slots_answer_survives_garbage():
    parsed = visual_text_check.parse_slots_answer(
        'Вот результат: ```json {"имена": ["Карина"], '
        '"времена": "10:00; 13:00",} ``` конец'
    )

    assert parsed is not None
    assert parsed["names"] == ("Карина",)
    assert parsed["times"] == ("10:00", "13:00")
    assert visual_text_check.parse_slots_answer("не знаю") is None


# --- бот: единая карточка и ai-режим --------------------------------------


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


class _Generator:
    """Фейковая генерация: настоящие PNG в tmp, промпты запоминаются."""

    def __init__(self, directory: Path, *, colour=BASE_COLOUR) -> None:
        self.directory = directory
        self.colour = colour
        self.prompts: list[str | None] = []
        self.calls: list[dict] = []

    def __call__(self, draft, crop_story=False, prompt=None):
        self.calls.append({"draft": draft, "crop_story": crop_story})
        self.prompts.append(prompt)
        number = len(self.calls)
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"bg-{number}.png"
        Image.new("RGB", (1024, 1536), self.colour).save(path)
        return SimpleNamespace(
            path=path, model="gpt-image-2", size="1024x1536", variant=number
        )


def _bot(
    monkeypatch,
    tmp_path,
    *,
    generator=None,
    verifier=None,
    checker=None,
    visual_gate=True,
):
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
        handlers_module, "save_validation_report", lambda *args, **kwargs: "report.json"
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
        slots_card_verifier=verifier,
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


def _photos(messages) -> list[str]:
    paths: list[str] = []
    for message in messages:
        paths.extend(str(item) for item in (message.photo_paths or ()))
    return paths


def _session(bot: TelegramBot):
    return bot._sessions.get(CHAT_ID)


def _ask_and_generate(bot: TelegramBot) -> list:
    """Первая картинка окошек: вопрос о макетах → «Сгенерировать картинку»."""
    bot.handle(_cb("mode:post"))
    bot.handle(_cb("loc:TK"))
    question = bot.handle(_msg("Сделай свободные окошки на сегодня"))
    assert "Какие макеты" in _texts(question)
    return bot.handle(_cb("visual:generate"))


def _panel_calls(monkeypatch):
    """Считает наложения панели со слотами (render_slots_card в slots_card)."""
    calls: list[tuple] = []
    real = slots_card.render_slots_card

    def counting(*args, **kwargs):
        calls.append((args, kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(slots_card, "render_slots_card", counting)
    return calls


def test_ai_card_keeps_slots_and_no_bot_panel(monkeypatch, tmp_path):
    panels = _panel_calls(monkeypatch)
    generator = _Generator(tmp_path / "images")
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        verifier=lambda path, expected: True,
    )

    messages = _ask_and_generate(bot)

    photos = _photos(messages)
    assert photos and Path(photos[0]).is_file()
    # Панель бота на AI-карточку не накладывается.
    assert panels == []
    assert len(generator.calls) == 1
    prompt = generator.prompts[0]
    assert prompt is not None
    for line in EXPECTED_LINES:
        assert line in prompt, line
    with Image.open(photos[0]) as card:
        assert card.size == (1024, 1536)
        # Фон карточки виден: тёмная вуаль панели со слотами не нарисована.
        assert card.getpixel((card.width // 2, int(card.height * 0.5))) == BASE_COLOUR
        # Внизу — блок контактов из профиля локации (его рисует бот).
        assert card.getpixel((card.width // 2, int(card.height * 0.93))) != BASE_COLOUR


def test_ai_card_shows_profile_contacts(monkeypatch, tmp_path):
    """SLOTS_CARD_MODE=ai: контакты рисует бот, модель получает пустую зону.

    В промпте нет ни телефона, ни адреса, ни ссылки онлайн-записи, ни Telegram:
    контакты берутся только из профиля локации и накладываются Pillow поверх
    готовой карточки — ровно в ту полосу, которая в промпте оставлена пустой.
    """
    generator = _Generator(tmp_path / "images")
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        verifier=lambda path, expected: True,
    )

    messages = _ask_and_generate(bot)

    photos = _photos(messages)
    assert photos and Path(photos[0]).is_file()
    session = _session(bot)
    contacts = session.slots_contacts
    profile = facts_tk().profile
    # Данные блока — только из профиля локации.
    assert contacts
    for key, label in (
        ("address", "Адрес:"),
        ("phone", "Телефон:"),
        ("telegram", "Telegram:"),
        ("booking_url", "Онлайн-запись:"),
    ):
        assert label in "\n".join(contacts), label
        assert any(profile[key] in line for line in contacts), key

    # В промпте модели нет контактов: ни значений, ни подписей блока.
    prompt = generator.prompts[0] or ""
    for key in ("address", "phone", "telegram", "booking_url"):
        assert profile[key] not in prompt, key
    for label in ("Адрес:", "Телефон:", "Онлайн-запись:"):
        assert label not in prompt, label

    # Пустая зона внизу считается тем же кодом, что и отрисовка контактов.
    size = size_for_format("Свободные окошки")
    zone = slots_card.contacts_zone(size, contacts)
    assert zone is not None
    percent = slots_card.contacts_zone_percent(size, contacts)
    assert percent > 0
    assert f"Нижние {percent}%" in prompt

    # На итоговой картинке блок контактов есть и лежит в резервной зоне.
    source = tmp_path / "images" / "bg-1.png"
    without_contacts, _ = slots_card.brand_slots_card(
        source, LOCATION, output_dir=tmp_path / "no_contacts"
    )
    with Image.open(photos[0]) as card, Image.open(without_contacts) as plain:
        diff = ImageChops.difference(
            card.convert("RGB"), plain.convert("RGB")
        ).getbbox()
        assert diff is not None
        assert diff[1] >= zone[0] - 2 and diff[3] <= zone[1] + 2
        band = card.convert("L").crop((0, zone[0], card.width, zone[1]))
        bright = sum(1 for value in band.getdata() if value > 200)
        assert bright > 200


def test_ai_card_retries_max_times_then_uses_plain(monkeypatch, tmp_path):
    generator = _Generator(tmp_path / "images")
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        verifier=lambda path, expected: False,
    )

    messages = _ask_and_generate(bot)

    assert len(generator.calls) == 3  # первая попытка и две по SLOTS_AI_MAX_RETRIES
    assert slots_visual.AI_FALLBACK_TEXT in _texts(messages)
    photos = _photos(messages)
    assert photos and Path(photos[0]).is_file()
    assert "-plain-" in Path(photos[0]).name


def test_ai_card_unverified_shows_warning_and_slots(monkeypatch, tmp_path):
    generator = _Generator(tmp_path / "images")
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        verifier=lambda path, expected: None,
    )

    messages = _ask_and_generate(bot)

    texts = _texts(messages)
    assert len(generator.calls) == 1
    assert slots_visual.AI_UNVERIFIED_LINE in texts
    assert slots_visual.EXPECTED_SLOTS_PREFIX in texts
    assert "Карина: 10:00" in texts
    assert _photos(messages)


def test_ai_card_unverified_with_plain_setting_builds_exact_card(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(handlers_module, "SLOTS_AI_ON_UNVERIFIED", "plain")
    generator = _Generator(tmp_path / "images")
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        verifier=lambda path, expected: None,
    )

    messages = _ask_and_generate(bot)

    assert slots_visual.AI_UNVERIFIED_PLAIN_TEXT in _texts(messages)
    photos = _photos(messages)
    assert photos and "-plain-" in Path(photos[0]).name


def test_other_formats_keep_their_prompt():
    from rag_assistant.content.visuals import build_image_prompt, is_slots_background

    draft = valid_post_tk(visual_description="Светлый салон, кресло мастера.")

    prompt = build_image_prompt(draft, niche="beauty")

    assert not is_slots_background(draft)
    assert "Иллюстрация для публикации" in prompt
    assert SLOTS_AI_HEADER not in prompt
    assert "Светлый салон, кресло мастера." in prompt


# --- один путь построения карточки: первая, «Другая», стиль ----------------


def test_three_paths_use_one_card_function(monkeypatch, tmp_path):
    calls: list[dict] = []
    real = handlers_module.build_slots_card

    def spy(*args, **kwargs):
        calls.append(
            {
                "sections": args[1],
                "mode": kwargs.get("mode"),
                "wish": kwargs.get("visual_wish"),
            }
        )
        return real(*args, **kwargs)

    monkeypatch.setattr(handlers_module, "build_slots_card", spy)
    generator = _Generator(tmp_path / "images")
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        verifier=lambda path, expected: True,
    )

    first = _ask_and_generate(bot)
    another = bot.handle(_cb("visual:another"))
    bot.handle(_cb("visual:style"))
    styled = bot.handle(_msg("в синих тонах"))

    for messages in (first, another, styled):
        photos = _photos(messages)
        assert photos and Path(photos[0]).is_file()
    assert len(calls) == 3
    for call in calls:
        assert call["mode"] == "ai"
        assert call["sections"], "карточка без секций окон"
    assert calls[0]["wish"] == ""
    assert calls[2]["wish"] == "в синих тонах"


def test_style_button_saves_wish_and_regenerates(monkeypatch, tmp_path):
    generator = _Generator(tmp_path / "images")
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        verifier=lambda path, expected: True,
    )
    _ask_and_generate(bot)
    draft_before = _session(bot).pending_post
    lines_before = slots_card.card_lines(_sections())

    ask = bot.handle(_cb("visual:style"))

    assert handlers_module.SLOTS_STYLE_ASK_TEXT in _texts(ask)
    assert _session(bot).awaiting_visual_style is True

    messages = bot.handle(_msg("в синих тонах"))

    draft_after = _session(bot).pending_post
    assert draft_after.visual_wish == "в синих тонах"
    assert "visual:style" in str(messages[0].reply_markup)
    assert _photos(messages) and Path(_photos(messages)[0]).is_file()
    # Пожелание меняет только оформление: строки карточки те же.
    assert slots_card.card_lines(_sections()) == lines_before
    assert draft_after.text == draft_before.text
    prompt = generator.prompts[-1] or ""
    assert "в синих тонах" in prompt
    for line in EXPECTED_LINES:
        assert line in prompt, line


def test_style_button_asks_again_on_empty_phrase(monkeypatch, tmp_path):
    generator = _Generator(tmp_path / "images")
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        verifier=lambda path, expected: True,
    )
    _ask_and_generate(bot)
    bot.handle(_cb("visual:style"))

    messages = bot.handle(_msg("123 %%%"))

    assert handlers_module.SLOTS_STYLE_EMPTY_TEXT in _texts(messages)
    assert _session(bot).awaiting_visual_style is True


def test_wish_is_taken_from_the_original_request(monkeypatch, tmp_path):
    generator = _Generator(tmp_path / "images")
    bot = _bot(
        monkeypatch,
        tmp_path,
        generator=generator,
        verifier=lambda path, expected: True,
    )
    bot.handle(_cb("mode:post"))
    bot.handle(_cb("loc:TK"))
    bot.handle(
        _msg("Сделай свободные окошки на сегодня, добавь новогоднее настроение")
    )

    bot.handle(_cb("visual:generate"))

    draft = _session(bot).pending_post
    assert draft.visual_wish == "новогоднее настроение"
    prompt = generator.prompts[0] or ""
    assert "новогоднее настроение" in prompt
    for line in EXPECTED_LINES:
        assert line in prompt, line


# --- режимы plain и photo --------------------------------------------------


def test_plain_mode_draws_card_without_model(monkeypatch, tmp_path):
    monkeypatch.setattr(handlers_module, "SLOTS_CARD_MODE", "plain")

    def boom(draft, crop_story=False, prompt=None):
        raise AssertionError("в режиме plain модель не вызывается")

    bot = _bot(monkeypatch, tmp_path, generator=boom, verifier=None)

    messages = _ask_and_generate(bot)

    assert handlers_module.VISUAL_PLAIN_TEXT in _texts(messages)
    photos = _photos(messages)
    assert photos and Path(photos[0]).is_file()
    with Image.open(photos[0]) as card:
        assert card.size == (1024, 1536)
    assert _session(bot).pending_post.visual_source == "plain"


def test_photo_mode_keeps_background_and_bot_panel(monkeypatch, tmp_path):
    monkeypatch.setattr(handlers_module, "SLOTS_CARD_MODE", "photo")
    panels = _panel_calls(monkeypatch)
    generator = _Generator(tmp_path / "images")
    bot = _bot(
        monkeypatch, tmp_path, generator=generator, checker=lambda path: False
    )

    messages = _ask_and_generate(bot)

    assert panels, "в режиме photo панель бота должна накладываться"
    photos = _photos(messages)
    assert photos and Path(photos[0]).is_file()
    with Image.open(photos[0]) as card:
        # Панель затемняет нижнюю часть фона.
        assert card.getpixel((card.width // 2, int(card.height * 0.8))) != BASE_COLOUR
    assert "Картинка сгенерирована" in _texts(messages)


# --- дубль CQG для «Свободных окошек» --------------------------------------


def _recent(**overrides):
    draft = _draft()
    row = {
        "publication_id": "pub-old",
        "date": TODAY.isoformat(),
        "location_id": LOCATION,
        "title": draft.title,
        "topic": draft.topic,
        "text": draft.text,
        "cta": draft.cta,
    }
    row.update(overrides)
    return row


def test_cqg_duplicate_requires_same_date_and_slots():
    policy = load_content_policy("beauty", policy_dir=DEFAULT_POLICY_DIR)
    draft = _draft()

    same = check_duplicate_recent(draft, [_recent()], policy)
    assert [issue.code for issue in same] == ["duplicate_recent"]

    other_slots = _recent(text=draft.text.replace("13:00", "18:00"))
    assert check_duplicate_recent(draft, [other_slots], policy) == []

    other_date = _recent(date="2026-12-24")
    assert check_duplicate_recent(draft, [other_date], policy) == []

    # Тот же заголовок, но другая дата и окна — не дубль: заголовок не сравнивается.
    same_title = _recent(
        date="2026-12-24", text="Свободные окошки\n\nКарина: 09:00"
    )
    assert check_duplicate_recent(draft, [same_title], policy) == []


def test_cqg_regular_posts_keep_title_check():
    policy = load_content_policy("beauty", policy_dir=DEFAULT_POLICY_DIR)
    draft = valid_post_tk()
    recent = [
        {
            "publication_id": "pub-old",
            "date": "2026-12-01",
            "location_id": "TK",
            "title": draft.title,
            "text": "",
            "cta": "",
        }
    ]

    codes = [issue.code for issue in check_duplicate_recent(draft, recent, policy)]

    assert "duplicate_recent" in codes


# --- плашка логотипа не пересекает карточку --------------------------------


def _intersects(first, second) -> bool:
    return not (
        first[2] <= second[0]
        or first[0] >= second[2]
        or first[3] <= second[1]
        or first[1] >= second[3]
    )


def test_plain_card_plate_does_not_overlap_panel(tmp_path):
    card = slots_card.render_plain_slots_card(
        _sections(), location_id="TK", name="preview", output_dir=tmp_path
    )

    assert card.brand_box is not None and card.panel_box is not None
    plate = slots_card.brand_plate_box(card.brand_box, card.width)
    assert not _intersects(plate, card.panel_box)
    assert not _intersects(card.brand_box, card.panel_box)
    assert " ".join(card.lines[:2]) == "Свободные окошки"
    assert "Карина: 10:00" in card.lines


def test_ai_brand_plate_stays_in_top_right(tmp_path):
    from rag_assistant.content.branding import post_brand_box

    source = tmp_path / "ai-card.png"
    Image.new("RGB", (1024, 1536), BASE_COLOUR).save(source)

    path, method = slots_card.brand_slots_card(source, "TK")

    assert path.is_file() and method
    brand_box = post_brand_box(1024, 1536, "TK")
    assert brand_box is not None
    plate = slots_card.brand_plate_box(brand_box, 1024)
    assert plate[0] >= int(1024 * 0.6)
    assert plate[3] <= int(1536 * 0.2)
    assert plate[2] <= 1024 and plate[1] >= 0
    # Правый верхний угол занят плашкой, середина карточки не тронута.
    with Image.open(path) as card:
        assert card.getpixel((512, 768)) == BASE_COLOUR






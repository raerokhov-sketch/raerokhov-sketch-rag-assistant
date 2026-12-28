"""Запуск 14: активные области сторис на карточке «Свободные окошки».

Проверяется: строки телефона, Telegram и онлайн-записи получают прямоугольные
области (доли 0..1) и ссылки только для локаций из ``STORY_LINK_LOCATIONS``;
области лежат в безопасной зоне сторис и не пересекаются; значения берутся из
профиля локации и переопределений ``STORY_LINK_*``; схема телефона
``STORY_PHONE_LINK_MODE`` (tel / tme / none); строки «Свободные окна
сформированы на ЧЧ:ММ МСК» и «Актуальность уточняйте у администратора»; в
промпт AI-карточки не попадают телефон, адрес и ссылки; области и аккаунт
сохраняются в JSON черновика; другие форматы постов не затронуты.

Профили, телефоны, ссылки и ``@username`` — вымышленные. Модель, проверка цифр
и генерация подменены: сети и реального API нет.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from rag_assistant import config, schedule as schedule_module
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content import slots_card, slots_visual, story_links
from rag_assistant.content.contacts import contacts_from_profile
from rag_assistant.content.drafts import PostDraft, load_post_draft, save_post_draft
from rag_assistant.content.safety import FREE_SLOTS_FORMAT
from rag_assistant.content.visuals import (
    build_image_prompt,
    build_slots_card_prompt,
)

UTC = timezone.utc
TODAY = date(2026, 12, 25)
NOW = datetime(2026, 12, 25, 6, 40, tzinfo=UTC)  # 09:40 МСК
CLOCK = "09:40"
CHAT_ID = 1414
LOCATION = "TK_BB"
OTHER_LOCATION = "TK_BL"
# Вымышленные данные профиля: номер числом с «.0», как в таблице.
PROFILE = {
    "address": "Москва, ул. Тестовая, 1",
    "phone": "9000000000.0",
    "telegram": "@test_salon",
    "booking_url": "https://booking-test.example/salon",
    "hours": "10:00–21:00",
}
PHONE_DISPLAY = "+7 (900) 000-00-00"
PHONE_TEL = "tel:+79000000000"
PHONE_TME = "https://t.me/+79000000000"
TELEGRAM_URL = "https://t.me/test_salon"
BASE_COLOUR = (60, 90, 120)
SAFE_NOTE = "Актуальность уточняйте у администратора"


@pytest.fixture(autouse=True)
def _isolated_story_env(monkeypatch):
    """Изоляция от .env: настройки сторис задаются только в тестах."""
    for name in ("STORY_LINK_LOCATIONS", "STORY_PHONE_LINK_MODE"):
        monkeypatch.delenv(name, raising=False)
    for code in (LOCATION, OTHER_LOCATION, "TK"):
        for prefix in (
            "STORY_ACCOUNT_",
            "STORY_LINK_BOOKING_",
            "STORY_LINK_TELEGRAM_",
        ):
            monkeypatch.delenv(f"{prefix}{code}", raising=False)
    # config читает значение при импорте; сбрасываем на значение по умолчанию.
    monkeypatch.setattr(config, "STORY_PHONE_LINK_MODE", "tel")


def _profile(**overrides):
    values = dict(PROFILE)
    values.update(overrides)
    return values


def _contact_lines(profile=None) -> tuple[str, ...]:
    values = profile if profile is not None else _profile()
    contacts = contacts_from_profile(LOCATION, values)
    return slots_card.card_contact_lines(
        contacts, hours=str(values.get("hours", "") or "")
    )


def _slots():
    return slots_post.ScheduleSlots(
        day=TODAY,
        masters=(
            schedule_module.MasterWindows(
                master="Мастер Один",
                windows=(schedule_module.FreeWindow(600, 900),),
                position="Мастер маникюра",
            ),
        ),
        fetched_at=NOW,
    )


def _sections():
    return slots_post.slots_sections(_slots(), today=TODAY)


def _draft(location_id: str = LOCATION):
    return SimpleNamespace(
        location_id=location_id,
        publication_id=f"pub-test-{location_id.lower()}",
        format=FREE_SLOTS_FORMAT,
        text="Свободные окошки",
        title="Свободные окошки",
        topic="Свободные окошки",
        visual_wish="",
    )


def _generator(tmp_path: Path, size=(1024, 1536)):
    """Фейковая генерация картинки: считает промпты, файлов в сети не делает."""
    calls: list = []

    def generate(prompt=None):
        calls.append(prompt)
        path = tmp_path / f"bg-{len(calls)}.png"
        Image.new("RGB", size, BASE_COLOUR).save(path)
        return path

    generate.calls = calls
    return generate


def _build(
    mode: str,
    *,
    location_id: str = LOCATION,
    tmp_path: Path,
    contacts_lines=None,
    prepared_at=NOW,
    story_sections=None,
):
    return slots_visual.build_slots_card(
        _draft(location_id),
        story_sections or _sections(),
        mode=mode,
        generator=_generator(tmp_path),
        verifier=lambda path, expected: True,
        location_id=location_id,
        output_dir=tmp_path,
        contacts_lines=_contact_lines() if contacts_lines is None else contacts_lines,
        prepared_at=prepared_at,
    )



def _overlap(first: dict, second: dict) -> bool:
    return not (
        first["x"] + first["width"] <= second["x"]
        or second["x"] + second["width"] <= first["x"]
        or first["y"] + first["height"] <= second["y"]
        or second["y"] + second["height"] <= first["y"]
    )


# --- какие локации получают области -----------------------------------------


def test_areas_only_for_locations_from_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    monkeypatch.setenv(f"STORY_ACCOUNT_{LOCATION}", "@test_salon_stories")

    plain = _build("plain", tmp_path=tmp_path)
    assert [area["kind"] for area in plain.story_link_areas] == [
        "phone",
        "telegram",
        "booking",
    ]
    assert plain.story_link_areas[0]["url"] == PHONE_TEL
    assert plain.story_link_areas[1]["url"] == TELEGRAM_URL
    assert plain.story_link_areas[2]["url"] == PROFILE["booking_url"]
    assert plain.story_account == "@test_salon_stories"

    other = _build("plain", location_id=OTHER_LOCATION, tmp_path=tmp_path)
    assert other.story_link_areas == ()
    assert other.story_account == ""
    # Строки актуальности рисуются на карточке окошек и без активных областей.
    assert other.note_lines[0] == f"Свободные окна сформированы на {CLOCK} МСК"


def test_empty_locations_list_keeps_text_lines_without_areas(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", "")

    build = _build("plain", tmp_path=tmp_path)

    assert build.story_link_areas == ()
    assert build.note_lines == (
        f"Свободные окна сформированы на {CLOCK} МСК",
        SAFE_NOTE,
    )
    with Image.open(build.path) as card:
        assert card.size == (1024, 1536)
    assert build.path.is_file()


def test_areas_inside_unit_square_and_story_safe_zone(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    build = _build("plain", tmp_path=tmp_path)

    areas = build.story_link_areas
    assert len(areas) == 3
    left, top, right, bottom = slots_card.card_story_safe_zone_ratios(1024, 1536)
    for area in areas:
        assert 0.0 <= area["x"] <= 1.0
        assert 0.0 <= area["y"] <= 1.0
        assert 0.0 < area["width"] <= 1.0
        assert 0.0 < area["height"] <= 1.0
        assert area["x"] + area["width"] <= 1.0
        assert area["y"] + area["height"] <= 1.0
        # Область внутри безопасной зоны сторис (поля 9:16 без обрезки).
        assert area["x"] >= left
        assert area["x"] + area["width"] <= right
        assert area["y"] >= top
        assert area["y"] + area["height"] <= bottom
    for index, first in enumerate(areas):
        for second in areas[index + 1 :]:
            assert not _overlap(first, second), (first["kind"], second["kind"])


def test_areas_cover_visible_rows_with_story_labels(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    build = _build("plain", tmp_path=tmp_path)

    labels = {area["kind"]: area["label"] for area in build.story_link_areas}
    assert labels == {
        "phone": "Телефон",
        "telegram": "Telegram",
        "booking": "Онлайн-запись",
    }
    # Адрес и часы работы остаются обычным текстом — областей для них нет.
    assert all(area["kind"] in story_links.KINDS for area in build.story_link_areas)



# --- источник ссылок ---------------------------------------------------------


def test_links_come_from_profile(monkeypatch):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)

    urls = story_links.story_link_urls(_contact_lines(), location_id=LOCATION)

    assert urls == {
        "phone": PHONE_TEL,
        "telegram": TELEGRAM_URL,
        "booking": PROFILE["booking_url"],
    }


def test_link_overrides_replace_profile_values(monkeypatch):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    monkeypatch.setenv(
        f"STORY_LINK_BOOKING_{LOCATION}", "https://override-test.example/booking"
    )
    monkeypatch.setenv(f"STORY_LINK_TELEGRAM_{LOCATION}", "@override_salon")

    urls = story_links.story_link_urls(_contact_lines(), location_id=LOCATION)

    assert urls["booking"] == "https://override-test.example/booking"
    assert urls["telegram"] == "https://t.me/override_salon"
    # Телефон переопределять нечем: он берётся только из профиля.
    assert urls["phone"] == PHONE_TEL


def test_missing_booking_makes_no_area_and_warns(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    lines = _contact_lines(_profile(booking_url=""))

    urls = story_links.story_link_urls(lines, location_id=LOCATION)
    assert "booking" not in urls

    build = _build("plain", tmp_path=tmp_path, contacts_lines=lines)
    assert [area["kind"] for area in build.story_link_areas] == ["phone", "telegram"]
    # Строка «Онлайн-запись» не создана, администратор получает предупреждение.
    assert any("Онлайн-запись" in warning for warning in build.admin_warnings)


def test_missing_telegram_row_warns_but_keeps_other_areas(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    lines = _contact_lines(_profile(telegram=""))

    build = _build("plain", tmp_path=tmp_path, contacts_lines=lines)

    assert [area["kind"] for area in build.story_link_areas] == ["phone", "booking"]
    assert any("Telegram" in warning for warning in build.admin_warnings)


def test_several_phones_make_one_area_for_the_first(monkeypatch):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    lines = _contact_lines(_profile(phone="9000000000.0, 9000000001"))

    urls = story_links.story_link_urls(lines, location_id=LOCATION)

    assert urls["phone"] == PHONE_TEL
    assert "+79000000001" not in urls["phone"]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("tel", PHONE_TEL), ("tme", PHONE_TME), ("none", "")],
)
def test_phone_link_modes(monkeypatch, mode, expected):
    monkeypatch.setenv("STORY_PHONE_LINK_MODE", mode)

    assert story_links.phone_url(f"Телефон: {PHONE_DISPLAY}", mode) == expected


def test_phone_mode_none_skips_area_but_keeps_line(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    monkeypatch.setenv("STORY_PHONE_LINK_MODE", "none")

    build = _build("plain", tmp_path=tmp_path)

    assert [area["kind"] for area in build.story_link_areas] == [
        "telegram",
        "booking",
    ]
    assert "Телефон: " in "\n".join(build.contacts)
    # Телефон остался текстом: это настройка, а не отсутствие данных.
    assert not any("Телефон" in warning for warning in build.admin_warnings)


def test_ai_prompt_has_no_contacts_or_links(monkeypatch):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    prompt = build_slots_card_prompt(_draft(), slots_card.card_lines(_sections()))
    profile = _profile()

    for value in (
        PHONE_DISPLAY,
        profile["phone"],
        profile["address"],
        profile["booking_url"],
        profile["telegram"],
        TELEGRAM_URL,
    ):
        assert value not in prompt, value
    # Нижняя зона под контакты зарезервирована пустой и запрещена к заполнению.
    assert "Нижние" in prompt
    assert "оставь пустыми" in prompt
    assert "Не рисуй в этой зоне ничего" in prompt



# --- строки времени и актуальности ------------------------------------------


def test_freshness_line_uses_single_project_time(monkeypatch):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", "")

    notes = slots_card.freshness_note_lines(NOW)
    data_note = slots_post._data_note(_slots())

    assert notes[0] == f"Свободные окна сформированы на {CLOCK} МСК"
    assert notes[1] == SAFE_NOTE
    # То же время, что в «По данным на ЧЧ:ММ» текста поста.
    assert CLOCK in data_note


def test_card_without_time_keeps_only_relevance_and_warns(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)

    build = _build("plain", tmp_path=tmp_path, prepared_at=None)

    assert build.note_lines == (SAFE_NOTE,)
    assert slots_visual.MISSING_TIME_WARNING in build.admin_warnings


def test_no_contacts_means_no_note_lines(tmp_path):
    """Без блока контактов строки актуальности не рисуются: нечего подписывать."""
    card = slots_card.render_plain_slots_card(
        _sections(), location_id=LOCATION, name="no-contacts", output_dir=tmp_path
    )

    assert card.contacts_box is None
    assert card.note_lines == ()
    assert slots_card.contacts_zone((1024, 1536), ()) is None


# --- три режима карточки ----------------------------------------------------


@pytest.mark.parametrize("mode", ["ai", "plain", "photo"])
def test_all_three_modes_draw_contacts_and_notes(monkeypatch, tmp_path, mode):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)

    build = _build(mode, tmp_path=tmp_path)

    assert build.path.is_file()
    assert build.mode == mode
    assert [area["kind"] for area in build.story_link_areas] == [
        "phone",
        "telegram",
        "booking",
    ]
    assert build.note_lines == (
        f"Свободные окна сформированы на {CLOCK} МСК",
        SAFE_NOTE,
    )
    with Image.open(build.path) as opened:
        card = opened.convert("RGB")
        band = card.crop((0, int(card.height * 0.75), card.width, card.height))
        colours = {pixel for _count, pixel in band.getcolors(maxcolors=8192)}
    # В нижней полосе нарисованы контакты и строки, а не чистый фон.
    assert len(colours) > 1


def test_ai_mode_keeps_bot_contacts_instead_of_model_text(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    generator = _generator(tmp_path)

    build = slots_visual.build_slots_card(
        _draft(),
        _sections(),
        mode="ai",
        generator=generator,
        verifier=lambda path, expected: True,
        location_id=LOCATION,
        output_dir=tmp_path,
        contacts_lines=_contact_lines(),
        prepared_at=NOW,
    )

    assert len(generator.calls) == 1
    prompt = generator.calls[0] or ""
    assert PROFILE["address"] not in prompt
    assert PHONE_DISPLAY not in prompt
    assert [area["kind"] for area in build.story_link_areas] == [
        "phone",
        "telegram",
        "booking",
    ]



# --- черновик и сообщение бота ----------------------------------------------


def test_story_link_areas_and_account_saved_in_draft_json(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    monkeypatch.setenv(f"STORY_ACCOUNT_{LOCATION}", "@test_salon_stories")

    build = _build("plain", tmp_path=tmp_path)
    base = PostDraft(
        plan_id="plan-test",
        date=TODAY.isoformat(),
        location_id=LOCATION,
        platform="Telegram",
        format=FREE_SLOTS_FORMAT,
        topic="Свободные окошки",
        title="Свободные окошки",
        text="Свободные окошки на сегодня.",
    )
    draft = slots_visual.with_story_links(base, build)
    path = save_post_draft(draft, directory=tmp_path / "drafts")
    loaded = load_post_draft(path)

    assert loaded.story_link_areas == build.story_link_areas
    assert loaded.story_account == "@test_salon_stories"
    kinds = [area["kind"] for area in loaded.story_link_areas]
    assert kinds == ["phone", "telegram", "booking"]
    assert loaded.story_link_areas[0]["url"] == PHONE_TEL


def test_draft_without_slots_keeps_empty_story_fields(tmp_path):
    draft = PostDraft(
        plan_id="plan-test",
        date=TODAY.isoformat(),
        location_id="ZH_L",
        platform="Telegram",
        format="Пост",
        topic="IPA к выходным",
        title="IPA к выходным",
        text="Ассортимент обновлён.",
    )
    path = save_post_draft(draft, directory=tmp_path / "drafts")
    loaded = load_post_draft(path)

    assert loaded.story_link_areas == ()
    assert loaded.story_account == ""


def test_story_instruction_lists_links_and_account(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    monkeypatch.setenv(f"STORY_ACCOUNT_{LOCATION}", "@test_salon_stories")

    build = _build("plain", tmp_path=tmp_path)
    text = story_links.links_instruction(build.story_link_areas, build.story_account)

    assert "стикеры «Ссылка»" in text
    assert "Premium" in text
    assert "телефон, Telegram, онлайн-запись" in text
    assert PHONE_TEL in text and TELEGRAM_URL in text
    assert PROFILE["booking_url"] in text
    assert "@test_salon_stories" in text
    # Никаких обещаний, что строки на картинке кликаются сами.
    assert "кликабельны" not in text


def test_story_instruction_is_empty_without_areas(monkeypatch):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", "")

    assert story_links.links_instruction((), "@test_salon_stories") == ""


# --- другие форматы и «Жидкий хлеб» -----------------------------------------


def test_other_formats_are_not_affected(monkeypatch):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    draft = PostDraft(
        plan_id="plan-zh",
        date=TODAY.isoformat(),
        location_id="ZH_L",
        platform="Telegram",
        format="Пост",
        topic="IPA к выходным",
        title="IPA к выходным",
        text="Разливное пиво и закуски.",
    )

    prompt = build_image_prompt(draft)

    assert "Свободные окна сформированы" not in prompt
    assert SAFE_NOTE not in prompt
    assert "стикеры «Ссылка»" not in prompt


def test_drinks_location_has_no_story_areas(monkeypatch, tmp_path):
    """Области сторис — только у салонов из STORY_LINK_LOCATIONS."""
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    lines = (
        "Адрес: рядом с городом",
        "Телефон: +7 (900) 000-00-02",
        "Telegram: @test_drinks",
    )

    build = _build(
        "plain",
        location_id="ZH_L",
        tmp_path=tmp_path,
        contacts_lines=lines,
    )

    assert build.story_link_areas == ()
    assert story_links.links_instruction(build.story_link_areas, "") == ""


# --- бот: сообщение под картинкой сторис ------------------------------------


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
        from rag_assistant.content.media_bank import MediaResolution

        return MediaResolution()


class _BotGenerator:
    """Фейковая генерация картинки: настоящие PNG в tmp, без сети."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.prompts: list[str | None] = []

    def __call__(self, draft, crop_story=False, prompt=None):
        self.prompts.append(prompt)
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"bg-{len(self.prompts)}.png"
        Image.new("RGB", (1024, 1536), BASE_COLOUR).save(path)
        return SimpleNamespace(
            path=path, model="gpt-image-2", size="1024x1536", variant=1
        )


def _facts():
    from rag_assistant.content.facts import Facts

    return Facts(location_id=LOCATION, profile=dict(PROFILE))


def _bot(monkeypatch, tmp_path):
    from rag_assistant.bot import handlers as handlers_module
    from rag_assistant.bot.handlers import TelegramBot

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
        facts_factory=lambda location_id, platform="Telegram": _facts(),
        media_resolver_factory=lambda: _Resolver(),
        image_generator_factory=_BotGenerator(tmp_path / "images"),
        slots_card_verifier=lambda path, expected: True,
        visual_gate=True,
        story_images_dir=tmp_path / "story",
        allowed_user_ids=(CHAT_ID,),
    )


def _msg(text: str) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": CHAT_ID},
            "text": text,
        }
    }


def _cb(data: str) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": CHAT_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _texts(messages) -> str:
    return "\n".join(str(getattr(item, "text", "") or "") for item in messages)


def _slots_story_messages(monkeypatch, tmp_path):
    bot = _bot(monkeypatch, tmp_path)
    bot.handle(_cb("mode:post"))
    bot.handle(_cb(f"loc:{LOCATION}"))
    bot.handle(_msg("Сделай свободные окошки на сегодня"))
    bot.handle(_cb("visual:generate"))
    return bot, bot.handle(_msg("Сделай сторис"))


def test_bot_story_message_lists_sticker_links(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", LOCATION)
    monkeypatch.setenv(f"STORY_ACCOUNT_{LOCATION}", "@test_salon_stories")

    bot, messages = _slots_story_messages(monkeypatch, tmp_path)
    texts = _texts(messages)

    assert "стикеры «Ссылка»" in texts
    assert PHONE_TEL in texts and TELEGRAM_URL in texts
    assert "@test_salon_stories" in texts
    # Области и аккаунт сохранены в черновике (JSON пишется этим же кодом).
    draft = bot._sessions.get(CHAT_ID).pending_post
    assert [area["kind"] for area in draft.story_link_areas] == [
        "phone",
        "telegram",
        "booking",
    ]
    assert draft.story_account == "@test_salon_stories"


def test_bot_story_message_absent_for_other_locations(monkeypatch, tmp_path):
    monkeypatch.setenv("STORY_LINK_LOCATIONS", "")

    _bot_instance, messages = _slots_story_messages(monkeypatch, tmp_path)

    assert "стикеры «Ссылка»" not in _texts(messages)

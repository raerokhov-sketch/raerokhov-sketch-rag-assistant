"""Тесты запуска 10д: исправления по живому тесту бота (сценарии 1–7).

Проверяются: «свободные окошечки» всегда создают черновик (голос, текст, без
даты, с уточнениями), разбор даты, переключение локации, сторис после окошек,
фон сторис без бренда поста, дедупликация названия и адреса, подпись сторис по
целым предложениям, плавные края скрима и отсутствие markdown-ссылок.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from PIL import Image, ImageChops
from quality_fixtures import facts_tk

from rag_assistant import schedule as schedule_module
from rag_assistant.bot import handlers as handlers_module
from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content.contacts import (
    contact_block,
    contacts_from_profile,
    prepare_for_send,
)
from rag_assistant.content.facts import Facts
from rag_assistant.content.place_names import canonicalize_place_names
from rag_assistant.content.story import (
    StoryText,
    _build_caption,
    render_story_image,
)
from rag_assistant.knowledge.locations import (
    LOCATION_TK_BB,
    LOCATION_TK_BL,
)

UTC = timezone.utc
TODAY = date(2026, 12, 24)
TOMORROW = date(2026, 12, 25)
# 22:40 МСК 24.12.2026 — вечер, сегодняшних окон уже нет.
EVENING_MSK = datetime(2026, 12, 24, 19, 40, tzinfo=UTC)
NOW = EVENING_MSK
CHAT_ID = 901
USER_ID = 902

BB_PROFILE = {
    "location_id": "TK_BB",
    "entity_name": "Точка Красоты Бабушкинская",
    "address": "Москва, ул. Менжинского, д.27",
    "hours": "10:00–22:00",
    "phone": 9853330869.0,
    "telegram": "@Tochka_babushkinskaya",
    "booking_url": "https://n111111.yclients.ru",
}
BL_PROFILE = {
    "location_id": "TK_BL",
    "entity_name": "Точка Красоты Беляево",
    "address": "Москва, ул. Миклухо-Маклая, д.18 к.3",
    "hours": "10:00–22:00",
    "phone": 9167912509.0,
    "telegram": "@Tochka_belyevo",
    "booking_url": "https://n121174.yclients.ru",
}


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Изоляция от .env: настройки задаются только через monkeypatch."""
    monkeypatch.setenv("ALCOHOL_POLICY", "")
    monkeypatch.delenv("VALIDATION_REPORTS_DIR", raising=False)
    monkeypatch.delenv("JUDGE_MODEL", raising=False)


def facts_for(location_id: str) -> Facts:
    if location_id == LOCATION_TK_BL:
        profile = dict(BL_PROFILE)
        hashtags = (("#БьютиБеляево", LOCATION_TK_BL), ("#Москва", "TK_SHARED"))
    else:
        profile = dict(BB_PROFILE)
        hashtags = (
            ("#БьютиМенжинского", LOCATION_TK_BB),
            ("#Москва", "TK_SHARED"),
        )
    return Facts(
        location_id=location_id,
        profile=profile,
        cta=("Запишитесь в Telegram",),
        hashtags=hashtags,
        season_note="Дата: 24.12.2026, сезон: зима.",
    )


def _windows(*pairs):
    return tuple(schedule_module.FreeWindow(start, end) for start, end in pairs)


def _slots(day: date, masters=()):
    return slots_post.ScheduleSlots(
        day=day,
        masters=tuple(
            schedule_module.MasterWindows(
                master=master,
                windows=_windows(*windows),
                position=position,
            )
            for master, position, windows in masters
        ),
        fetched_at=NOW,
    )


def _tomorrow_slots():
    return _slots(
        TOMORROW,
        [
            ("Карина", "Мастер маникюра и педикюра", [(600, 720)]),
            ("Ляля Ахметханова", "Мастер педикюра", [(660, 780)]),
        ],
    )


def _schedule(monkeypatch, slots_by_day):
    """Подменяет сбор окон расписания и «сегодня» бота."""
    monkeypatch.setattr(handlers_module, "project_today", lambda now=None: TODAY)
    monkeypatch.setattr(
        handlers_module,
        "collect_schedule_slots",
        lambda location_id, day: slots_by_day.get(day),
    )


def _bot(monkeypatch, slots_by_day, *, transcriber=None):
    _schedule(monkeypatch, slots_by_day)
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
        facts_factory=lambda location_id, platform="Telegram": facts_for(location_id),
        voice_fetcher_factory=lambda: _Fetcher() if transcriber else None,
        voice_transcriber_factory=(lambda: transcriber) if transcriber else None,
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


def _voice_update(duration: int = 4) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "voice": {"file_id": "voice-1", "duration": duration},
        }
    }


class _Fetcher:
    def fetch_voice(self, file_id: str):
        return "voice.ogg", b"OggS"


class _Writer:
    client = None

    def read_plans(self):
        return []

    def read_publications(self):
        return []

    def find_plan_row(self, *args, **kwargs):
        return None


def _enter(bot: TelegramBot, location_id: str = LOCATION_TK_BB) -> None:
    bot.handle(_cb("mode:post"))
    bot.handle(_cb(f"loc:{location_id}"))


def _session(bot: TelegramBot):
    return bot._sessions.get(CHAT_ID)


def _all_texts(messages) -> str:
    return "\n".join(getattr(message, "text", "") or "" for message in messages)


def test_voice_free_slots_creates_draft(monkeypatch):
    """Сценарий 1: «Сделай свободное окошечко на завтра» — создаётся черновик."""
    bot = _bot(
        monkeypatch,
        {TODAY: None, TOMORROW: _tomorrow_slots()},
        transcriber=lambda audio, filename="voice.ogg": (
            "Сделай свободное окошечко на завтра"
        ),
    )
    _enter(bot)

    messages = bot.handle(_voice_update())
    texts = _all_texts(messages)

    assert "Черновик поста" in texts
    # Текстового отчёта расписания по мастерам больше нет.
    assert "Свободные окна на 25.12" not in texts
    assert "10:00–12:00" not in texts
    session = _session(bot)
    assert session.pending_post is not None
    assert session.pending_post.format == "Свободные окошки"
    assert session.pending_post.date == TOMORROW.isoformat()
    assert "Мастер маникюра и педикюра\nКарина: 10:00" in session.pending_post.text


def test_post_request_with_qualifiers_uses_tomorrow(monkeypatch):
    """Сценарий 2: «по мастерам» не скрывает «на завтра» — дата найдена."""
    bot = _bot(monkeypatch, {TODAY: None, TOMORROW: _tomorrow_slots()})
    _enter(bot)

    messages = bot.handle(
        _msg("Сделай пост на завтра по свободным окошкам по мастерам")
    )
    texts = _all_texts(messages)

    assert "На эту дату в расписании нет данных" not in texts
    session = _session(bot)
    assert session.pending_post is not None
    assert session.pending_post.date == TOMORROW.isoformat()


def test_free_slots_without_date_uses_tomorrow_morning(monkeypatch):
    """Сценарий 2б: 22:40, сегодня пусто — берётся завтрашнее утро."""
    bot = _bot(monkeypatch, {TODAY: _slots(TODAY, []), TOMORROW: _tomorrow_slots()})
    _enter(bot)

    messages = bot.handle(
        _msg("Сделай пост по свободным окошкам, по Беляево")
    )
    texts = _all_texts(messages)

    assert "На эту дату в расписании нет данных" not in texts
    session = _session(bot)
    assert session.pending_post is not None
    assert "Завтра утром, 25 декабря:" in session.pending_post.text
    assert session.location_id == LOCATION_TK_BL
    assert session.pending_post.location_id == LOCATION_TK_BL



def test_voice_named_location_switches_session(monkeypatch):
    """Сценарий 3: «на Беляево» в голосе — вся публикация из Беляево."""
    bot = _bot(
        monkeypatch,
        {TODAY: None, TOMORROW: _tomorrow_slots()},
        transcriber=lambda audio, filename="voice.ogg": (
            "Сделай свободные окошки на завтра по Беляево"
        ),
    )
    _enter(bot, LOCATION_TK_BB)

    messages = bot.handle(_voice_update())

    session = _session(bot)
    assert session.location_id == LOCATION_TK_BL
    assert session.pending_post is not None
    assert session.pending_post.location_id == LOCATION_TK_BL
    assert "Миклухо" in session.pending_post.text
    assert "791-25-09" in session.pending_post.text
    assert "Менжинского" not in session.pending_post.text
    assert "985" not in session.pending_post.text
    assert "Черновик поста" in _all_texts(messages)


def test_story_text_after_free_slots_draft(monkeypatch):
    """Сценарий 4: «Сторис» после окошек — формат того же черновика."""
    bot = _bot(monkeypatch, {TODAY: None, TOMORROW: _tomorrow_slots()})
    _enter(bot)
    bot.handle(_msg("Сделай свободные окошки на завтра"))

    messages = bot.handle(_msg("Сделай сторис"))

    texts = _all_texts(messages)
    session = _session(bot)
    assert "Нет черновика" not in texts
    assert session.pending_post is not None
    assert session.post_format == "story"

    # Кнопка «Сторис» на карточке черновика ведёт себя так же.
    messages = bot.handle(_cb("fmt:story"))
    assert "Нет черновика" not in _all_texts(messages)
    assert _session(bot).post_format == "story"


def test_story_background_uses_original_without_post_brand(tmp_path, monkeypatch):
    """Сценарий 5: фон сторис — исходник без бренда поста, логотип один."""
    original = tmp_path / "pub-v1.png"
    branded = tmp_path / "pub-v1-brand-v1.png"
    Image.new("RGB", (1024, 1536), (90, 100, 110)).save(original)
    Image.new("RGB", (1024, 1536), (200, 100, 110)).save(branded)

    bot = TelegramBot()
    draft = SimpleNamespace(visual_paths=(str(branded),), location_id="TK")
    session = SimpleNamespace(
        visual_original_paths=[str(original)], visual_template_branded=False
    )

    background = bot._story_background(draft, session)

    assert background == original
    assert bot._story_brand_enabled(session, background) is True

    # Оригинала нет, а фон — уже брендированная копия: второй логотип не кладём.
    no_original = SimpleNamespace(
        visual_original_paths=[], visual_template_branded=False
    )
    fallback = bot._story_background(draft, no_original)
    assert fallback == branded
    assert bot._story_brand_enabled(no_original, fallback) is False


def test_story_brand_is_painted_once_in_top_zone(tmp_path, monkeypatch):
    """Бренд сторис накладывается один раз и в верхней зоне 250–400 по центру."""
    import rag_assistant.content.branding as branding

    calls: list[str] = []
    real_paste = branding.paste_brand

    def counting_paste(image, location_id, *, kind="post"):
        calls.append(kind)
        return real_paste(image, location_id, kind=kind)

    monkeypatch.setattr(branding, "paste_brand", counting_paste)
    background = tmp_path / "bg.png"
    Image.new("RGB", (1080, 1920), (80, 90, 100)).save(background)
    story = StoryText(
        title="Свободные окошки",
        offer="Мастер маникюра и педикюра: 10:00, 11:30",
        cta="Запись у администратора",
    )

    branded_image = render_story_image(
        background,
        story,
        output_dir=tmp_path,
        publication_id="once",
        location_id="TK",
    )
    plain_image = render_story_image(
        background,
        story,
        output_dir=tmp_path,
        publication_id="plain",
        location_id="TK",
        brand=False,
    )

    assert calls == ["story"]
    assert branded_image.brand_applied == "logo"
    with Image.open(branded_image.path) as first, Image.open(plain_image.path) as second:
        diff = ImageChops.difference(first.convert("RGB"), second.convert("RGB"))
        box = diff.getbbox()
    assert box is not None
    assert box[1] >= 250 and box[3] <= 400
    assert box[2] - box[0] <= int(1080 * 0.40) + 2
    assert abs((box[0] + box[2]) // 2 - 540) <= 2



def test_place_names_absorb_own_address():
    """Название и адрес своей точки не дублируются."""
    cases = [
        (
            "В Точке Красоты на Миклухо-Маклая 18к3 мы предлагаем стрижки.",
            "В Точка Красоты, Миклухо-Маклая 18к3 мы предлагаем стрижки.",
        ),
        (
            "Точка Красоты по адресу Миклухо-Маклая 18к3, ждём вас.",
            "Точка Красоты, Миклухо-Маклая 18к3, ждём вас.",
        ),
        (
            "На Миклухо-Маклая 18к3 в Точке Красоты уютно.",
            "На Миклухо-Маклая 18к3 в Точка Красоты уютно.",
        ),
    ]
    for source, expected in cases:
        updated, _fixes = canonicalize_place_names(source, LOCATION_TK_BL)
        assert updated == expected
        assert updated.count("Миклухо-Маклая 18к3") == 1


def test_place_names_idempotent_and_other_location():
    canonical = "Точка Красоты, Миклухо-Маклая 18к3"
    updated, fixes = canonicalize_place_names(canonical, LOCATION_TK_BL)
    assert (updated, fixes) == (canonical, ())

    # Другой салон: адрес чужой точки не поглощается — его ловит CQG.
    other, _fixes = canonicalize_place_names(
        "В Точке Красоты на Миклухо-Маклая 18к3 стрижки.", LOCATION_TK_BB
    )
    assert "Менжинского 27" in other
    assert "Миклухо-Маклая 18к3" in other


def test_story_caption_keeps_sentences_and_no_address_duplicate():
    """Сценарий 6: подпись без дубля адреса и без обрыва на полуфразе."""
    raw = (
        "В Точке Красоты на Миклухо-Маклая 18к3 мы предлагаем стрижки и уход. "
        "Каждый мастер подберёт уход под ваш тип волос. "
        "Мы находимся на Миклухо-Маклая 18к3 — у нас спокойная атмосфера."
    )
    caption, _fixes = canonicalize_place_names(raw, LOCATION_TK_BL)
    first_sentence = caption.split(". ")[0]
    assert first_sentence.strip() == (
        "В Точка Красоты, Миклухо-Маклая 18к3 мы предлагаем стрижки и уход"
    )
    assert first_sentence.count("Миклухо-Маклая 18к3") == 1
    assert "18к3 на Миклухо" not in caption

    contacts = contacts_from_profile(LOCATION_TK_BL, dict(BL_PROFILE))
    block = contact_block(contacts)
    pieces = tuple(block.splitlines())
    text, _added = _build_caption(
        caption,
        draft=None,
        values={"title": "Стрижки в Беляево", "offer": "Уход и стрижки"},
        pieces=pieces,
    )
    body = text.split("\n📍")[0]
    # Основной текст — целое предложение, без обрыва на полуфразе.
    assert body.endswith("стрижки и уход.")
    assert "— у нас" not in body
    assert len(text) <= 200
    assert "📞 +7 (916) 791-25-09" in text
    assert "Запишись: https://n121174.yclients.ru" in text


def test_scrim_has_soft_edges(tmp_path):
    """Сценарий 7: у тёмных полос плавные края сверху и снизу."""
    background = tmp_path / "bg.png"
    Image.new("RGB", (1080, 1920), (100, 120, 140)).save(background)
    story = StoryText(
        title="Окрашивание волос в Точке Красоты",
        offer="Уход и стойкий цвет",
        cta="Записаться сегодня",
    )
    image = render_story_image(
        background, story, output_dir=tmp_path, publication_id="scrim"
    )
    with Image.open(image.path) as rendered:
        # Верх: у полосы нет резкой кромки на y=250 — яркость меняется плавно
        # (шаг между точками с интервалом 10 px — доли градиента, не скачок).
        top = [rendered.getpixel((20, y))[0] for y in range(180, 330, 10)]
        steps = [abs(first - second) for first, second in zip(top, top[1:])]
        assert max(steps) <= 10
        assert rendered.getpixel((20, 260))[0] < rendered.getpixel((20, 180))[0]
        # Низ: плавный выход около y=1670 (фон возвращается к исходному).
        bottom = [rendered.getpixel((20, y))[0] for y in range(1600, 1780, 10)]
        bottom_steps = [
            abs(first - second) for first, second in zip(bottom, bottom[1:])
        ]
        assert max(bottom_steps) <= 14
        assert rendered.getpixel((20, 1760)) == (100, 120, 140)
        # Центр 700–1230 не тронут.
        for y in (760, 960, 1180):
            assert rendered.getpixel((540, y)) == (100, 120, 140)


def test_draft_and_caption_have_no_markdown_links(monkeypatch):
    """Пункт 10: «Запишись» — текст + entity, без markdown-ссылок."""
    from rag_assistant.content.contacts import prepare_for_send

    bot = _bot(monkeypatch, {TODAY: None, TOMORROW: _tomorrow_slots()})
    _enter(bot)
    bot.handle(_msg("Сделай свободные окошки на завтра"))

    draft = _session(bot).pending_post
    assert draft is not None
    assert "](" not in draft.text
    assert "https://n111111.yclients.ru" in draft.text

    contacts = contacts_from_profile(LOCATION_TK_BB, dict(BB_PROFILE))
    block = contact_block(contacts)
    assert "](" not in block
    sent, entities = prepare_for_send(block)
    assert "https://n111111.yclients.ru" not in sent
    assert entities and entities[0]["type"] == "text_link"


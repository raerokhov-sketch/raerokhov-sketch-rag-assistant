"""Тесты запуска 10е: правки по живому прогону бота 25.12.

Проверяются: имена мастеров под должностями в посте и карточке, лимиты
``MAX_WINDOWS``/``MAX_WINDOWS_TOTAL``, строка «Часы работы» из профиля своей
локации, черновик окошек по фразе вне режима, распознавание названий точек в
падежах, уточнение бренда без филиала, понятное сообщение при недоступной
генерации картинки («Карточка без фото», «Из медиабанка», «Без картинки») и
сквозной сценарий «Готовый пост» → окошки → карточка → сторис для Бабушкинской
и Беляево.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from rag_assistant import schedule as schedule_module
from rag_assistant.bot import handlers as handlers_module
from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.bot.intents import detect_location
from rag_assistant.content import free_slots_display as display
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content.facts import Facts
from rag_assistant.content.quality_gate import validate_post_draft
from rag_assistant.knowledge.locations import (
    LOCATION_TK_BB,
    LOCATION_TK_BL,
    parse_locations,
    place_mentions,
)

UTC = timezone.utc
TODAY = date(2026, 12, 25)
TOMORROW = date(2026, 12, 26)
# 25.12.2026, 09:00 МСК: отступ SLOTS_LEAD_MINUTES=60 (запуск 12Б-6) даёт
# первое допустимое начало 10:00 — ровно времена начала из данных тестов.
NOW = datetime(2026, 12, 25, 6, 0, tzinfo=UTC)  # 09:00 МСК
CHAT_ID = 1201
USER_ID = 1202

BB_PROFILE = {
    "location_id": "TK_BB",
    "entity_name": "Точка Красоты Бабушкинская",
    "address": "Москва, ул. Менжинского, д.27",
    "hours": "10:00–22:00",
    "phone": 9853330869.0,
    "telegram": "@Tochka_babushkinskaya",
    "booking_url": "https://n111111.yclients.ru",
}
# У Беляево свои часы: строка «Часы работы» должна браться из своего профиля.
BL_PROFILE = {
    "location_id": "TK_BL",
    "entity_name": "Точка Красоты Беляево",
    "address": "Москва, ул. Миклухо-Маклая, д.18 к.3",
    "hours": "09:00–21:00",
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
        season_note="Дата: 25.12.2026, сезон: зима.",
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


def _two_groups_slots():
    """Бабушкинская: две должности и мастера в порядке таблицы."""
    return _slots(
        TODAY,
        [
            ("Карина", "Мастер маникюра и педикюра", [(600, 1020)]),
            ("Людмила", "Мастер маникюра и педикюра", [(600, 750)]),
            ("Ляля Ахметханова", "Мастер парикмахер", [(660, 780)]),
        ],
    )


def _belyaevo_slots():
    return _slots(
        TODAY,
        [
            ("Тина", "Мастер маникюра и педикюра", [(630, 810)]),
            ("Майя", "Мастер парикмахер", [(900, 1080)]),
        ],
    )


def _slot_map(monkeypatch, mapping):
    monkeypatch.setattr(handlers_module, "project_today", lambda now=None: TODAY)
    monkeypatch.setattr(
        handlers_module,
        "collect_schedule_slots",
        lambda location_id, day: mapping.get((location_id, day)),
    )


class _Writer:
    client = None

    def read_plans(self):
        return []

    def read_publications(self):
        return []

    def find_plan_row(self, *args, **kwargs):
        return None


class _Fetcher:
    def fetch_voice(self, file_id: str):
        return "voice.ogg", b"OggS"


def _bot(
    monkeypatch,
    *,
    transcriber=None,
    image_generator=None,
    visual_gate=False,
    story_images_dir=None,
):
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
        image_generator_factory=image_generator,
        visual_gate=visual_gate,
        story_images_dir=story_images_dir,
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


def _voice_update() -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "voice": {"file_id": "voice-1", "duration": 4},
        }
    }


def _session(bot: TelegramBot):
    return bot._sessions.get(CHAT_ID)




def test_post_shows_master_names_under_positions():
    """Пункт 1: должность заголовком группы, внутри — строки мастеров."""
    slots = _two_groups_slots()
    block = slots_post.windows_block(slots)

    assert block == "\n".join(
        [
            "Сегодня, 25 декабря:",
            "Мастер маникюра и педикюра",
            "Карина: 10:00, 13:00, 16:00",
            "Людмила: 10:00",
            "Мастер парикмахер",
            "Ляля: 11:00",
        ]
    )
    # Времена только начала: без интервалов, «до 22:00» и длительностей.
    for forbidden in ("–", "—", "до 22", "мин", "22:00"):
        assert forbidden not in block, forbidden

    draft = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BB, today=TODAY, slots=slots, facts=facts_for(LOCATION_TK_BB)
    )
    assert "Мастер маникюра и педикюра\nКарина: 10:00" in draft.text
    assert "Людмила: 10:00" in draft.text


def test_names_without_positions_keep_master_rows():
    """Без должностей — как раньше: строки по мастерам без заголовков."""
    slots = _slots(
        TODAY,
        [
            ("Карина", "", [(600, 660)]),
            ("Ляля Ахметханова", "", [(700, 760)]),
        ],
    )

    assert slots_post.windows_block(slots) == (
        "Сегодня, 25 декабря:\nКарина: 10:00\nЛяля: 11:40"
    )


def test_total_limit_reduces_slots_then_masters(monkeypatch):
    """Пункт 1: сначала сокращаются слоты (не ниже 2), затем число мастеров."""
    rows = []
    for position in ("Мастер маникюра", "Мастер педикюра"):
        for master in ("Карина", "Людмила"):
            rows.append((master, position, [(540, 20 * 60)]))
    slots = _slots(TODAY, rows)

    monkeypatch.setattr(display, "MAX_WINDOWS_TOTAL", 6)
    block = slots_post.windows_block(slots)
    section = slots_post.slots_sections(slots)[0]

    total = sum(len(master.starts) for group in section.groups for master in group.masters)
    assert total <= 6
    for group in section.groups:
        for master in group.masters:
            assert len(master.starts) >= display.MIN_MASTER_WINDOWS
    assert "и ещё" not in block and "и другие" not in block

    monkeypatch.setattr(display, "MAX_WINDOWS_TOTAL", 4)
    small = slots_post.slots_sections(slots)[0]
    small_total = sum(
        len(master.starts) for group in small.groups for master in group.masters
    )
    assert small_total <= 4
    # Мастеров стало меньше: часть строк убрана, «и ещё» не пишется.
    assert sum(len(group.masters) for group in small.groups) < 4


def test_voice_free_slots_request_outside_mode_creates_draft(monkeypatch):
    """Пункт 4: голос «Сделай свободные окошки для Беляева» вне режима."""
    _slot_map(monkeypatch, {(LOCATION_TK_BL, TODAY): _belyaevo_slots()})
    bot = _bot(
        monkeypatch,
        transcriber=lambda audio, filename="voice.ogg": (
            "Сделай свободные окошки для Беляева"
        ),
    )

    messages = bot.handle(_voice_update())

    texts = _all_texts(messages)
    assert "Выберите локацию" not in texts
    # Старого интервального ответа по мастерам больше нет.
    assert "Свободные окна на 25.12" not in texts
    assert "10:30–13:30" not in texts
    session = _session(bot)
    assert session.location_id == LOCATION_TK_BL
    assert session.pending_post is not None
    assert session.pending_post.location_id == LOCATION_TK_BL
    assert "Мастер маникюра и педикюра\nТина: 10:30" in session.pending_post.text
    assert "Миклухо" in session.pending_post.text


def test_text_free_slots_request_with_salon_genitive_switches_location(monkeypatch):
    """Пункт 5: «для салона Беляева» — это Беляево, а не общий код TK."""
    _slot_map(
        monkeypatch,
        {
            (LOCATION_TK_BB, TODAY): _two_groups_slots(),
            (LOCATION_TK_BL, TODAY): _belyaevo_slots(),
        },
    )
    bot = _bot(monkeypatch)
    _enter(bot, LOCATION_TK_BB)

    bot.handle(_msg("Сделай свободные окошки для салона Беляева"))

    session = _session(bot)
    assert session.location_id == LOCATION_TK_BL
    assert session.pending_post.location_id == LOCATION_TK_BL
    assert "Миклухо" in session.pending_post.text
    assert "Менжинского" not in session.pending_post.text


@pytest.mark.parametrize(
    "phrase",
    [
        "Пост для Беляево на завтра",
        "Пост для Беляева на завтра",
        "Пост в Беляеве на завтра",
        "Пост к Беляеву на завтра",
        "Пост о Беляевом на завтра",
        "Пост на Миклухо-Маклая",
        "Пост для салона Беляева",
    ],
)
def test_belyaevo_declensions(phrase):
    """Пункт 5: все падежи «Беляево» и адрес Миклухо-Маклая."""
    assert detect_location(phrase) == (LOCATION_TK_BL, False)


@pytest.mark.parametrize(
    "phrase",
    [
        "Черновик для Бабушкинской",
        "Черновик для Бабушкинская",
        "Черновик для Бабушкинскую",
        "Черновик к Бабушкинскому",
        "Черновик на Менжинского",
    ],
)
def test_babushkinskaya_declensions(phrase):
    """Пункт 5: все падежи «Бабушкинская» и адрес Менжинского."""
    assert detect_location(phrase) == (LOCATION_TK_BB, False)


def test_place_mentions_and_parse_locations_use_stems():
    """Основы названий работают и в разборе колонок базы знаний."""
    assert place_mentions("для салона Беляева")[0][1] == LOCATION_TK_BL
    assert parse_locations("Точка Красоты Беляева") == [LOCATION_TK_BL]
    assert parse_locations("Бабушкинской") == [LOCATION_TK_BB]


def test_brand_without_branch_asks_once_then_creates_draft(monkeypatch):
    """Пункт 5: бренд без филиала — один вопрос с кнопками, без кода TK."""
    _slot_map(
        monkeypatch,
        {
            (LOCATION_TK_BB, TODAY): _two_groups_slots(),
            (LOCATION_TK_BL, TODAY): _belyaevo_slots(),
        },
    )
    bot = _bot(monkeypatch)
    bot.handle(_cb("mode:post"))
    bot.handle(_cb("loc:ZH_L"))

    ask = bot.handle(_msg("Сделай свободные окошки для Точки Красоты"))

    assert "Уточните" in ask[-1].text
    markup = str(ask[-1].reply_markup)
    assert "loc:TK_BB" in markup and "loc:TK_BL" in markup
    assert "loc:ZH_L" not in markup
    session = _session(bot)
    assert session.location_id == "ZH_L"
    assert session.pending_post is None

    messages = bot.handle(_cb("loc:TK_BB"))

    session = _session(bot)
    assert session.pending_post is not None
    assert session.pending_post.location_id == LOCATION_TK_BB
    assert "Черновик поста" in _all_texts(messages)


def test_simple_question_answers_with_start_times(monkeypatch):
    """Пункт 4: простой вопрос с локацией — временами начала, не интервалами."""
    # «Сейчас» зафиксировано на 25.12.2026 09:40 МСК (до начала окон): иначе
    # после 13:30 МСК «на завтра» уходит на 27.12, а строк расписания там нет.
    monkeypatch.setattr(
        handlers_module, "project_today", lambda now=None: TODAY
    )
    fixed_now = datetime(
        2026, 12, 25, 9, 40, tzinfo=timezone(timedelta(hours=3))
    )
    monkeypatch.setattr(
        schedule_module, "_now_local", lambda now=None: fixed_now
    )
    data = schedule_module.ScheduleData(
        sheet_title="Лист1",
        rows=(
            schedule_module.MasterDay(
                branch="99817",
                date=TOMORROW,
                master="Тина",
                free_windows=(schedule_module.FreeWindow(630, 810),),
                position="Мастер маникюра и педикюра",
            ),
            schedule_module.MasterDay(
                branch="99817",
                date=TOMORROW,
                master="Майя",
                free_windows=(schedule_module.FreeWindow(900, 1080),),
                position="Мастер парикмахер",
            ),
        ),
        fetched_at=NOW,
    )
    monkeypatch.setattr(schedule_module, "is_configured", lambda: True)
    monkeypatch.setattr(schedule_module, "load_schedule", lambda **kwargs: data)
    monkeypatch.setattr(
        schedule_module,
        "branch_for_location",
        lambda location_id, path=None: {"TK_BL": "99817"}.get(str(location_id or "")),
    )
    bot = _bot(monkeypatch)
    bot.handle(_cb("mode:quick"))
    bot.handle(_cb("loc:ZH_L"))

    messages = bot.handle(_msg("Есть свободные окна на завтра по Беляево?"))

    texts = _all_texts(messages)
    assert "Тина: 10:30" in texts
    assert "Майя: 15:00" in texts
    assert "10:30–13:30" not in texts
    session = _session(bot)
    assert session.location_id == "ZH_L"
    assert session.pending_post is None


def _image(tmp_path, name="bg.png", colour=(60, 90, 120), size=(1024, 1536)):
    from PIL import Image

    path = tmp_path / name
    Image.new("RGB", size, colour).save(path)
    return path


def _intersects(first, second) -> bool:
    return not (
        first[2] <= second[0]
        or first[0] >= second[2]
        or first[3] <= second[1]
        or first[1] >= second[3]
    )


def _diff_box(before, after):
    from PIL import Image, ImageChops

    with Image.open(before) as first, Image.open(after) as second:
        diff = ImageChops.difference(first.convert("RGB"), second.convert("RGB"))
        return diff.getbbox()


def test_card_panel_matches_content_and_keeps_photo_visible(tmp_path):
    """Пункт 2: панель по содержимому, фон просвечивает, поля 6%."""
    from rag_assistant.content.slots_card import render_slots_card

    sections = slots_post.slots_sections(_two_groups_slots())
    source = _image(tmp_path)

    card = render_slots_card(source, sections, location_id=LOCATION_TK_BB)

    panel = card.panel_box
    assert panel is not None
    # Панель не на всю высоту: только по содержимому плюс отступы.
    assert 0 < panel[3] - panel[1] < int(card.height * 0.85)
    # Текст не вылезает за панель и за поля.
    assert card.text_bbox[0] >= panel[0] and card.text_bbox[2] <= panel[2]
    assert card.text_bbox[1] >= panel[1] and card.text_bbox[3] <= panel[3]
    # Поля по бокам 6%, панель в нижней части картинки.
    margin = int(card.width * 0.06)
    assert abs(panel[0] - margin) <= 2 and abs(panel[2] - (card.width - margin)) <= 2
    assert panel[3] >= int(card.height * 0.9)

    with Image.open(card.path) as rendered:
        # Вне панели фон не изменился.
        assert rendered.getpixel((10, 10)) == (60, 90, 120)
        assert rendered.getpixel((10, card.height - 10)) == (60, 90, 120)

    # Внутри панели фон виден: разные фоны дают разные пиксели (не заливка).
    dark = render_slots_card(
        _image(tmp_path, "dark.png", (30, 40, 60)),
        sections,
        location_id=LOCATION_TK_BB,
    )
    light = render_slots_card(
        _image(tmp_path, "light.png", (210, 180, 150)),
        sections,
        location_id=LOCATION_TK_BB,
    )
    probe = (dark.panel_box[0] + 6, dark.panel_box[1] + (dark.panel_box[3] - dark.panel_box[1]) // 2)
    with Image.open(dark.path) as first, Image.open(light.path) as second:
        dark_pixel = first.getpixel(probe)
        light_pixel = second.getpixel(probe)
    assert dark_pixel != light_pixel
    assert dark_pixel != (0, 0, 0) and light_pixel != (0, 0, 0)


def test_card_brand_top_right_above_panel(tmp_path):
    """Пункт 2: бренд в правом верхнем углу, поверх панели и текста."""
    from rag_assistant.content.branding import BRAND_POST_WIDTH_RATIO
    from rag_assistant.content.slots_card import render_slots_card

    sections = slots_post.slots_sections(_two_groups_slots())
    source = _image(tmp_path, colour=(30, 40, 60))

    branded = render_slots_card(source, sections, location_id=LOCATION_TK_BB)
    plain = render_slots_card(source, sections, location_id=LOCATION_TK_BB, brand=False)

    assert branded.brand_box is not None
    box = branded.brand_box
    assert box[2] - box[0] <= int(branded.width * BRAND_POST_WIDTH_RATIO) + 1
    assert box[2] >= branded.width * 0.7
    assert box[1] <= branded.height * 0.05
    assert not _intersects(box, branded.panel_box)
    assert not _intersects(box, branded.text_bbox)

    # Бренд нарисован поверх всего: отличия от версии без бренда — только его зона.
    diff = _diff_box(plain.path, branded.path)
    assert diff is not None
    pad = max(8, int(branded.width * 0.02))
    assert diff[0] >= box[0] - pad and diff[2] <= box[2] + pad
    assert diff[1] >= box[1] - pad and diff[3] <= box[3] + pad


def test_card_long_list_does_not_break_layout(tmp_path):
    """Пункт 2: длинные списки сокращаются слотами, раскладка цела."""
    from rag_assistant.content.slots_card import render_slots_card

    rows = []
    for index in range(6):
        rows.append(
            (
                f"Мастер {index + 1}",
                "Мастер маникюра и педикюра",
                [(540, 21 * 60)],
            )
        )
    sections = slots_post.slots_sections(_slots(TODAY, rows))
    card = render_slots_card(
        _image(tmp_path), sections, location_id=LOCATION_TK_BB
    )

    panel = card.panel_box
    assert panel[1] >= card.brand_box[3]
    assert panel[3] <= card.height
    assert card.text_bbox[0] >= panel[0] and card.text_bbox[2] <= panel[2]
    assert card.text_bbox[1] >= panel[1] and card.text_bbox[3] <= panel[3]
    assert 0 < panel[3] - panel[1] < int(card.height * 0.9)


def test_hours_line_comes_from_own_profile(monkeypatch):
    """Пункт 3: «Часы работы» — факт профиля своей локации, не слоты."""
    bb_slots = _two_groups_slots()
    bb = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BB,
        today=TODAY,
        slots=bb_slots,
        facts=facts_for(LOCATION_TK_BB),
    )
    bl = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BL,
        today=TODAY,
        slots=_belyaevo_slots(),
        facts=facts_for(LOCATION_TK_BL),
    )

    assert "Часы работы: 10:00–22:00." in bb.text
    assert "Часы работы: 09:00–21:00." in bl.text
    assert bb.text.index("Часы работы") < bb.text.index("По данным на")
    # В блоке слотов конца рабочего дня нет — только времена начала.
    for draft in (bb, bl):
        slots_part = draft.text.split("Часы работы")[0]
        assert "до 22:00" not in slots_part
        assert "22:00" not in slots_part
        assert "21:00" not in slots_part


def test_cqg_requires_nothing_from_hours_line(monkeypatch):
    """CQG подтверждает часы профилем: строка не мешает решению approve."""
    slots = _two_groups_slots()
    draft = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BB, today=TODAY, slots=slots, facts=facts_for(LOCATION_TK_BB)
    )
    row = slots_post.build_schedule_slots_plan_row(
        LOCATION_TK_BB, today=TODAY, slots=slots
    )

    report = validate_post_draft(
        draft,
        plan_row=row,
        facts=facts_for(LOCATION_TK_BB),
        today=TODAY,
        with_judge=False,
        check_contacts=True,
    )

    hours = [claim for claim in report.claim_checks if claim.claim_type == "hours"]
    assert hours and all(claim.confirmed for claim in hours)
    assert report.decision == "approve", [issue.code for issue in report.issues]

def _all_texts(messages) -> str:
    return "\n".join(getattr(message, "text", "") or "" for message in messages)


def _enter(bot: TelegramBot, location_id: str = LOCATION_TK_BB) -> None:
    bot.handle(_cb("mode:post"))
    bot.handle(_cb(f"loc:{location_id}"))


def _photos(messages) -> list[str]:
    paths: list[str] = []
    for message in messages:
        paths.extend(str(item) for item in (message.photo_paths or ()))
    return paths


class _RecordingGenerator:
    """Подмена генерации картинки: реальный файл в tmp-каталоге теста."""

    def __init__(self, path):
        self.path = path

    def __call__(self, draft, crop_story=False):
        return SimpleNamespace(
            path=Path(self.path), model="gpt-image-2", size="1024x1536", variant=1
        )


def _brand_calls(monkeypatch):
    """Считает наложения бренда: kind по каждому вызову paste_brand."""
    import rag_assistant.content.branding as branding

    calls: list[str] = []
    real = branding.paste_brand

    def counting(image, location_id, *, kind="post"):
        calls.append(kind)
        return real(image, location_id, kind=kind)

    monkeypatch.setattr(branding, "paste_brand", counting)
    # plain_visual импортирует paste_brand по имени — подменяем и там.
    from rag_assistant.content import plain_visual

    monkeypatch.setattr(plain_visual, "paste_brand", counting)
    return calls


def test_generation_error_offers_three_choices(monkeypatch, tmp_path):
    """Пункт 6: 402 не показывается пользователю, предлагаются три варианта."""
    from rag_assistant.content import plain_visual
    from rag_assistant.content.visuals import VisualError

    monkeypatch.setattr(plain_visual, "PLAIN_OUTPUT_DIR", tmp_path)

    def failing(draft, crop_story=False):
        raise VisualError(
            "Generation unavailable: Error code: 402 - "
            "{'error': {'message': 'Insufficient balance'}}"
        )

    _slot_map(monkeypatch, {(LOCATION_TK_BB, TODAY): _two_groups_slots()})
    bot = _bot(monkeypatch, image_generator=failing, visual_gate=True)
    _enter(bot)
    bot.handle(_msg("Сделай свободные окошки"))

    messages = bot.handle(_cb("visual:generate"))

    texts = _all_texts(messages)
    assert "Генерация картинок сейчас недоступна" in texts
    assert "проверьте баланс у провайдера" in texts
    assert "Insufficient balance" not in texts
    assert "402" not in texts
    markup = str(
        [message.reply_markup for message in messages if message.reply_markup]
    )
    for data in ("visual:plain", "visual:bank_only", "visual:none"):
        assert data in markup, data

    # «Карточка без фото» доступна всегда — в том числе для окошек.
    plain = bot.handle(_cb("visual:plain"))

    assert "фирменном фоне" in _all_texts(plain)
    session = _session(bot)
    assert session.pending_post is not None
    assert session.pending_post.visual_source == "plain"
    photos = _photos(plain)
    assert photos and Path(photos[0]).is_file()


def test_generation_error_hides_network_details(monkeypatch):
    """Пункт 6: сетевые ошибки с латиницей тоже скрываются, детали — в лог."""
    from rag_assistant.content.visuals import VisualError

    def failing(draft, crop_story=False):
        raise VisualError(
            "HTTPSConnectionPool(host='api.proxyapi.ru', port=443): Read timed out"
        )

    _slot_map(monkeypatch, {(LOCATION_TK_BB, TODAY): _two_groups_slots()})
    bot = _bot(monkeypatch, image_generator=failing, visual_gate=True)
    _enter(bot)
    bot.handle(_msg("Сделай свободные окошки"))

    messages = bot.handle(_cb("visual:generate"))

    texts = _all_texts(messages)
    assert "Генерация картинок сейчас недоступна" in texts
    assert "Read timed out" not in texts
    assert "proxyapi" not in texts


def test_plain_choice_without_photo_for_slots(monkeypatch, tmp_path):
    """Пункт 6: «Карточка без фото» на фирменном фоне с окнами и брендом."""
    from rag_assistant.content import plain_visual

    monkeypatch.setattr(plain_visual, "PLAIN_OUTPUT_DIR", tmp_path / "plain")
    calls = _brand_calls(monkeypatch)
    _slot_map(monkeypatch, {(LOCATION_TK_BB, TODAY): _two_groups_slots()})
    bot = _bot(monkeypatch)
    _enter(bot)
    bot.handle(_msg("Сделай свободные окошки"))

    messages = bot.handle(_cb("visual:plain"))

    photos = _photos(messages)
    assert photos and Path(photos[0]).is_file()
    with Image.open(photos[0]) as card:
        assert card.size == (1024, 1536)
    session = _session(bot)
    assert session.pending_post.visual_source == "plain"
    # Логотип на фирменном фоне один: карточка бренд не накладывает повторно.
    assert calls.count("post") == 1


def test_plain_card_available_on_visual_question_for_slots(monkeypatch, tmp_path):
    """Пункт 6: для окошек «Карточка без фото» доступна всегда."""
    from rag_assistant.content import plain_visual

    monkeypatch.setattr(plain_visual, "PLAIN_OUTPUT_DIR", tmp_path / "plain")
    _slot_map(monkeypatch, {(LOCATION_TK_BB, TODAY): _two_groups_slots()})
    bot = _bot(monkeypatch, visual_gate=True)
    _enter(bot)

    question = bot.handle(_msg("Сделай свободные окошки"))

    assert "visual:plain" in str(question[-1].reply_markup)

    messages = bot.handle(_cb("visual:plain"))

    session = _session(bot)
    assert session.pending_post is not None
    assert session.pending_post.visual_source == "plain"
    photos = _photos(messages)
    assert photos and Path(photos[0]).is_file()


def test_end_to_end_free_slots_card_and_story(monkeypatch, tmp_path):
    """Пункт 7: окошки → карточка → сторис для Бабушкинской и Беляево."""
    from rag_assistant.content import plain_visual

    # Цифры AI-карточки (запуск 12В) в этом сквозном сценарии не проверяем:
    # верификатор подменён, чтобы тест не обращался к модели.
    monkeypatch.setattr(
        handlers_module, "verify_slots_card", lambda path, expected: True
    )
    monkeypatch.setattr(plain_visual, "PLAIN_OUTPUT_DIR", tmp_path / "plain")
    stories = tmp_path / "stories"
    stories.mkdir()
    calls = _brand_calls(monkeypatch)
    cases = (
        (LOCATION_TK_BB, BB_PROFILE, "#БьютиМенжинского", "Менжинского"),
        (LOCATION_TK_BL, BL_PROFILE, "#БьютиБеляево", "Миклухо"),
    )
    for location_id, profile, hashtag, marker in cases:
        calls.clear()
        background = _image(
            tmp_path, f"{location_id}.png", (70, 90, 120), (1024, 1536)
        )
        _slot_map(
            monkeypatch,
            {
                (LOCATION_TK_BB, TODAY): _two_groups_slots(),
                (LOCATION_TK_BL, TODAY): _belyaevo_slots(),
            },
        )
        bot = _bot(
            monkeypatch,
            image_generator=_RecordingGenerator(background),
            visual_gate=True,
            story_images_dir=stories,
        )
        _enter(bot, location_id)
        bot.handle(_msg("Сделай свободные окошки"))

        messages = bot.handle(_cb("visual:generate"))

        session = _session(bot)
        draft = session.pending_post
        assert draft is not None
        assert draft.location_id == location_id
        assert draft.format == "Свободные окошки"
        assert f"Часы работы: {profile['hours']}." in draft.text
        assert hashtag in draft.hashtags
        assert marker in draft.text
        assert "Мастер маникюра и педикюра\n" in draft.text
        # В блоке слотов только времена начала.
        assert "до 22:00" not in draft.text
        photos = _photos(messages)
        assert photos and Path(photos[0]).is_file()

        story_messages = bot.handle(_msg("Сделай сторис"))

        assert "Нет черновика" not in _all_texts(story_messages)
        assert session.pending_story is not None
        assert session.pending_story.title == "Свободные окошки"
        story_photos = _photos(story_messages)
        assert story_photos and Path(story_photos[-1]).is_file()
        # Бренд на сторис один: фон сторис не брендируется повторно.
        assert calls.count("story") == 1

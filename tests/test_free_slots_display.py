"""Тесты запуска 12: показ «Свободных окошек» временами начала и по должностям.

Проверяется: времена начала вместо интервалов (шаг 180, последнее начало =
конец интервала минус 60), лимиты в группе и во всём посте, группировка по
столбцу «Должность» из таблицы расписания, окно «сегодня + завтра до 12:00»,
карточка окошек и бренд поста (правый верхний угол, 25%, отступ 4%), а также
что бренд сторис не изменился.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook
from quality_fixtures import facts_tk

from rag_assistant import schedule as schedule_module
from rag_assistant.content import free_slots_display as display
from rag_assistant.content import free_slots_schedule as slots_post
from rag_assistant.content.branding import (
    BRAND_POST_WIDTH_RATIO,
    POST_MARGIN_RATIO,
    STORY_MAX_WIDTH_RATIO,
    STORY_ZONE_BOTTOM,
    STORY_ZONE_TOP,
    apply_brand,
    post_brand_box,
    template_is_branded,
)
from rag_assistant.content.quality_gate import validate_post_draft
from rag_assistant.content.slots_card import render_slots_card
from rag_assistant.knowledge.locations import (
    LOCATION_TK,
    LOCATION_TK_BB,
    LOCATION_TK_BL,
)

UTC = timezone.utc
DAY = date(2026, 12, 24)
NEXT = DAY + timedelta(days=1)
NOW = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)  # 09:00 МСК
BRANCHES = {
    LOCATION_TK: "183947",
    LOCATION_TK_BB: "183947",
    LOCATION_TK_BL: "99817",
}
HEADERS = (
    "Филиал",
    "Дата",
    "Мастер",
    "Рабочие интервалы",
    "Доступно, мин",
    "Занято, мин",
    "Загрузка",
    "Свободные интервалы",
)
POSITION_HEADER = "Должность"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Изоляция от .env: настройки задаются только через monkeypatch."""
    monkeypatch.setenv("ALCOHOL_POLICY", "")
    monkeypatch.delenv("VALIDATION_REPORTS_DIR", raising=False)
    monkeypatch.delenv("JUDGE_MODEL", raising=False)


def _xlsx(rows, *, with_position: bool = True) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Расписание"
    headers = list(HEADERS)
    if with_position:
        headers.insert(3, POSITION_HEADER)
    sheet.append(headers)
    for row in rows:
        sheet.append(list(row))
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _data(rows, *, with_position: bool = True, fetched_at: datetime | None = NOW):
    parsed = schedule_module.parse_schedule(_xlsx(rows, with_position=with_position))
    return replace(parsed, fetched_at=fetched_at)


def _row(branch: str, day: date, position: str, master: str, free: str, *, with_position: bool = True):
    stamp = day.strftime("%d.%m.%Y")
    base = [branch, stamp, master, "10:00–22:00", 0, 0, "0%", free]
    if with_position:
        base.insert(3, position)
    return base


def _patch_schedule(monkeypatch, data):
    monkeypatch.setattr(schedule_module, "is_configured", lambda: True)
    monkeypatch.setattr(schedule_module, "load_schedule", lambda **kwargs: data)
    monkeypatch.setattr(
        schedule_module,
        "branch_for_location",
        lambda location_id, path=None: BRANCHES.get(str(location_id or "").strip()),
    )


def _slots(location_id: str, day: date, data):
    return slots_post.collect_schedule_slots(location_id, day, now=NOW)


def _draft(slots, *, today: date = DAY, tomorrow_slots=None):
    return slots_post.build_schedule_slots_draft(
        LOCATION_TK_BB,
        today=today,
        slots=slots,
        facts=facts_tk(),
        tomorrow_slots=tomorrow_slots,
    )


def _three_positions_rows(day: date = DAY):
    """Пример из расписания: 10:00–11:00, 11:30–13:00, 14:20–22:00."""
    return [
        _row("183947", day, "Мастер маникюра и педикюра", "Карина", "10:00–11:00 (60 мин)"),
        _row("183947", day, "Мастер педикюра", "Ляля Ахметханова", "11:30–13:00 (90 мин)"),
        _row(
            "183947",
            day,
            "Мастер ногтевого сервиса",
            "Наталья Прошкина",
            "14:20–22:00 (460 мин)",
        ),
    ]


def test_example_gives_only_start_times(monkeypatch):
    data = _data(_three_positions_rows())
    _patch_schedule(monkeypatch, data)
    slots = _slots(LOCATION_TK_BB, DAY, data)

    text = _draft(slots).text
    block = slots_post.windows_block(slots)

    assert block == "\n".join(
        [
            "Сегодня, 24 декабря:",
            "Мастер маникюра и педикюра",
            "Карина: 10:00",
            "Мастер педикюра",
            "Ляля: 11:30",
            "Мастер ногтевого сервиса",
            "Наталья: 14:20, 17:20, 20:20",
        ]
    )
    for start in ("10:00", "11:30", "14:20", "17:20", "20:20"):
        assert start in block
    assert block in text
    # Конец интервала, длительности и конец рабочего дня не выводятся.
    for forbidden in ("22:00", "–", "—", " мин", "мин)", "до 22", "мастер работает"):
        assert forbidden not in block, forbidden


def test_variants_rules():
    # Запуск 12Б-6: минимальное окно после начала — 30 минут (стрижка — норма),
    # поэтому окно 45 минут уже даёт время начала, а 29 минут — нет.
    assert display.start_variants(10 * 60, 10 * 60 + 45) == (10 * 60,)
    assert display.start_variants(10 * 60, 10 * 60 + 30) == (10 * 60,)
    assert display.start_variants(10 * 60, 10 * 60 + 29) == ()
    # 60–90 минут — одно время начала.
    assert display.start_variants(10 * 60, 11 * 60) == (10 * 60,)
    assert display.start_variants(11 * 60 + 30, 13 * 60) == (11 * 60 + 30,)
    # Шаг 180 минут; последнее начало = конец минус 30 (но шаг не даёт позже
    # 20:20 в окне до 22:00), правило закрытия салона применяется отдельно.
    assert display.start_variants(14 * 60 + 20, 22 * 60) == (
        14 * 60 + 20,
        17 * 60 + 20,
        20 * 60 + 20,
    )
    assert 22 * 60 not in display.start_variants(14 * 60 + 20, 22 * 60)


def test_22_00_never_shown_for_full_evening_window(monkeypatch):
    rows = [
        _row("183947", DAY, "Мастер маникюра", "Карина", "21:00–22:00 (60 мин)"),
    ]
    data = _data(rows)
    _patch_schedule(monkeypatch, data)
    slots = _slots(LOCATION_TK_BB, DAY, data)

    block = slots_post.windows_block(slots)

    assert "21:00" in block
    assert "22:00" not in block


def test_per_group_and_total_limits(monkeypatch):
    rows = [
        _row("183947", DAY, "Мастер маникюра", "Карина", "09:00–20:00 (660 мин)"),
        _row("183947", DAY, "Мастер педикюра", "Ляля", "09:00–20:00 (660 мин)"),
    ]
    data = _data(rows)
    _patch_schedule(monkeypatch, data)
    slots = _slots(LOCATION_TK_BB, DAY, data)

    section = slots_post.slots_sections(slots)[0]

    assert len(section.groups) == 2
    for group in section.groups:
        # Запуск 12Б-6: отступ SLOTS_LEAD_MINUTES=60 от текущего времени (09:00)
        # скрывает 09:00 — первое начало не раньше 10:00, поэтому времён на
        # одного меньше лимита MAX_WINDOWS; лимит на мастера соблюдён.
        assert len(group.starts) == display.MAX_WINDOWS - 1
        assert group.starts[0] >= 10 * 60
    assert len(section.starts) <= display.MAX_WINDOWS_TOTAL

    monkeypatch.setattr(display, "MAX_WINDOWS_TOTAL", 3)
    limited = slots_post.slots_sections(slots)[0]
    assert sum(len(group.starts) for group in limited.groups) == 3
    block = slots_post.windows_block(slots)
    assert "и ещё" not in block and "и другие" not in block


def test_position_grouping_order_merge_and_untitled_tail(monkeypatch):
    rows = [
        _row("183947", DAY, "Мастер маникюра", "Карина", "10:00–11:00 (60 мин)"),
        _row("183947", DAY, "Мастер педикюра", "Ляля", "15:00–16:00 (60 мин)"),
        _row(
            "183947",
            DAY,
            "Мастер маникюра",
            "Вера",
            "10:00–11:00 (60 мин), 12:00–13:00 (60 мин)",
        ),
        _row("183947", DAY, "", "Ольга", "16:00–17:00 (60 мин)"),
    ]
    data = _data(rows)
    _patch_schedule(monkeypatch, data)
    slots = _slots(LOCATION_TK_BB, DAY, data)

    section = slots_post.slots_sections(slots)[0]

    assert [group.title for group in section.groups] == [
        "Мастер маникюра",
        "Мастер педикюра",
        "",
    ]
    assert section.groups[0].starts == (10 * 60, 12 * 60)
    lines = slots_post.windows_block(slots).splitlines()
    assert lines[1] == "Мастер маникюра"
    assert lines[2] == "Карина: 10:00"
    assert lines[3] == "Вера: 10:00, 12:00"
    assert lines[4] == "Мастер педикюра"
    assert lines[5] == "Ляля: 15:00"
    # Строка без должности — в общем блоке без заголовка, по мастеру.
    assert lines[6] == "Ольга: 16:00"


def test_without_position_column_groups_by_master(monkeypatch):
    rows = [
        _row("183947", DAY, "", "Карина", "10:00–11:00 (60 мин)", with_position=False)
    ]
    data = _data(rows, with_position=False)
    _patch_schedule(monkeypatch, data)
    slots = _slots(LOCATION_TK_BB, DAY, data)

    # Без столбца «Должность» — группы по мастерам, но только времена начала.
    assert slots_post.windows_block(slots) == "Сегодня, 24 декабря:\nКарина: 10:00"


def test_empty_positions_group_by_master(monkeypatch):
    rows = [_row("183947", DAY, "   ", "Карина", "10:00–11:00 (60 мин)")]
    data = _data(rows)
    _patch_schedule(monkeypatch, data)
    slots = _slots(LOCATION_TK_BB, DAY, data)

    block = slots_post.windows_block(slots)

    assert block == "Сегодня, 24 декабря:\nКарина: 10:00"
    assert "Мастер" not in block and "–" not in block



def test_tomorrow_morning_until_noon(monkeypatch):
    rows = [
        *_three_positions_rows(DAY),
        _row(
            "183947",
            NEXT,
            "Мастер маникюра и педикюра",
            "Карина",
            "09:00–14:00 (300 мин), 11:30–14:00 (150 мин), 15:00–18:00 (180 мин)",
        ),
    ]
    data = _data(rows)
    _patch_schedule(monkeypatch, data)
    today_slots = _slots(LOCATION_TK_BB, DAY, data)
    tomorrow_slots = _slots(LOCATION_TK_BB, NEXT, data)

    sections = slots_post.slots_sections(
        today_slots, tomorrow_slots=tomorrow_slots, today=DAY
    )
    text = _draft(
        today_slots, today=DAY, tomorrow_slots=tomorrow_slots
    ).text

    assert [section.key for section in sections] == [
        display.SECTION_TODAY,
        display.SECTION_TOMORROW,
    ]
    assert "Завтра утром, 25 декабря:" in text
    # Запуск 12Б-6: «завтра до 12:00» — это «начало ≤ 12:00»: окно 09:00–14:00
    # даёт 09:00 и 12:00 (после 12:00 окно продолжается), 11:30–14:00 даёт
    # 11:30, а 15:00 — уже не утро.
    morning = sections[1]
    assert morning.groups[0].starts == (9 * 60, 11 * 60 + 30, 12 * 60)
    assert "12:00" in text
    assert "15:00" not in text


def test_tomorrow_morning_only_for_today_post(monkeypatch):
    rows = [
        *_three_positions_rows(DAY),
        _row("183947", NEXT, "Мастер маникюра", "Карина", "09:00–11:00 (120 мин)"),
    ]
    data = _data(rows)
    _patch_schedule(monkeypatch, data)
    tomorrow_slots = _slots(LOCATION_TK_BB, NEXT, data)
    tomorrow_post = _slots(LOCATION_TK_BB, NEXT, data)

    text = _draft(tomorrow_post, today=NEXT, tomorrow_slots=tomorrow_slots).text

    assert "Завтра утром" not in text
    assert "Сегодня, 25 декабря:" in text


def test_only_tomorrow_morning_still_builds_post(monkeypatch):
    rows = [
        _row("183947", DAY, "Мастер маникюра", "Карина", ""),
        _row("183947", NEXT, "Мастер маникюра", "Карина", "09:00–11:00 (120 мин)"),
    ]
    data = _data(rows)
    _patch_schedule(monkeypatch, data)
    today_slots = _slots(LOCATION_TK_BB, DAY, data)
    tomorrow_slots = _slots(LOCATION_TK_BB, NEXT, data)

    assert today_slots.has_rows
    assert not today_slots.has_windows
    assert slots_post.has_display_windows(
        today_slots, tomorrow_slots=tomorrow_slots, today=DAY
    )

    draft = _draft(today_slots, today=DAY, tomorrow_slots=tomorrow_slots)

    assert "Завтра утром, 25 декабря:" in draft.text
    assert "09:00" in draft.text
    assert "Сегодня" not in draft.text



def _image(tmp_path, name="post.png", size=(1000, 1000)):
    from PIL import Image

    path = tmp_path / name
    Image.new("RGB", size, (200, 200, 200)).save(path)
    return path


def _diff_box(before, after):
    from PIL import Image, ImageChops

    with Image.open(before) as first, Image.open(after) as second:
        diff = ImageChops.difference(first.convert("RGB"), second.convert("RGB"))
        return diff.getbbox()


def _intersects(first, second) -> bool:
    return not (
        first[2] <= second[0]
        or first[0] >= second[2]
        or first[3] <= second[1]
        or first[1] >= second[3]
    )


@pytest.mark.parametrize(
    "location_id, method",
    [(LOCATION_TK, "logo"), ("ZH_L", "plate")],
)
def test_post_brand_top_right_same_size(tmp_path, location_id, method):
    source = _image(tmp_path, f"{method}.png")
    original = source.read_bytes()

    result = apply_brand(source, location_id, kind="post")

    assert result is not None and result.method == method
    assert source.read_bytes() == original
    box = _diff_box(source, result.path)
    margin = int(1000 * POST_MARGIN_RATIO)
    assert box[2] - box[0] <= int(1000 * BRAND_POST_WIDTH_RATIO)
    assert abs(1000 - box[2] - margin) <= 2
    assert abs(box[1] - margin) <= 2


def test_post_brand_box_matches_painted_logo(tmp_path):
    source = _image(tmp_path, "box.png", (1024, 1536))
    result = apply_brand(source, LOCATION_TK, kind="post")

    box = _diff_box(source, result.path)
    expected = post_brand_box(1024, 1536, LOCATION_TK)
    assert expected is not None
    for painted, planned in zip(box, expected):
        assert abs(painted - planned) <= 2
    assert expected[2] - expected[0] <= int(1024 * BRAND_POST_WIDTH_RATIO)


def test_rebranding_not_repeated_and_original_kept(tmp_path):
    source = _image(tmp_path, "bank-maket.png", (1024, 1536))
    original = source.read_bytes()
    first = apply_brand(source, LOCATION_TK, kind="post")
    second = apply_brand(source, LOCATION_TK, kind="post")

    assert first.path != second.path
    assert first.path.name.endswith("-brand-v1.png")
    assert second.path.name.endswith("-brand-v2.png")
    assert source.read_bytes() == original
    # Макет банка с признаком бренда повторно не брендируется.
    assert template_is_branded("bank-maket-logo.png")
    assert template_is_branded("макет с логотипом", flag=False)


def test_story_brand_unchanged(tmp_path):
    source = _image(tmp_path, "story.png", (1080, 1920))
    result = apply_brand(source, LOCATION_TK, kind="story")

    box = _diff_box(source, result.path)
    assert box[1] >= STORY_ZONE_TOP
    assert box[3] <= STORY_ZONE_BOTTOM
    assert box[2] - box[0] <= int(1080 * STORY_MAX_WIDTH_RATIO)
    assert abs((box[0] + box[2]) / 2 - 540) <= 2


@pytest.mark.parametrize("name", ["bank-maket.png", "user-photo.png"])
def test_slots_card_keeps_text_below_brand(tmp_path, monkeypatch, name):
    rows = _three_positions_rows()
    data = _data(rows)
    _patch_schedule(monkeypatch, data)
    slots = _slots(LOCATION_TK_BB, DAY, data)
    sections = slots_post.slots_sections(slots)
    source = _image(tmp_path, name, (1024, 1536))
    original = source.read_bytes()

    card = render_slots_card(source, sections, location_id=LOCATION_TK)

    assert source.read_bytes() == original
    assert card.path != source
    assert card.brand_box is not None
    assert not _intersects(card.brand_box, card.text_bbox)
    assert card.text_bbox[1] >= card.brand_box[3]
    assert card.brand_box[2] - card.brand_box[0] <= int(
        1024 * BRAND_POST_WIDTH_RATIO
    )
    assert abs(1024 - card.brand_box[2] - int(1024 * POST_MARGIN_RATIO)) <= 2
    text = "\n".join(card.lines)
    assert "Мастер маникюра и педикюра" in text.replace("\n", " ")
    assert "Карина: 10:00" in text
    assert "20:20" in text
    for forbidden in ("22:00", "–", "—", " мин"):
        assert forbidden not in text



def test_cqg_passes_on_start_times_and_positions(monkeypatch):
    data = _data(_three_positions_rows())
    _patch_schedule(monkeypatch, data)
    slots = _slots(LOCATION_TK_BB, DAY, data)
    draft = slots_post.build_schedule_slots_draft(
        LOCATION_TK_BB, today=DAY, slots=slots, facts=facts_tk()
    )
    plan_row = slots_post.build_schedule_slots_plan_row(
        LOCATION_TK_BB, today=DAY, slots=slots
    )

    report = validate_post_draft(
        draft,
        plan_row=plan_row,
        facts=facts_tk(),
        today=DAY,
        with_judge=False,
        check_contacts=True,
    )

    codes = {issue.code for issue in report.issues}
    assert report.decision == "approve", [
        f"{issue.code}: {issue.message}" for issue in report.issues
    ]
    assert "unconfirmed_claim" not in codes
    assert "missing_contacts" not in codes
    assert "foreign_contact" not in codes
    assert not any(issue.code == "unconfirmed_slot_time" for issue in report.issues)


def test_belyaevo_and_babushkinskaya_slots_not_mixed(monkeypatch):
    rows = [
        _row("183947", DAY, "Мастер маникюра", "Карина", "10:00–11:00 (60 мин)"),
        _row("99817", DAY, "Мастер педикюра", "Тина", "12:00–13:00 (60 мин)"),
    ]
    data = _data(rows)
    _patch_schedule(monkeypatch, data)

    bb = slots_post.windows_block(_slots(LOCATION_TK_BB, DAY, data))
    bl = slots_post.windows_block(_slots(LOCATION_TK_BL, DAY, data))

    assert bb == "Сегодня, 24 декабря:\nМастер маникюра\nКарина: 10:00"
    assert bl == "Сегодня, 24 декабря:\nМастер педикюра\nТина: 12:00"
    assert "Карина" not in bl and "Тина" not in bb


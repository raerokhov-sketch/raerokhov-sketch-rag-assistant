"""Тесты раскладки сторис (пункт 5а): центр 700–1230 чистый, зоны и кегль.

Проверяется ``compute_story_layout`` и ``render_story_image``: ни один bbox
текста не заходит в центр, кегль не ниже 36, бренд живёт в зоне 250–400,
скрим не закрашивает центр, длинные тексты сокращаются с предупреждением.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageChops

from rag_assistant.content.story import (
    OFFER_GAP,
    SAFE_MARGIN_BOTTOM,
    SAFE_MARGIN_TOP,
    SIDE_MARGIN,
    STORY_BOTTOM_BOTTOM,
    STORY_BOTTOM_TOP,
    STORY_BRAND_BOTTOM,
    STORY_BRAND_TOP,
    STORY_CENTER_BOTTOM,
    STORY_CENTER_TOP,
    STORY_HEIGHT,
    STORY_MIN_FONT_SIZE,
    STORY_TITLE_TOP,
    STORY_WIDTH,
    StoryText,
    compute_story_layout,
    render_story_image,
)

CENTER = (STORY_CENTER_TOP, STORY_CENTER_BOTTOM)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Изоляция от .env: настройки задаём только через monkeypatch."""
    monkeypatch.setenv("ALCOHOL_POLICY", "")
    monkeypatch.delenv("VALIDATION_REPORTS_DIR", raising=False)
    monkeypatch.delenv("JUDGE_MODEL", raising=False)


def _story_texts() -> list[StoryText]:
    return [
        StoryText(
            title="Окрашивание волос в Точке Красоты",
            offer="Уход и стойкий цвет без лишних слов",
            cta="Записаться сегодня",
        ),
        StoryText(title="Уход", offer="Блеск", cta="Записаться"),
        StoryText(
            title="Очень длинный заголовок для проверки переноса слов",
            offer="Оффер " * 6,
            cta="Записаться сейчас",
        ),
        StoryText(
            title="Окрашивание волос в Точке Красоты сегодня",
            offer="Уход за волосами и стойкий цвет без лишних слов каждый день",
            cta="Записаться онлайн сегодня",
        ),
        StoryText(title="Только заголовок без оффера"),
        StoryText(title="Заголовок", offer="Только оффер без призыва"),
    ]


def _intersects(bbox: tuple[int, int, int, int], top: int, bottom: int) -> bool:
    return not (bbox[3] <= top or bbox[1] >= bottom)


def _background(tmp_path: Path, colour=(100, 120, 140)) -> Path:
    path = tmp_path / "bg.png"
    Image.new("RGB", (STORY_WIDTH, STORY_HEIGHT), colour).save(path)
    return path


@pytest.mark.parametrize("story", _story_texts())
def test_text_never_enters_center_zone(story: StoryText):
    layout = compute_story_layout(story)
    for block in layout.blocks:
        assert not _intersects(block.bbox, *CENTER), (block.role, block.bbox)
        for line in block.lines:
            assert not _intersects(line.bbox, *CENTER), (block.role, line.text)


@pytest.mark.parametrize("story", _story_texts())
def test_font_size_never_below_minimum(story: StoryText):
    layout = compute_story_layout(story)
    assert layout.blocks
    for block in layout.blocks:
        assert block.font_size >= STORY_MIN_FONT_SIZE


@pytest.mark.parametrize("story", _story_texts())
def test_text_inside_safe_margins(story: StoryText):
    layout = compute_story_layout(story)
    for block in layout.blocks:
        for line in block.lines:
            assert line.bbox[0] >= SIDE_MARGIN
            assert line.bbox[2] <= STORY_WIDTH - SIDE_MARGIN
            assert line.bbox[1] >= SAFE_MARGIN_TOP
            assert line.bbox[3] <= STORY_HEIGHT - SAFE_MARGIN_BOTTOM


@pytest.mark.parametrize("story", _story_texts())
def test_title_zone_and_brand_zone_do_not_overlap(story: StoryText):
    layout = compute_story_layout(story)
    for block in layout.blocks:
        if block.role == "title":
            assert block.bbox[1] >= STORY_TITLE_TOP
            assert block.bbox[3] <= STORY_CENTER_TOP
        assert not _intersects(block.bbox, STORY_BRAND_TOP, STORY_BRAND_BOTTOM)


@pytest.mark.parametrize("story", _story_texts())
def test_offer_and_cta_live_in_bottom_zone(story: StoryText):
    layout = compute_story_layout(story)
    bottom_blocks = [block for block in layout.blocks if block.role != "title"]
    for block in bottom_blocks:
        assert block.bbox[1] >= STORY_BOTTOM_TOP
        assert block.bbox[3] <= STORY_BOTTOM_BOTTOM
    if len(bottom_blocks) == 2:
        first, second = sorted(bottom_blocks, key=lambda item: item.bbox[1])
        assert second.bbox[1] - first.bbox[3] >= OFFER_GAP - 1


def test_empty_story_has_no_blocks_and_no_warnings():
    layout = compute_story_layout(StoryText(title=""))
    assert layout.blocks == ()
    assert layout.warnings == ()


def test_short_story_has_no_warnings():
    layout = compute_story_layout(
        StoryText(title="Уход", offer="Блеск", cta="Записаться")
    )
    assert layout.warnings == ()


def test_very_long_title_is_shortened_with_warning():
    long_title = "Очень длинный заголовок сторис " * 12
    layout = compute_story_layout(
        StoryText(title=long_title, offer="Оффер", cta="Записаться")
    )
    title = next(block for block in layout.blocks if block.role == "title")
    assert title.font_size >= STORY_MIN_FONT_SIZE
    assert layout.warnings
    assert any("title" in warning for warning in layout.warnings)
    # Текст не теряется молча: он сокращён по границе слова с многоточием.
    assert title.lines[-1].text.endswith("…")
    assert not _intersects(title.bbox, *CENTER)


def test_very_long_offer_and_cta_fit_bottom_zone():
    layout = compute_story_layout(
        StoryText(
            title="Заголовок",
            offer="Очень длинный оффер про уход за волосами " * 10,
            cta="Записаться прямо сейчас и получить консультацию " * 4,
        )
    )
    bottom_blocks = [block for block in layout.blocks if block.role != "title"]
    assert {block.role for block in bottom_blocks} == {"offer", "cta"}
    assert layout.warnings
    for block in bottom_blocks:
        assert block.font_size >= STORY_MIN_FONT_SIZE
        assert block.bbox[1] >= STORY_BOTTOM_TOP
        assert block.bbox[3] <= STORY_BOTTOM_BOTTOM
        assert not _intersects(block.bbox, *CENTER)


def test_render_keeps_center_untouched_by_scrim(tmp_path):
    background = _background(tmp_path)
    story = StoryText(
        title="Окрашивание волос",
        offer="Уход и стойкий цвет",
        cta="Записаться",
    )
    image = render_story_image(
        background, story, output_dir=tmp_path, publication_id="center"
    )
    with Image.open(image.path) as rendered:
        assert rendered.size == (STORY_WIDTH, STORY_HEIGHT)
        for y in (STORY_CENTER_TOP + 5, 960, STORY_CENTER_BOTTOM - 5):
            for x in (SIDE_MARGIN, STORY_WIDTH // 2, STORY_WIDTH - SIDE_MARGIN):
                assert rendered.getpixel((x, y)) == (100, 120, 140)
        # Скрим есть только в верхней и нижней зонах.
        assert rendered.getpixel((540, 260)) != (100, 120, 140)
        assert rendered.getpixel((540, STORY_BOTTOM_BOTTOM - 10)) != (
            100,
            120,
            140,
        )
    assert image.overlay_text


def test_brand_on_story_stays_in_top_zone(tmp_path):
    background = _background(tmp_path)
    story = StoryText(title="Окрашивание", offer="Уход", cta="Записаться")
    branded = render_story_image(
        background,
        story,
        output_dir=tmp_path,
        publication_id="brand",
        location_id="TK",
    )
    plain = render_story_image(
        background,
        story,
        output_dir=tmp_path,
        publication_id="plain",
        location_id="TK",
        brand=False,
    )
    assert branded.brand_applied == "logo"
    assert plain.brand_applied == ""
    with Image.open(branded.path) as first, Image.open(plain.path) as second:
        diff = ImageChops.difference(
            first.convert("RGB"), second.convert("RGB")
        )
        box = diff.getbbox()
    assert box is not None
    assert box[1] >= STORY_BRAND_TOP
    assert box[3] <= STORY_BRAND_BOTTOM
    assert box[2] - box[0] <= int(STORY_WIDTH * 0.40) + 2
    assert abs((box[0] + box[2]) // 2 - STORY_WIDTH // 2) <= 2
    title = next(block for block in branded.layout.blocks if block.role == "title")
    assert not _intersects(title.bbox, STORY_BRAND_TOP, STORY_BRAND_BOTTOM)

"""Карточка «Свободные окошки»: времена начала записи на копии картинки.

Текст карточки собирается из тех же секций, что и текст поста
(``free_slots_display``): заголовок, дата («Сегодня, 25 декабря»), группы
должностей и строки мастеров с временами начала — без интервалов,
длительностей и конца рабочего дня.

Дизайн (запуск 10е):

* фон-фото остаётся видимым: панель с текстом — «матовое стекло» (размытый
  фрагмент фона под панелью) плюс тёмная вуаль ``PANEL_ALPHA`` (130–160);
* панель по высоте ровно по содержимому плюс отступы, скруглённые углы, поля
  по бокам 6% ширины, стоит в средней/нижней части картинки;
* заголовок и панель не пересекают область бренда (``branding.post_brand_box``);
  бренд рисуется ПОСЛЕ панели и поверх всего, под ним всегда светлая
  полупрозрачная плашка со скруглёнными углами (``brand_plate_box``) — логотип
  читается и на светлом интерьере, и на тёмной текстуре;
* шрифты DejaVuSans / DejaVuSans-Bold, кегль не ниже ``CARD_MIN_FONT``;
  контакты и часы работы на карточку не выносятся.

Исходный файл не изменяется, рядом сохраняется ``<имя>-slots-vN.png``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from .branding import paste_brand, post_brand_box

SLOTS_CARD_TITLE = "Свободные окошки"
CARD_SIDE_MARGIN_RATIO = 0.06
CARD_BOTTOM_MARGIN_RATIO = 0.06
CARD_TOP_GAP_RATIO = 0.02
CARD_TITLE_RATIO = 0.085
CARD_DATE_RATIO = 0.052
CARD_HEADER_RATIO = 0.056
CARD_LINE_RATIO = 0.048
CARD_MIN_FONT = 34
CARD_LINE_GAP_RATIO = 0.32
CARD_BLOCK_GAP_RATIO = 0.35
CARD_TITLE_MAX_LINES = 2
PANEL_ALPHA = 145
PANEL_PADDING_RATIO = 0.035
PANEL_RADIUS_RATIO = 0.03
PANEL_BLUR_RATIO = 0.012
TEXT_COLOR = (255, 255, 255, 255)
# Лёгкая светлая полупрозрачная плашка под логотипом (запуск 12А): рисуется на
# любом фоне, чтобы бренд читался на светлом интерьере и на тёмной текстуре.
BRAND_PLATE_ALPHA = 170
BRAND_PLATE_PAD_RATIO = 0.01
BRAND_PLATE_MIN_PAD = 6
BRAND_PLATE_RADIUS_RATIO = 0.015


@dataclass(frozen=True)
class SlotsCard:
    """Готовая карточка окошек: путь, границы текста, панели и область бренда."""

    path: Path
    width: int
    height: int
    text_bbox: tuple[int, int, int, int]
    brand_box: tuple[int, int, int, int] | None
    source: Path
    lines: tuple[str, ...]
    panel_box: tuple[int, int, int, int] | None = None


def _next_card_path(source: Path, directory: Path) -> Path:
    variant = 1
    while True:
        candidate = directory / f"{source.stem}-slots-v{variant}.png"
        if not candidate.exists():
            return candidate
        variant += 1


def _font(path: Path, size: int):
    from PIL import ImageFont

    return ImageFont.truetype(str(path), size=max(CARD_MIN_FONT, int(size)))


def _wrap(draw, text: str, font, max_width: int) -> list[str]:
    words = str(text or "").split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = word if not current else f"{current} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = word
    if current:
        lines.append(current)
    return lines


def _card_entries(sections) -> list[tuple[str, str]]:
    """Строки карточки: ``(вид, текст)`` по секциям.

    Виды: ``title`` — заголовок, ``date`` — «Сегодня, 25 декабря», ``header`` —
    должность, ``line`` — строка мастера с временами начала.
    """
    entries: list[tuple[str, str]] = []
    for section in sections:
        if not section.has_windows:
            continue
        entries.append(("date", section.date_line()))
        for group in section.groups:
            if group.has_title:
                entries.append(("header", group.title))
            for master in group.masters:
                text = master.text()
                if text:
                    entries.append(("line", text))
    return entries


def _trim_sections(sections, limit: int) -> list:
    """Сокращает число времён до ``limit`` (слоты сокращаются, кегль — нет)."""
    from . import free_slots_display as display

    trimmed = []
    for section in sections:
        groups = display.limit_total_slots(section.groups, limit)
        updated = replace(section, groups=groups)
        if updated.has_windows:
            trimmed.append(updated)
    return trimmed


def _title_size(draw, text: str, font_path: Path, max_width: int, start: int) -> int:
    """Кегль заголовка: не меньше ``CARD_MIN_FONT`` и не больше двух рядов."""
    size = max(CARD_MIN_FONT, int(start))
    while size > CARD_MIN_FONT:
        font = _font(font_path, size)
        if len(_wrap(draw, text, font, max_width)) <= CARD_TITLE_MAX_LINES:
            break
        size -= 2
    return max(CARD_MIN_FONT, size)


def _luminance(image, box) -> float:
    """Средняя яркость области фона (диагностика раскладки карточки)."""
    from PIL import ImageStat

    left, top, right, bottom = (max(0, int(value)) for value in box)
    if right <= left or bottom <= top:
        return 128.0
    return float(
        ImageStat.Stat(image.crop((left, top, right, bottom)).convert("L")).mean[0]
    )


def brand_plate_box(
    brand_box: tuple[int, int, int, int], width: int
) -> tuple[int, int, int, int]:
    """Границы светлой плашки под брендом: область логотипа плюс отступ.

    Плашка чуть больше области бренда (``BRAND_PLATE_PAD_RATIO`` ширины), но не
    доходит до панели слотов: панель начинается ниже ``brand_box`` с зазором.
    """
    pad = max(BRAND_PLATE_MIN_PAD, int(width * BRAND_PLATE_PAD_RATIO))
    return (
        brand_box[0] - pad,
        brand_box[1] - pad,
        brand_box[2] + pad,
        brand_box[3] + pad,
    )


def _draw_brand_plate(canvas, brand_box: tuple[int, int, int, int]) -> object:
    """Рисует светлую полупрозрачную плашку со скруглёнными углами под бренд."""
    from PIL import Image, ImageDraw

    width, height = canvas.size
    left, top, right, bottom = brand_plate_box(brand_box, width)
    left, top = max(0, left), max(0, top)
    right, bottom = min(width, right), min(height, bottom)
    if right <= left or bottom <= top:
        return canvas
    plate = Image.new("RGBA", (right - left, bottom - top), (0, 0, 0, 0))
    ImageDraw.Draw(plate).rounded_rectangle(
        [0, 0, plate.width - 1, plate.height - 1],
        radius=max(BRAND_PLATE_MIN_PAD, int(width * BRAND_PLATE_RADIUS_RATIO)),
        fill=(255, 255, 255, BRAND_PLATE_ALPHA),
    )
    composed = canvas.copy()
    composed.alpha_composite(plate, (left, top))
    return composed


def render_slots_card(
    source: Path | str,
    sections,
    *,
    title: str = SLOTS_CARD_TITLE,
    location_id: str = "",
    brand: bool = True,
    output_dir: Path | str | None = None,
) -> SlotsCard:
    """Рисует карточку окошек на копии ``source`` и возвращает её описание."""
    from PIL import Image, ImageDraw, ImageFilter

    from .story import FONT_BOLD, FONT_REGULAR

    source_path = Path(source)
    with Image.open(source_path) as opened:
        canvas = opened.convert("RGBA")
    width, height = canvas.size
    brand_box: tuple[int, int, int, int] | None = None
    if location_id:
        brand_box = post_brand_box(width, height, location_id)

    side = max(12, int(width * CARD_SIDE_MARGIN_RATIO))
    padding = max(12, int(width * PANEL_PADDING_RATIO))
    radius = max(10, int(width * PANEL_RADIUS_RATIO))
    blur = max(2, int(width * PANEL_BLUR_RATIO))
    gap = max(8, int(height * CARD_TOP_GAP_RATIO))
    bottom_limit = height - max(12, int(height * CARD_BOTTOM_MARGIN_RATIO))
    min_top = (brand_box[3] + gap) if brand_box else gap
    panel_left = side
    panel_right = width - side
    content_left = panel_left + padding
    content_width = max(1, panel_right - padding - content_left)
    draw = ImageDraw.Draw(canvas, "RGBA")

    bold = Path(FONT_BOLD)
    regular = Path(FONT_REGULAR)
    title_size = _title_size(
        draw, title, bold, content_width, int(width * CARD_TITLE_RATIO)
    )
    sizes = {
        "title": title_size,
        "date": int(width * CARD_DATE_RATIO),
        "header": int(width * CARD_HEADER_RATIO),
        "line": int(width * CARD_LINE_RATIO),
    }

    def measure(section_list):
        planned: list[tuple[str, int, list[str], int]] = []
        total = 0
        last_kind = ""
        for kind, text in [("title", title), *_card_entries(section_list)]:
            if not str(text).strip():
                continue
            size = max(CARD_MIN_FONT, int(sizes[kind]))
            font = _font(bold if kind in {"title", "header"} else regular, size)
            wrapped = _wrap(draw, text, font, content_width)
            step = int(size * (1 + CARD_LINE_GAP_RATIO))
            if last_kind and kind != last_kind and kind in {"date", "header"}:
                total += int(step * CARD_BLOCK_GAP_RATIO)
            planned.append((kind, size, wrapped, step))
            total += step * len(wrapped)
            last_kind = kind
        return planned, total

    available = max(1, bottom_limit - min_top - 2 * padding)
    planned, total = measure(sections)
    limit = sum(
        len(master.starts)
        for section in sections
        for group in section.groups
        for master in group.masters
    )
    # Контента много — сокращаем слоты по правилам показа, а не кегль.
    while total > available and limit > 1:
        limit -= 1
        planned, total = measure(_trim_sections(sections, limit))
    panel_height = max(
        2 * padding + 1, min(bottom_limit - min_top, total + 2 * padding)
    )
    panel_top = max(min_top, bottom_limit - panel_height)
    panel_box = (panel_left, panel_top, panel_right, panel_top + panel_height)

    # «Матовое стекло»: размытый фрагмент фона под панелью + тёмная вуаль.
    base = canvas.copy()
    panel_size = (panel_right - panel_left, panel_height)
    mask = Image.new("L", panel_size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, panel_size[0] - 1, panel_size[1] - 1), radius=radius, fill=255
    )
    region = base.crop(panel_box).filter(ImageFilter.GaussianBlur(blur))
    canvas.paste(region, (panel_left, panel_top), mask)
    veil = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(veil).rounded_rectangle(
        [panel_left, panel_top, panel_right - 1, panel_box[3] - 1],
        radius=radius,
        fill=(0, 0, 0, PANEL_ALPHA),
    )
    canvas = Image.alpha_composite(canvas, veil)
    draw = ImageDraw.Draw(canvas, "RGBA")

    cursor = panel_top + padding
    text_limit = panel_box[3] - padding
    boxes: list[tuple[int, int, int, int]] = []
    lines_text: list[str] = []
    for kind, size, wrapped, step in planned:
        font = _font(bold if kind in {"title", "header"} else regular, size)
        for line in wrapped:
            if cursor + step > text_limit + 1:
                break
            draw.text((content_left, cursor), line, font=font, fill=TEXT_COLOR)
            boxes.append(draw.textbbox((content_left, cursor), line, font=font))
            lines_text.append(line)
            cursor += step
    if boxes:
        text_bbox = (
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )
    else:
        text_bbox = (content_left, panel_top + padding, content_left, panel_top)

    # Бренд — правый верхний угол, ПОСЛЕ панели и поверх всего; под логотипом
    # всегда светлая полупрозрачная плашка, чтобы он читался на любом фоне.
    if brand and location_id and brand_box is not None:
        canvas = _draw_brand_plate(canvas, brand_box)
        canvas, _method = paste_brand(canvas, location_id, kind="post")

    directory = Path(output_dir) if output_dir is not None else source_path.parent
    directory.mkdir(parents=True, exist_ok=True)
    target = _next_card_path(source_path, directory)
    canvas.convert("RGB").save(target, format="PNG")
    return SlotsCard(
        path=target,
        width=width,
        height=height,
        text_bbox=text_bbox,
        brand_box=brand_box,
        source=source_path,
        lines=tuple(lines_text),
        panel_box=panel_box,
    )

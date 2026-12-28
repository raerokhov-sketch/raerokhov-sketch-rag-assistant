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
  контакты и часы работы рисует бот отдельным блоком под панелью
  (:func:`card_contact_lines`): адрес, телефон, Telegram, онлайн-запись и
  часы — только из профиля локации, модель их не придумывает.

Исходный файл не изменяется, рядом сохраняется ``<имя>-slots-vN.png``.
"""

from __future__ import annotations

import re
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
# Блок контактов под панелью (запуск 12Г): адрес, телефон, Telegram, запись и
# часы работы из профиля локации. Кегль мельче строк слотов, тот же «матовый
# стакан», что и у панели, — контакты читаются на любом фоне.
CARD_CONTACT_RATIO = 0.028
CARD_CONTACT_MIN_FONT = 22
CARD_CONTACT_GAP_RATIO = 0.012
CONTACT_BOX_ALPHA = 165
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
    contacts_box: tuple[int, int, int, int] | None = None
    contact_lines: tuple[str, ...] = ()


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


def card_lines(sections, *, title: str = SLOTS_CARD_TITLE) -> tuple[str, ...]:
    """Строки карточки в порядке вывода: заголовок, даты, должности, мастера.

    Один и тот же список идёт и в Pillow-панель, и в промпт AI-карточки, и в
    проверку цифр — поэтому текст карточки не может разойтись между режимами
    (запуск 12В).
    """
    header = " ".join(str(title or "").split())
    entries = [text for _kind, text in _card_entries(sections)]
    return tuple([header, *entries]) if header else tuple(entries)


@dataclass(frozen=True)
class SlotsExpectation:
    """Ожидаемое содержимое карточки: строки, имена мастеров и времена начала."""

    lines: tuple[str, ...]
    names: tuple[str, ...]
    times: tuple[str, ...]


def slots_expectation(
    sections, *, title: str = SLOTS_CARD_TITLE
) -> SlotsExpectation:
    """Ожидаемые строки, имена и времена карточки из данных слотов."""
    from . import free_slots_display as display

    names: list[str] = []
    times: list[str] = []
    for section in sections:
        for group in section.groups:
            for master in group.masters:
                name = " ".join(str(master.name or "").split())
                if name and name not in names:
                    names.append(name)
                for value in master.starts:
                    clock = display.clock_text(value)
                    if clock not in times:
                        times.append(clock)
    return SlotsExpectation(
        lines=card_lines(sections, title=title),
        names=tuple(names),
        times=tuple(times),
    )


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


def card_contact_lines(contacts, *, hours: str = "") -> tuple[str, ...]:
    """Строки контактов для карточки: адрес, телефон, Telegram, запись, часы.

    Значения приходят только из профиля локации (``content.contacts``): модель
    контакты не рисует, их добавляет бот — тем же способом, что и панель слотов.
    """
    lines: list[str] = []

    def _value(source: object, name: str) -> str:
        return " ".join(str(getattr(source, name, "") or "").split())

    if contacts is not None:
        address = _value(contacts, "address")
        if address:
            lines.append(f"Адрес: {address}")
        phone = _value(contacts, "phone")
        if phone:
            lines.append(f"Телефон: {phone}")
        telegram = _value(contacts, "telegram")
        if telegram:
            lines.append(f"Telegram: {telegram}")
        booking = _value(contacts, "booking_url")
        if booking:
            lines.append(f"Онлайн-запись: {booking}")
    hours_text = " ".join(str(hours or "").split())
    if hours_text:
        lines.append(f"Часы работы: {hours_text}")
    return tuple(lines)


def _contacts_plan(draw, lines, regular: Path, width: int, content_width: int):
    """Раскладка блока контактов: шрифт, перенесённые строки, шаг и высота."""
    texts = [str(line).strip() for line in (lines or ()) if str(line).strip()]
    if not texts:
        return None, [], 0, 0
    size = max(CARD_CONTACT_MIN_FONT, int(width * CARD_CONTACT_RATIO))
    font = _font(regular, size)
    wrapped: list[str] = []
    for text in texts:
        wrapped.extend(_wrap(draw, text, font, content_width))
    step = int(size * (1 + CARD_LINE_GAP_RATIO))
    padding = max(12, int(width * PANEL_PADDING_RATIO))
    return font, wrapped, step, step * len(wrapped) + 2 * padding


def _content_width(width: int) -> int:
    """Ширина строки в панели: поля 6% по бокам минус отступы панели."""
    side = max(12, int(width * CARD_SIDE_MARGIN_RATIO))
    padding = max(12, int(width * PANEL_PADDING_RATIO))
    return max(1, (width - side - padding) - (side + padding))


def _size_tuple(size) -> tuple[int, int]:
    """Размер картинки из строки ``"1024x1536"`` или пары чисел."""
    if isinstance(size, str):
        parts = [
            part for part in re.split(r"[^0-9]+", size.lower()) if part
        ]
        if len(parts) >= 2:
            return int(parts[0]), int(parts[1])
        raise ValueError(f"Не удалось разобрать размер картинки: {size!r}")
    width, height = size
    return int(width), int(height)


def contacts_zone(size, lines) -> tuple[int, int] | None:
    """Полоса карточки под блок контактов: ``(верх, низ)`` или ``None``.

    Один и тот же расчёт идёт и в отрисовку блока (Pillow), и в промпт
    AI-карточки: модель получает ровно ту пустую зону, которую бот потом
    закрашивает контактами, поэтому текст модели и контакты не пересекаются.
    """
    from PIL import Image, ImageDraw

    from .story import FONT_REGULAR

    width, height = _size_tuple(size)
    texts = [str(line).strip() for line in (lines or ()) if str(line).strip()]
    if not texts:
        return None
    draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    _font_obj, wrapped, _step, box_height = _contacts_plan(
        draw, texts, Path(FONT_REGULAR), width, _content_width(width)
    )
    if not wrapped or box_height <= 0:
        return None
    bottom = height - max(12, int(height * CARD_BOTTOM_MARGIN_RATIO))
    gap = max(8, int(height * CARD_CONTACT_GAP_RATIO))
    top = max(0, bottom - box_height - gap)
    return top, bottom


def contacts_zone_percent(size, lines, *, default: int = 0) -> int:
    """Доля высоты карточки под блок контактов (для пустой зоны в промпте)."""
    zone = contacts_zone(size, lines)
    if zone is None:
        return default
    height = _size_tuple(size)[1]
    if height <= 0:
        return default
    return max(0, min(100, round(100 * (height - zone[0]) / height)))


def _draw_contacts_box(canvas, lines, *, bottom: int, top_limit: int = 0):
    """Рисует блок контактов «матовым стеклом» у нижнего края карточки."""
    from PIL import Image, ImageDraw, ImageFilter

    from .story import FONT_REGULAR

    width, height = canvas.size
    side = max(12, int(width * CARD_SIDE_MARGIN_RATIO))
    padding = max(12, int(width * PANEL_PADDING_RATIO))
    radius = max(10, int(width * PANEL_RADIUS_RATIO))
    blur = max(2, int(width * PANEL_BLUR_RATIO))
    left, right = side, width - side
    content_left = left + padding
    content_width = _content_width(width)
    draw = ImageDraw.Draw(canvas, "RGBA")
    font, wrapped, step, box_height = _contacts_plan(
        draw, lines, Path(FONT_REGULAR), width, content_width
    )
    if not wrapped or box_height <= 0:
        return canvas, None
    top = max(int(top_limit), bottom - box_height)
    box = (left, top, right, min(bottom, top + box_height))
    base = canvas.copy()
    mask = Image.new("L", (box[2] - box[0], box[3] - box[1]), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, mask.width - 1, mask.height - 1), radius=radius, fill=255
    )
    region = base.crop(box).filter(ImageFilter.GaussianBlur(blur))
    canvas.paste(region, (box[0], box[1]), mask)
    veil = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(veil).rounded_rectangle(
        [box[0], box[1], box[2] - 1, box[3] - 1],
        radius=radius,
        fill=(0, 0, 0, CONTACT_BOX_ALPHA),
    )
    canvas = Image.alpha_composite(canvas, veil)
    draw = ImageDraw.Draw(canvas, "RGBA")
    cursor = box[1] + padding
    for line in wrapped:
        if cursor + step > box[3] + 1:
            break
        draw.text((content_left, cursor), line, font=font, fill=TEXT_COLOR)
        cursor += step
    return canvas, box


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
    plate: bool | None = None,
    contacts_lines=(),
    output_dir: Path | str | None = None,
) -> SlotsCard:
    """Рисует карточку окошек на копии ``source`` и возвращает её описание.

    ``plate=False``/``brand=False`` позволяют наложить только плашку под уже
    нарисованным логотипом (режим plain: фон брендирует ``plain_visual``).
    ``contacts_lines`` — готовые строки контактов из профиля локации
    (:func:`card_contact_lines`): блок рисуется под панелью слотов.
    """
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
    # Контакты занимают нижнюю полосу: панель слотов строится выше неё.
    # Полоса считается одной функцией для отрисовки и для промпта AI-карточки.
    zone = contacts_zone((width, height), contacts_lines)
    if zone is not None:
        bottom_limit = max(min_top + 1, zone[0])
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

    # Блок контактов — под панелью слотов, тоже «матовым стеклом».
    contacts_box: tuple[int, int, int, int] | None = None
    if zone is not None:
        canvas, contacts_box = _draw_contacts_box(
            canvas,
            contacts_lines,
            bottom=zone[1],
            top_limit=zone[0],
        )

    # Бренд — правый верхний угол, ПОСЛЕ панели и поверх всего; под логотипом
    # всегда светлая полупрозрачная плашка, чтобы он читался на любом фоне.
    draw_plate = bool(brand if plate is None else plate)
    if draw_plate and location_id and brand_box is not None:
        canvas = _draw_brand_plate(canvas, brand_box)
    if brand and location_id and brand_box is not None:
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
        contacts_box=contacts_box,
        contact_lines=tuple(
            str(line).strip() for line in (contacts_lines or ()) if str(line).strip()
        ),
    )


def brand_slots_card(
    source: Path | str,
    location_id: str,
    *,
    output_dir: Path | str | None = None,
    contacts_lines=(),
) -> tuple[Path, str]:
    """Плашка бренда, логотип и контакты на готовой AI-карточке: ``(путь, способ)``.

    Панель со временами на AI-карточку НЕ накладывается (список уже нарисован
    моделью), поэтому здесь только бренд — правый верхний угол с светлой
    полупрозрачной плашкой, как в 10–10е, — и блок контактов из профиля локации
    у нижнего края (:func:`card_contact_lines`).
    """
    from PIL import Image

    source_path = Path(source)
    with Image.open(source_path) as opened:
        canvas = opened.convert("RGBA")
    width, height = canvas.size
    brand_box = post_brand_box(width, height, location_id) if location_id else None
    method = ""
    if brand_box is not None:
        canvas = _draw_brand_plate(canvas, brand_box)
        canvas, method = paste_brand(canvas, location_id, kind="post")
    # Блок контактов — в той же полосе, что резервирует промпт AI-карточки.
    zone = contacts_zone((width, height), contacts_lines)
    if zone is not None:
        canvas, _contacts_box = _draw_contacts_box(
            canvas,
            contacts_lines,
            bottom=zone[1],
            top_limit=zone[0],
        )
    directory = Path(output_dir) if output_dir is not None else source_path.parent
    directory.mkdir(parents=True, exist_ok=True)
    target = _next_card_path(source_path, directory)
    canvas.convert("RGB").save(target, format="PNG")
    return target, method


def render_plain_slots_card(
    sections,
    *,
    title: str = SLOTS_CARD_TITLE,
    location_id: str = "",
    name: str = "",
    contacts_lines=(),
    output_dir: Path | str | None = None,
    size: tuple[int, int] | None = None,
) -> SlotsCard:
    """Карточка окошек целиком на фирменном фоне Pillow — без обращения к модели.

    Фон рисует ``plain_visual`` (градиент бренда и логотип), текст — эта же
    функция ``render_slots_card``; под логотип добавляется светлая плашка, второй
    логотип не накладывается.
    """
    from .plain_visual import PLAIN_SIZE, render_plain_background

    target_size = size or PLAIN_SIZE
    directory = Path(output_dir) if output_dir is not None else None
    background = render_plain_background(
        location_id,
        name=name or "slots",
        output_dir=directory,
        size=target_size,
    )
    return render_slots_card(
        background,
        sections,
        title=title,
        location_id=location_id,
        brand=False,
        plate=True,
        contacts_lines=contacts_lines,
        output_dir=directory,
    )

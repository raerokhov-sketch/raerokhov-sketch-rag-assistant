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
  часы — только из профиля локации, модель их не придумывает;
* под блоком контактов — строки «Свободные окна сформированы на ЧЧ:ММ МСК» и
  «Актуальность уточняйте у администратора» (:func:`freshness_note_lines`);
* телефон, Telegram и онлайн-запись получают активные области сторис
  (``SlotsCard.link_areas``, доли 0..1): картинка не кликается, области нужны
  для стикеров «Ссылка» и будущей автопубликации.

Исходный файл не изменяется, рядом сохраняется ``<имя>-slots-vN.png``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

from .branding import paste_brand, post_brand_box
from .story_links import contact_line_kind, link_areas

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
# Строки под блоком контактов (запуск 14): «Свободные окна сформированы на
# ЧЧ:ММ МСК» и «Актуальность уточняйте у администратора». Мелкий, но читаемый
# шрифт; контраст белого текста на вуали ``CONTACT_BOX_ALPHA`` выше AA.
CARD_NOTE_RATIO = 0.026
CARD_NOTE_MIN_FONT = 24
CARD_NOTE_GAP_RATIO = 0.008
SLOTS_FRESHNESS_TEMPLATE = "Свободные окна сформированы на {time} МСК"
SLOTS_RELEVANCE_LINE = "Актуальность уточняйте у администратора"
# Запас активной области вокруг строки и минимальный зазор между областями
# (доли шага строки): области не должны пересекаться между собой.
CONTACT_AREA_PAD_RATIO = 0.05
CONTACT_AREA_MIN_PAD = 2
CONTACT_AREA_SIDE_PAD_RATIO = 0.006
CONTACT_AREA_SIDE_MIN_PAD = 4
# Лёгкая светлая полупрозрачная плашка под логотипом (запуск 12А): рисуется на
# любом фоне, чтобы бренд читался на светлом интерьере и на тёмной текстуре.
BRAND_PLATE_ALPHA = 170
BRAND_PLATE_PAD_RATIO = 0.01
BRAND_PLATE_MIN_PAD = 6
BRAND_PLATE_RADIUS_RATIO = 0.015


@dataclass(frozen=True)
class SlotsCard:
    """Готовая карточка окошек: путь, границы текста, панели и область бренда.

    ``link_areas`` — активные области сторис (телефон, Telegram, онлайн-запись)
    в долях 0..1 от размера картинки: картинка не кликается, области нужны для
    стикеров «Ссылка» и будущей автопубликации. ``note_lines`` — строки
    актуальности под блоком контактов.
    """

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
    note_lines: tuple[str, ...] = ()
    link_areas: tuple[dict, ...] = ()
    brand_applied: str = ""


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
            empty_note = str(getattr(section, "empty_note", "") or "")
            if empty_note:
                entries.append(("date", section.date_line()))
                entries.append(("line", empty_note))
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
        # День без окон (текст «Свободных окон нет.») не убирается с карточки.
        if updated.has_windows or str(getattr(updated, "empty_note", "") or ""):
            trimmed.append(updated)
    return trimmed


def card_contact_entries(contacts, *, hours: str = "") -> tuple[tuple[str, str], ...]:
    """Строки контактов карточки с видом: ``(kind, текст)``.

    Виды: ``address``, ``phone``, ``telegram``, ``booking`` (онлайн-запись) и
    ``hours``. Значения приходят только из профиля локации
    (``content.contacts``): модель контакты не рисует, их добавляет бот — тем же
    способом, что и панель слотов. Вид нужен, чтобы телефон, Telegram и ссылку
    онлайн-записи можно было сделать активными областями сторис.
    """
    entries: list[tuple[str, str]] = []

    def _value(source: object, name: str) -> str:
        return " ".join(str(getattr(source, name, "") or "").split())

    if contacts is not None:
        address = _value(contacts, "address")
        if address:
            entries.append(("address", f"Адрес: {address}"))
        phone = _value(contacts, "phone")
        if phone:
            entries.append(("phone", f"Телефон: {phone}"))
        telegram = _value(contacts, "telegram")
        if telegram:
            entries.append(("telegram", f"Telegram: {telegram}"))
        booking = _value(contacts, "booking_url")
        if booking:
            entries.append(("booking", f"Онлайн-запись: {booking}"))
    hours_text = " ".join(str(hours or "").split())
    if hours_text:
        entries.append(("hours", f"Часы работы: {hours_text}"))
    return tuple(entries)


def card_contact_lines(contacts, *, hours: str = "") -> tuple[str, ...]:
    """Строки контактов для карточки: адрес, телефон, Telegram, запись, часы.

    Значения приходят только из профиля локации (``content.contacts``): модель
    контакты не рисует, их добавляет бот — тем же способом, что и панель слотов.
    """
    return tuple(text for _kind, text in card_contact_entries(contacts, hours=hours))


@dataclass(frozen=True)
class FooterPlan:
    """Раскладка нижнего блока карточки: контакты и строки актуальности."""

    font: object
    lines: tuple[tuple[str, str], ...]
    step: int
    note_font: object
    note_lines: tuple[str, ...]
    note_step: int
    padding: int
    gap: int
    height: int

    @property
    def note_height(self) -> int:
        """Высота строк актуальности вместе с отступом от контактов."""
        if not self.note_lines:
            return 0
        return self.gap + self.note_step * len(self.note_lines)


def _raw_font(path: Path, size: int):
    """Шрифт точного кегля: строки актуальности мельче контактов и слотов."""
    from PIL import ImageFont

    return ImageFont.truetype(str(path), size=max(8, int(size)))


def freshness_note_lines(
    prepared_at=None, *, reserve_time: bool = False
) -> tuple[str, ...]:
    """Строки под блоком контактов: время подготовки (МСК) и актуальность.

    Время берётся из единой точки времени проекта — тем же значением, что и
    «По данным на ЧЧ:ММ» в тексте поста (``free_slots_schedule.moscow_clock``).
    Если время неизвестно, остаётся только строка актуальности; для расчёта
    зоны карточки место под строку времени резервируется заранее
    (``reserve_time``), чтобы подпись не сдвигала раскладку.
    """
    from .free_slots_schedule import moscow_clock

    clock = moscow_clock(prepared_at)
    if not clock and reserve_time:
        clock = "00:00"
    lines: list[str] = []
    if clock:
        lines.append(SLOTS_FRESHNESS_TEMPLATE.format(time=clock))
    lines.append(SLOTS_RELEVANCE_LINE)
    return tuple(lines)


def card_story_safe_zone(width: int, height: int) -> tuple[int, int, int, int]:
    """Безопасная зона сторис в пикселях карточки: ``(left, top, right, bottom)``.

    Карточка окошек — вертикаль 2:3, которая публикуется как сторис 9:16.
    Зона считается по полям сторис (``story.SAFE_MARGIN_TOP`` /
    ``SAFE_MARGIN_BOTTOM`` / ``SIDE_MARGIN``) при вписывании без обрезки:
    в этой полосе строки карточки не перекрываются интерфейсом Telegram.
    """
    from .story import (
        SAFE_MARGIN_BOTTOM,
        SAFE_MARGIN_TOP,
        SIDE_MARGIN,
        STORY_HEIGHT,
        STORY_WIDTH,
    )

    width = max(1, int(width))
    height = max(1, int(height))
    scale = min(STORY_WIDTH / width, STORY_HEIGHT / height)
    offset_y = (STORY_HEIGHT - height * scale) / 2
    left = SIDE_MARGIN / scale if scale > 0 else 0
    right = width - left
    top = (SAFE_MARGIN_TOP - offset_y) / scale if scale > 0 else 0
    bottom = (STORY_HEIGHT - SAFE_MARGIN_BOTTOM - offset_y) / scale if scale > 0 else height
    return (
        int(round(left)),
        int(round(max(0, top))),
        int(round(min(width, right))),
        int(round(min(height, max(0, bottom)))),
    )


def card_story_safe_zone_ratios(
    width: int, height: int
) -> tuple[float, float, float, float]:
    """Та же безопасная зона в долях 0..1: ``(left, top, right, bottom)``."""
    left, top, right, bottom = card_story_safe_zone(width, height)
    return (left / width, top / height, right / width, bottom / height)


def _footer_plan(
    draw, lines, note_lines, regular: Path, width: int, content_width: int
) -> FooterPlan | None:
    """Раскладка нижнего блока: контакты с видами строк и строки актуальности."""
    texts = [(contact_line_kind(line), str(line).strip()) for line in (lines or ())]
    texts = [(kind, text) for kind, text in texts if text]
    if not texts:
        return None
    size = max(CARD_CONTACT_MIN_FONT, int(width * CARD_CONTACT_RATIO))
    font = _font(regular, size)
    row_size = max(CARD_MIN_FONT, int(size))
    wrapped: list[tuple[str, str]] = []
    for kind, text in texts:
        wrapped.extend((kind, part) for part in _wrap(draw, text, font, content_width))
    step = int(row_size * (1 + CARD_LINE_GAP_RATIO))
    notes = tuple(str(text).strip() for text in (note_lines or ()) if str(text).strip())
    note_font = _raw_font(regular, max(CARD_NOTE_MIN_FONT, int(width * CARD_NOTE_RATIO)))
    note_step = int(note_font.size * (1 + CARD_LINE_GAP_RATIO))
    note_wrapped: list[str] = []
    for text in notes:
        note_wrapped.extend(_wrap(draw, text, note_font, content_width))
    padding = max(12, int(width * PANEL_PADDING_RATIO))
    gap = max(6, int(width * CARD_NOTE_GAP_RATIO))
    height = 2 * padding + step * len(wrapped)
    if note_wrapped:
        height += gap + note_step * len(note_wrapped)
    return FooterPlan(
        font=font,
        lines=tuple(wrapped),
        step=step,
        note_font=note_font,
        note_lines=tuple(note_wrapped),
        note_step=note_step,
        padding=padding,
        gap=gap,
        height=height,
    )


def _contacts_plan(draw, lines, regular: Path, width: int, content_width: int):
    """Раскладка блока контактов без строк актуальности: прежний формат."""
    plan = _footer_plan(draw, lines, (), regular, width, content_width)
    if plan is None:
        return None, [], 0, 0
    return plan.font, [text for _kind, text in plan.lines], plan.step, plan.height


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
    """Полоса карточки под блок контактов и строки актуальности: ``(верх, низ)``.

    Один и тот же расчёт идёт и в отрисовку блока (Pillow), и в промпт
    AI-карточки: модель получает ровно ту пустую зону, которую бот потом
    закрашивает контактами, поэтому текст модели и контакты не пересекаются.
    Место под строку времени резервируется по худшему случаю (время известно):
    фактическая подпись может быть короче, но не длиннее.

    ``None`` — контактов нет: блок и строки актуальности не рисуются.
    """
    from PIL import Image, ImageDraw

    from .story import FONT_REGULAR

    width, height = _size_tuple(size)
    texts = [str(line).strip() for line in (lines or ()) if str(line).strip()]
    if not texts:
        return None
    draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    plan = _footer_plan(
        draw,
        texts,
        freshness_note_lines(None, reserve_time=True),
        Path(FONT_REGULAR),
        width,
        _content_width(width),
    )
    if plan is None or plan.height <= 0:
        return None
    bottom = height - max(12, int(height * CARD_BOTTOM_MARGIN_RATIO))
    gap = max(8, int(height * CARD_CONTACT_GAP_RATIO))
    top = max(0, bottom - plan.height - gap)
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


def _draw_contacts_box(
    canvas,
    lines,
    *,
    bottom: int,
    top_limit: int = 0,
    note_lines=(),
    story_links=None,
):
    """Рисует контакты и строки актуальности «матовым стеклом» у нижнего края.

    Возвращает ``(canvas, box, boxes)``: ``boxes`` — прямоугольники активных
    строк сторис в пикселях карточки (``kind, left, top, right, bottom``) для
    строк, у которых есть ссылка в ``story_links``. Телефон, Telegram и
    онлайн-запись становятся активными только наличием ссылки: сама картинка
    не кликается.
    """
    from PIL import Image, ImageDraw, ImageFilter

    from .story import FONT_REGULAR

    width, height = canvas.size
    side = max(12, int(width * CARD_SIDE_MARGIN_RATIO))
    radius = max(10, int(width * PANEL_RADIUS_RATIO))
    blur = max(2, int(width * PANEL_BLUR_RATIO))
    left, right = side, width - side
    content_left = left + max(12, int(width * PANEL_PADDING_RATIO))
    content_width = _content_width(width)
    draw = ImageDraw.Draw(canvas, "RGBA")
    plan = _footer_plan(
        draw,
        lines,
        note_lines,
        Path(FONT_REGULAR),
        width,
        content_width,
    )
    if plan is None or plan.height <= 0:
        return canvas, None, ()
    padding = plan.padding
    top = max(int(top_limit), bottom - plan.height)
    box = (left, top, right, min(bottom, top + plan.height))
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
    # Прямоугольники активных строк: собираем по видам, чтобы объединить
    # перенесённые строки одного вида и не пересечь соседние области.
    found: dict[str, list[tuple[int, int, int, int]]] = {}
    cursor = box[1] + padding
    for kind, text in plan.lines:
        if cursor + plan.step > box[3] + 1:
            break
        draw.text((content_left, cursor), text, font=plan.font, fill=TEXT_COLOR)
        if kind:
            found.setdefault(kind, []).append(
                draw.textbbox((content_left, cursor), text, font=plan.font)
            )
        cursor += plan.step
    if plan.note_lines:
        cursor += plan.gap
        for text in plan.note_lines:
            if cursor + plan.note_step > box[3] + 1:
                break
            draw.text((content_left, cursor), text, font=plan.note_font, fill=TEXT_COLOR)
            cursor += plan.note_step
    boxes: list[tuple[str, float, float, float, float]] = []
    wanted = {str(key) for key in (story_links or {})}
    area_gap = max(CONTACT_AREA_MIN_PAD, int(plan.step * CONTACT_AREA_PAD_RATIO))
    side_pad = max(CONTACT_AREA_SIDE_MIN_PAD, int(width * CONTACT_AREA_SIDE_PAD_RATIO))
    for kind in ("phone", "telegram", "booking"):
        if kind not in wanted:
            continue
        rects = found.get(kind) or []
        if not rects:
            continue
        x0 = min(rect[0] for rect in rects) - side_pad
        x1 = max(rect[2] for rect in rects) + side_pad
        y0 = min(rect[1] for rect in rects) - area_gap / 2
        y1 = max(rect[3] for rect in rects) + area_gap / 2
        x0 = max(0.0, min(float(width), x0))
        x1 = max(0.0, min(float(width), x1))
        y0 = max(0.0, min(float(height), y0))
        y1 = max(0.0, min(float(height), y1))
        if x1 <= x0 or y1 <= y0:
            continue
        # Область покрывает строку с небольшим запасом по высоте, но соседние
        # области не накладываются друг на друга (запас меньше шага строки).
        boxes.append((kind, x0 / width, y0 / height, (x1 - x0) / width, (y1 - y0) / height))
    return canvas, box, tuple(boxes)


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
    story_links=None,
    prepared_at=None,
) -> SlotsCard:
    """Рисует карточку окошек на копии ``source`` и возвращает её описание.

    ``plate=False``/``brand=False`` позволяют наложить только плашку под уже
    нарисованным логотипом (режим plain: фон брендирует ``plain_visual``).
    ``contacts_lines`` — готовые строки контактов из профиля локации
    (:func:`card_contact_lines`): блок рисуется под панелью слотов, под ним —
    строки актуальности. ``story_links`` — ``{kind: url}`` для активных областей
    сторис (телефон, Telegram, онлайн-запись): области сохраняются в
    ``SlotsCard.link_areas``, сама картинка не кликается. ``prepared_at`` —
    момент подготовки материала для строки «Свободные окна сформированы на …».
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

    # Блок контактов и строки актуальности — под панелью слотов, «матовым
    # стеклом»; телефон, Telegram и онлайн-запись получают активные области.
    contacts_box: tuple[int, int, int, int] | None = None
    note_lines: tuple[str, ...] = ()
    areas: tuple[dict, ...] = ()
    if zone is not None:
        note_lines = freshness_note_lines(prepared_at)
        canvas, contacts_box, raw_boxes = _draw_contacts_box(
            canvas,
            contacts_lines,
            bottom=zone[1],
            top_limit=zone[0],
            note_lines=note_lines,
            story_links=story_links,
        )
        areas = link_areas(story_links or {}, raw_boxes)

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
        note_lines=note_lines,
        link_areas=areas,
    )


def render_branded_slots_card(
    source: Path | str,
    location_id: str,
    *,
    output_dir: Path | str | None = None,
    contacts_lines=(),
    story_links=None,
    prepared_at=None,
) -> SlotsCard:
    """Бренд, контакты и активные области на готовой AI-карточке.

    Панель со временами на AI-карточку НЕ накладывается (список уже нарисован
    моделью), поэтому здесь только бренд — правый верхний угол со светлой
    полупрозрачной плашкой, — блок контактов из профиля локации у нижнего края
    (:func:`card_contact_lines`) и строки актуальности под ним. Возвращает
    описание карточки, включая ``link_areas`` для сторис.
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
    contacts_box: tuple[int, int, int, int] | None = None
    note_lines: tuple[str, ...] = ()
    areas: tuple[dict, ...] = ()
    if zone is not None:
        note_lines = freshness_note_lines(prepared_at)
        canvas, contacts_box, raw_boxes = _draw_contacts_box(
            canvas,
            contacts_lines,
            bottom=zone[1],
            top_limit=zone[0],
            note_lines=note_lines,
            story_links=story_links,
        )
        areas = link_areas(story_links or {}, raw_boxes)
    directory = Path(output_dir) if output_dir is not None else source_path.parent
    directory.mkdir(parents=True, exist_ok=True)
    target = _next_card_path(source_path, directory)
    canvas.convert("RGB").save(target, format="PNG")
    return SlotsCard(
        path=target,
        width=width,
        height=height,
        text_bbox=(0, 0, 0, 0),
        brand_box=brand_box,
        source=source_path,
        lines=(),
        panel_box=None,
        contacts_box=contacts_box,
        contact_lines=tuple(
            str(line).strip() for line in (contacts_lines or ()) if str(line).strip()
        ),
        note_lines=note_lines,
        link_areas=areas,
        brand_applied=method,
    )


def brand_slots_card(
    source: Path | str,
    location_id: str,
    *,
    output_dir: Path | str | None = None,
    contacts_lines=(),
    story_links=None,
    prepared_at=None,
) -> tuple[Path, str]:
    """Плашка бренда, логотип и контакты на готовой AI-карточке: ``(путь, способ)``.

    Тонкая обёртка над :func:`render_branded_slots_card` для прежних вызовов;
    активные области сторис доступны через полное описание карточки.
    """
    card = render_branded_slots_card(
        source,
        location_id,
        output_dir=output_dir,
        contacts_lines=contacts_lines,
        story_links=story_links,
        prepared_at=prepared_at,
    )
    return card.path, card.brand_applied


def render_plain_slots_card(
    sections,
    *,
    title: str = SLOTS_CARD_TITLE,
    location_id: str = "",
    name: str = "",
    contacts_lines=(),
    output_dir: Path | str | None = None,
    size: tuple[int, int] | None = None,
    story_links=None,
    prepared_at=None,
) -> SlotsCard:
    """Карточка окошек целиком на фирменном фоне Pillow — без обращения к модели.

    Фон рисует ``plain_visual`` (градиент бренда и логотип), текст — эта же
    функция ``render_slots_card``; под логотип добавляется светлая плашка, второй
    логотип не накладывается. ``story_links`` и ``prepared_at`` те же, что у
    ``render_slots_card``: активные области сторис и строка времени подготовки.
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
        story_links=story_links,
        prepared_at=prepared_at,
    )

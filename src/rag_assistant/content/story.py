"""Формат сторис: лимиты текста, генерация полей и наложение текста на картинку.

Сторис не публикуется ботом: пользователь получает готовую картинку 1080×1920
с подписью-``caption`` и отдельным сообщением поля ``title``/``offer``/``cta``.
Текст на картинку накладывается кодом (Pillow), а не рисуется моделью.
Шрифты — из репозитория (``assets/fonts``), путь считается от корня проекта.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..config import PROJECT_ROOT
from .json_utils import loads_lenient
from .place_names import canonicalize_place_names
from .safety import (
    DISCLAIMER,
    SAFE_VISUAL_NOTE,
    requires_disclaimer,
    sanitize_text,
)

STORY_FORMAT_POST = "post"
STORY_FORMAT_STORY = "story"
STORY_FORMAT_BOTH = "both"
POST_FORMATS = (STORY_FORMAT_POST, STORY_FORMAT_STORY, STORY_FORMAT_BOTH)
POST_FORMAT_TITLES = {
    STORY_FORMAT_POST: "Пост",
    STORY_FORMAT_STORY: "Сторис",
    STORY_FORMAT_BOTH: "Пост и сторис",
}

# Лимиты сторис — в одном месте (пункт 6.2).
STORY_TITLE_LIMIT = 40
STORY_OFFER_LIMIT = 60
STORY_CTA_LIMIT = 25
STORY_CAPTION_LIMIT = 200
STORY_LIMITS = {
    "title": STORY_TITLE_LIMIT,
    "offer": STORY_OFFER_LIMIT,
    "cta": STORY_CTA_LIMIT,
    "caption": STORY_CAPTION_LIMIT,
}

# Короткий дисклеймер для подписи под сторис (на картинку не выносится).
SHORT_DISCLAIMER = "Есть противопоказания. Консультация обязательна."

STORY_FORBIDDEN_MARKERS = (
    "идеальный цвет",
    "до/после",
    "до и после",
    "до—после",
    "гарантир",
    "гарантия результат",
    "гарантии результат",
    "гарантию результат",
    "гарантией результат",
    "100% результат",
)
STORY_FORBIDDEN_REPORT = (
    "Запрещены «идеальный цвет», гарантии результата и «до/после»."
)

# Картинка сторис и безопасные поля.
STORY_WIDTH = 1080
STORY_HEIGHT = 1920
STORY_SIZE = (STORY_WIDTH, STORY_HEIGHT)
SAFE_MARGIN_TOP = 250
SAFE_MARGIN_BOTTOM = 250
SIDE_MARGIN = 80
STORY_OUTPUT_DIR = PROJECT_ROOT / "output" / "post_images"

# Шрифты лежат в репозитории; путь от корня проекта, не от текущей папки.
FONTS_DIR = PROJECT_ROOT / "assets" / "fonts"
FONT_BOLD = FONTS_DIR / "DejaVuSans-Bold.ttf"
FONT_REGULAR = FONTS_DIR / "DejaVuSans.ttf"
FONT_MISSING_TEXT = (
    "Шрифт для сторис не найден, картинку без текста не отправляю"
)

StoryLLM = Callable[[str, str, float], str]

_STORY_WORD = re.compile(r"сторис|сториз", re.IGNORECASE)
_POST_WORD = re.compile(r"(?<![а-яёa-z])пост", re.IGNORECASE)


class StoryError(RuntimeError):
    """Ошибка подготовки сторис."""


class StoryFontMissingError(StoryError):
    """В репозитории нет кириллического шрифта для текста на картинке."""


def detect_post_format(text: str) -> str:
    """Формат из фразы запроса: «сторис» → story, «пост и сторис» → both."""
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized or not _STORY_WORD.search(normalized):
        return STORY_FORMAT_POST
    if _POST_WORD.search(normalized):
        return STORY_FORMAT_BOTH
    return STORY_FORMAT_STORY


def normalize_post_format(value: object) -> str:
    """Приводит значение формата к post/story/both (неизвестное → post)."""
    text = " ".join(str(value or "").lower().replace("ё", "е").split())
    return text if text in POST_FORMATS else STORY_FORMAT_POST


def shorten_to_limit(text: str, limit: int) -> str:
    """Жёстко сокращает текст по границе слова, без многоточия в середине слова."""
    value = " ".join(str(text or "").split())
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    cut = value[:limit]
    if not value[limit].isspace() and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    cleaned = cut.rstrip(" ,;:—–-").strip()
    if not cleaned:
        cleaned = value[:limit].strip()
    return cleaned


def _drop_forbidden_sentences(text: str) -> str:
    sentences = re.split(r"(?<=[.!?…])\s+", str(text or "").strip())
    kept = [
        sentence
        for sentence in sentences
        if sentence
        and not any(
            marker in sentence.lower() for marker in STORY_FORBIDDEN_MARKERS
        )
    ]
    return " ".join(kept).strip()


def _clean_story_field(
    value: object, *, location_id: str
) -> tuple[str, tuple[str, ...]]:
    """sanitize_text + фильтр запрещённых формулировок + каноническое место.

    Длинный дисклеймер sanitize_text и служебную пометку о визуале убираем:
    для сторис используется короткая фраза только в подписи.
    """
    raw = " ".join(str(value or "").split())
    if not raw:
        return "", ()
    result = sanitize_text(raw, location_id=location_id)
    cleaned = result.text
    for note in (DISCLAIMER, SAFE_VISUAL_NOTE):
        if note in cleaned:
            cleaned = cleaned.replace(note, " ").strip()
    cleaned = _drop_forbidden_sentences(cleaned)
    cleaned, place_fixes = canonicalize_place_names(cleaned, location_id)
    cleaned = " ".join(cleaned.split())
    fixes = (*result.fixes, *place_fixes)
    return cleaned, tuple(fixes)


STORY_SYSTEM_PROMPT = (
    "Ты — контент-ассистент для сторис. Верни только JSON-объект с полями "
    "title, offer, cta, caption. Пиши по-русски, коротко и по делу, "
    "используй только подтверждённые факты из запроса. "
    f"Лимиты: title — до {STORY_TITLE_LIMIT} символов, offer — до "
    f"{STORY_OFFER_LIMIT}, cta — до {STORY_CTA_LIMIT}, caption — до "
    f"{STORY_CAPTION_LIMIT}. {STORY_FORBIDDEN_REPORT} "
    "caption — подпись под картинкой; title, offer, cta попадут на картинку."
)


def build_story_prompt(draft, location_id: str | None = None) -> str:
    """Промпт для текста сторис по черновику поста."""
    title = " ".join(
        str(
            getattr(draft, "title", "") or getattr(draft, "topic", "") or ""
        ).split()
    )
    title, _ = canonicalize_place_names(
        title, location_id or getattr(draft, "location_id", "")
    )
    lines = [
        f"Локация: {title or location_id or getattr(draft, 'location_id', '')}",
        f"Тема: {' '.join(str(getattr(draft, 'topic', '') or '').split())}",
        f"Заголовок поста: "
        f"{' '.join(str(getattr(draft, 'title', '') or '').split())}",
        f"Текст поста: {' '.join(str(getattr(draft, 'text', '') or '').split())}",
    ]
    cta = " ".join(str(getattr(draft, "cta", "") or "").split())
    if cta:
        lines.append(f"CTA поста: {cta}")
    visual = " ".join(
        str(getattr(draft, "visual_description", "") or "").split()
    )
    if visual:
        lines.append(f"Кадр: {visual}")
    lines.append(
        "Верни JSON: "
        '{"title": "...", "offer": "...", "cta": "...", "caption": "..."}'
    )
    lines.append(STORY_FORBIDDEN_REPORT)
    return "\n".join(lines)


def _default_story_llm(system: str, user: str, temperature: float) -> str:
    from ..config import CHAT_MODEL, create_openai_client

    response = create_openai_client().chat.completions.create(
        model=CHAT_MODEL,
        temperature=temperature,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    if not response.choices:
        raise StoryError("Chat API вернул ответ без вариантов.")
    content = response.choices[0].message.content
    if not isinstance(content, str) or not content.strip():
        raise StoryError("Chat API вернул пустой ответ.")
    return content.strip()


def _parse_story_json(raw: str) -> dict:
    text = str(raw or "")
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise StoryError("Модель вернула ответ без JSON для сторис.")
    try:
        data = loads_lenient(text[start : end + 1])
    except Exception as exc:  # noqa: BLE001
        raise StoryError(
            f"Модель вернула некорректный JSON сторис: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise StoryError("Модель вернула JSON сторис не объектом.")
    return data


@dataclass(frozen=True)
class StoryText:
    """Тексты сторис: поля для картинки и подпись под ней."""

    title: str
    offer: str = ""
    cta: str = ""
    caption: str = ""
    disclaimer_added: bool = False
    fixes: tuple[str, ...] = ()


def _story_fields(
    data: dict, draft, location_id: str
) -> tuple[dict[str, str], tuple[str, ...]]:
    fixes: list[str] = []
    values: dict[str, str] = {}
    for key in ("title", "offer", "cta", "caption"):
        cleaned, field_fixes = _clean_story_field(
            data.get(key, ""), location_id=location_id
        )
        if key != "caption" and SHORT_DISCLAIMER in cleaned:
            # Короткий дисклеймер — только в подписи, на картинку не выносим.
            cleaned = " ".join(cleaned.replace(SHORT_DISCLAIMER, " ").split())
        values[key] = cleaned
        fixes.extend(field_fixes)
    if not values["title"]:
        fallback = getattr(draft, "title", "") or getattr(draft, "topic", "")
        cleaned, field_fixes = _clean_story_field(
            fallback, location_id=location_id
        )
        values["title"] = cleaned or "Сторис"
        fixes.extend(field_fixes)
    if not values["cta"]:
        cleaned, field_fixes = _clean_story_field(
            getattr(draft, "cta", ""), location_id=location_id
        )
        values["cta"] = cleaned
        fixes.extend(field_fixes)
    if not values["caption"]:
        cleaned, field_fixes = _clean_story_field(
            getattr(draft, "text", ""), location_id=location_id
        )
        values["caption"] = cleaned
        fixes.extend(field_fixes)
    return values, tuple(fixes)


def _exceeds_limits(values: dict[str, str]) -> bool:
    return any(
        len(str(values.get(key, ""))) > limit
        for key, limit in STORY_LIMITS.items()
    )


def _apply_disclaimer(
    caption: str,
    *,
    draft,
    values: dict[str, str],
) -> tuple[str, bool]:
    """Добавляет короткий дисклеймер в подпись в пределах 200 символов."""
    combined = "\n".join(
        [
            str(getattr(draft, "topic", "") or ""),
            str(getattr(draft, "title", "") or ""),
            str(getattr(draft, "text", "") or ""),
            str(values.get("title", "")),
            str(values.get("offer", "")),
            str(values.get("cta", "")),
            str(caption),
        ]
    )
    if not requires_disclaimer(combined) or SHORT_DISCLAIMER in caption:
        return caption, False
    room = STORY_CAPTION_LIMIT - len(SHORT_DISCLAIMER) - 1
    caption = shorten_to_limit(caption, room) if room > 0 else ""
    caption = (
        f"{caption} {SHORT_DISCLAIMER}".strip() if caption else SHORT_DISCLAIMER
    )
    return shorten_to_limit(caption, STORY_CAPTION_LIMIT), True


def generate_story_text(
    draft,
    *,
    llm: StoryLLM | None = None,
    location_id: str | None = None,
) -> StoryText:
    """Генерирует тексты сторис: JSON модели, лимиты, дисклеймер.

    При превышении лимитов один раз просит модель сократить; затем жёстко
    сокращает по границе слова. Дисклеймер добавляется только в caption.
    """
    code = location_id or str(getattr(draft, "location_id", "") or "")
    system = STORY_SYSTEM_PROMPT
    user = build_story_prompt(draft, code)
    call = llm or _default_story_llm
    raw = call(system, user, 0.7)
    data = _parse_story_json(raw)
    values, fixes = _story_fields(data, draft, code)

    if _exceeds_limits(values):
        retry_user = (
            user
            + "\n\nПоля длиннее лимитов: "
            + ", ".join(
                f"{key} — {len(values[key])} из {limit}"
                for key, limit in STORY_LIMITS.items()
                if len(values[key]) > limit
            )
            + ". Сократи каждое поле до лимита, сохранив смысл и границы слов."
        )
        try:
            retry_raw = call(system, retry_user, 0.7)
            retry_data = _parse_story_json(retry_raw)
            retry_values, retry_fixes = _story_fields(
                retry_data, draft, code
            )
            values = retry_values
            fixes = (*fixes, *retry_fixes)
        except Exception:  # noqa: BLE001 — остаёмся с первым ответом
            pass

    truncated = {
        key: shorten_to_limit(values.get(key, ""), limit)
        for key, limit in STORY_LIMITS.items()
    }
    caption, disclaimer_added = _apply_disclaimer(
        truncated["caption"], draft=draft, values=truncated
    )
    return StoryText(
        title=truncated["title"],
        offer=truncated["offer"],
        cta=truncated["cta"],
        caption=caption,
        disclaimer_added=disclaimer_added,
        fixes=fixes,
    )


@dataclass(frozen=True)
class StoryLine:
    """Строка текста на картинке с позицией и реальными границами."""

    text: str
    x: int
    y: int
    bbox: tuple[int, int, int, int]


@dataclass(frozen=True)
class StoryTextBlock:
    """Блок текста сторис (заголовок, оффер или CTA)."""

    role: str
    font_path: Path
    font_size: int
    lines: tuple[StoryLine, ...]
    bbox: tuple[int, int, int, int]


@dataclass(frozen=True)
class StoryLayout:
    """Раскладка текста сторис в пределах безопасных полей."""

    width: int
    height: int
    safe_top: int
    safe_bottom: int
    blocks: tuple[StoryTextBlock, ...]
    text_bbox: tuple[int, int, int, int]

    @property
    def overlay_text(self) -> str:
        return "\n".join(
            line.text for block in self.blocks for line in block.lines
        )


def missing_story_fonts() -> list[Path]:
    """Список отсутствующих файлов шрифтов из репозитория."""
    return [
        Path(path)
        for path in (FONT_BOLD, FONT_REGULAR)
        if not Path(path).is_file()
    ]


def _require_fonts() -> None:
    if missing_story_fonts():
        raise StoryFontMissingError(FONT_MISSING_TEXT)


def _load_font(path: Path, size: int):
    try:
        from PIL import ImageFont
    except Exception as exc:  # noqa: BLE001
        raise StoryError(
            "Pillow не установлен: картинка сторис недоступна."
        ) from exc
    try:
        return ImageFont.truetype(str(path), size=size)
    except Exception as exc:  # noqa: BLE001
        raise StoryFontMissingError(FONT_MISSING_TEXT) from exc


def _wrap_lines(draw, text: str, font, max_width: int) -> list[str]:
    words = str(text or "").split()
    if not words:
        return []
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = word if not current else f"{current} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
            continue
        if current:
            lines.append(current)
            current = ""
        if draw.textlength(word, font=font) <= max_width:
            current = word
            continue
        piece = ""
        for char in word:
            probe = piece + char
            if not piece or draw.textlength(probe, font=font) <= max_width:
                piece = probe
            else:
                lines.append(piece)
                piece = char
        current = piece
    if current:
        lines.append(current)
    return lines


def _fit_block(
    draw,
    text: str,
    *,
    font_path: Path,
    max_width: int,
    start_size: int,
    min_size: int,
    max_lines: int,
    step: int,
):
    size = start_size
    while size >= min_size:
        font = _load_font(font_path, size)
        lines = _wrap_lines(draw, text, font, max_width)
        if len(lines) <= max_lines:
            return size, lines
        size -= step
    font = _load_font(font_path, min_size)
    lines = _wrap_lines(draw, text, font, max_width)[:max_lines]
    return min_size, lines


def compute_story_layout(
    story: StoryText,
    *,
    width: int = STORY_WIDTH,
    height: int = STORY_HEIGHT,
) -> StoryLayout:
    """Раскладывает title/offer/cta: заголовок максимум в 2 строки."""
    _require_fonts()
    from PIL import Image, ImageDraw

    bold_path = Path(FONT_BOLD)
    regular_path = Path(FONT_REGULAR)
    draw = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    content_width = width - 2 * SIDE_MARGIN
    safe_top = SAFE_MARGIN_TOP
    safe_bottom = height - SAFE_MARGIN_BOTTOM

    specs = (
        ("title", story.title, bold_path, 120, 24, 2, 4),
        ("offer", story.offer, regular_path, 64, 24, 4, 4),
        ("cta", story.cta, regular_path, 52, 24, 2, 2),
    )

    staged = []
    for role, text, font_path, start, minimum, max_lines, step in specs:
        if not str(text or "").strip():
            continue
        size, lines = _fit_block(
            draw,
            text,
            font_path=font_path,
            max_width=content_width,
            start_size=start,
            min_size=minimum,
            max_lines=max_lines,
            step=step,
        )
        if not lines:
            continue
        font = _load_font(font_path, size)
        ascent, descent = font.getmetrics()
        line_step = ascent + descent
        rel_lines = []
        rel_boxes = []
        for index, line in enumerate(lines):
            y = index * line_step
            line_width = draw.textlength(line, font=font)
            x = max(SIDE_MARGIN, int((width - line_width) / 2))
            bbox = draw.textbbox((x, y), line, font=font)
            rel_lines.append((line, x, y, font, bbox))
            rel_boxes.append(bbox)
        rel_top = min(box[1] for box in rel_boxes)
        rel_bottom = max(box[3] for box in rel_boxes)
        staged.append(
            {
                "role": role,
                "font_path": font_path,
                "font_size": size,
                "lines": rel_lines,
                "rel_top": rel_top,
                "height": rel_bottom - rel_top,
            }
        )

    gaps = {"title": 0, "offer": 48, "cta": 56}
    total_height = 0
    for index, item in enumerate(staged):
        if index:
            total_height += gaps.get(item["role"], 48)
        total_height += item["height"]
    available = max(1, safe_bottom - safe_top)
    cursor = safe_top + max(0, (available - total_height) // 2)

    blocks: list[StoryTextBlock] = []
    for index, item in enumerate(staged):
        if index:
            cursor += gaps.get(item["role"], 48)
        shift = cursor - item["rel_top"]
        story_lines: list[StoryLine] = []
        for line_text, x, y, font, bbox in item["lines"]:
            final_y = y + shift
            final_bbox = (
                bbox[0],
                bbox[1] + shift,
                bbox[2],
                bbox[3] + shift,
            )
            story_lines.append(
                StoryLine(text=line_text, x=x, y=final_y, bbox=final_bbox)
            )
        block_bbox = (
            min(line.bbox[0] for line in story_lines),
            min(line.bbox[1] for line in story_lines),
            max(line.bbox[2] for line in story_lines),
            max(line.bbox[3] for line in story_lines),
        )
        blocks.append(
            StoryTextBlock(
                role=item["role"],
                font_path=item["font_path"],
                font_size=item["font_size"],
                lines=tuple(story_lines),
                bbox=block_bbox,
            )
        )
        cursor = block_bbox[3]

    if not blocks:
        empty = (SIDE_MARGIN, safe_top, SIDE_MARGIN, safe_top)
        return StoryLayout(
            width=width,
            height=height,
            safe_top=safe_top,
            safe_bottom=safe_bottom,
            blocks=(),
            text_bbox=empty,
        )
    text_bbox = (
        min(block.bbox[0] for block in blocks),
        min(block.bbox[1] for block in blocks),
        max(block.bbox[2] for block in blocks),
        max(block.bbox[3] for block in blocks),
    )
    return StoryLayout(
        width=width,
        height=height,
        safe_top=safe_top,
        safe_bottom=safe_bottom,
        blocks=tuple(blocks),
        text_bbox=text_bbox,
    )


@dataclass(frozen=True)
class StoryImage:
    """Готовая картинка сторис с наложенным текстом."""

    path: Path
    width: int
    height: int
    background: Path
    layout: StoryLayout

    @property
    def overlay_text(self) -> str:
        return self.layout.overlay_text


def next_story_path(
    publication_id: str, *, images_dir: Path | str | None = None
) -> Path:
    """Следующий свободный путь ``<pub_id>-story-vN.png``."""
    directory = Path(images_dir) if images_dir is not None else STORY_OUTPUT_DIR
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", publication_id or "story")
    variant = 1
    while True:
        candidate = directory / f"{safe}-story-v{variant}.png"
        if not candidate.exists():
            return candidate
        variant += 1


def _fit_background(
    background: Path | str,
    *,
    width: int = STORY_WIDTH,
    height: int = STORY_HEIGHT,
):
    """Приводит фон к 1080×1920 (как crop_to_story, без правки исходника)."""
    from PIL import Image

    with Image.open(Path(background)) as source:
        image = source.convert("RGB")
        if image.size != (width, height):
            ratio = max(width / image.width, height / image.height)
            resized = image.resize(
                (
                    max(1, round(image.width * ratio)),
                    max(1, round(image.height * ratio)),
                )
            )
            left = (resized.width - width) // 2
            top = (resized.height - height) // 2
            image = resized.crop((left, top, left + width, top + height))
        return image.copy()


def render_story_image(
    background: Path | str,
    story: StoryText,
    *,
    output_dir: Path | str | None = None,
    publication_id: str = "",
) -> StoryImage:
    """Накладывает текст на фон (1080×1920) и сохраняет картинку сторис."""
    _require_fonts()
    layout = compute_story_layout(story)
    from PIL import Image, ImageDraw

    canvas = _fit_background(background, width=layout.width, height=layout.height)
    overlay = Image.new("RGBA", (layout.width, layout.height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Полупрозрачная подложка под весь текст в пределах безопасных полей.
    padding = 32
    x0 = max(SIDE_MARGIN // 2, layout.text_bbox[0] - padding)
    y0 = max(layout.safe_top, layout.text_bbox[1] - padding)
    x1 = min(layout.width - SIDE_MARGIN // 2, layout.text_bbox[2] + padding)
    y1 = min(layout.safe_bottom, layout.text_bbox[3] + padding)
    draw.rounded_rectangle(
        [x0, y0, x1, y1], radius=40, fill=(0, 0, 0, 135)
    )

    # CTA — на плашке.
    for block in layout.blocks:
        if block.role != "cta":
            continue
        plate_pad = 22
        draw.rounded_rectangle(
            [
                max(0, block.bbox[0] - plate_pad),
                max(layout.safe_top, block.bbox[1] - plate_pad),
                min(layout.width, block.bbox[2] + plate_pad),
                min(layout.safe_bottom, block.bbox[3] + plate_pad),
            ],
            radius=26,
            fill=(255, 255, 255, 235),
        )

    for block in layout.blocks:
        font = _load_font(Path(block.font_path), block.font_size)
        color = (
            (35, 35, 35, 255)
            if block.role == "cta"
            else (255, 255, 255, 255)
        )
        for line in block.lines:
            draw.text((line.x, line.y), line.text, font=font, fill=color)

    result = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
    target = next_story_path(
        publication_id or "story", images_dir=output_dir
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    result.save(target, format="PNG")
    return StoryImage(
        path=target,
        width=layout.width,
        height=layout.height,
        background=Path(background),
        layout=layout,
    )






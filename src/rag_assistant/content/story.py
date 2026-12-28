"""Формат сторис: лимиты текста, генерация полей и наложение текста на картинку.

Сторис не публикуется ботом: пользователь получает готовую картинку 1080×1920
с подписью-``caption`` и отдельным сообщением поля ``title``/``offer``/``cta``.
Текст на картинку накладывается кодом (Pillow), а не рисуется моделью.
Шрифты — из репозитория (``assets/fonts``), путь считается от корня проекта.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from ..config import PROJECT_ROOT
from .contacts import Contacts, caption_contact_pieces, visible_length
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
# Призыв не обрезается на полуфразе: типовой CTA из листа («Уточните ассортимент
# по телефону» — 32 знака) должен помещаться целиком, иначе на картинке остаётся
# обрыв. Раскладка сторис переносит такой призыв на две строки без предупреждений.
STORY_CTA_LIMIT = 34
STORY_CAPTION_LIMIT = 200
STORY_LIMITS = {
    "title": STORY_TITLE_LIMIT,
    "offer": STORY_OFFER_LIMIT,
    "cta": STORY_CTA_LIMIT,
    "caption": STORY_CAPTION_LIMIT,
}

# Короткий дисклеймер для подписи под сторис (на картинку не выносится).
SHORT_DISCLAIMER = "Есть противопоказания. Консультация обязательна."
MIN_CAPTION_BODY = 20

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
# Зоны раскладки (пункт 5а): центр остаётся чистым, бренд — в верхней зоне.
STORY_BRAND_TOP = SAFE_MARGIN_TOP
STORY_BRAND_BOTTOM = 400
STORY_TITLE_TOP = 420
STORY_TITLE_BOTTOM = 700
STORY_CENTER_TOP = 700
STORY_CENTER_BOTTOM = 1230
STORY_BOTTOM_TOP = 1250
STORY_BOTTOM_BOTTOM = STORY_HEIGHT - SAFE_MARGIN_BOTTOM
STORY_MIN_FONT_SIZE = 36
OFFER_GAP = 48
SCRIM_MIN_ALPHA = 100
SCRIM_MAX_ALPHA = 178  # ~70% — предел скрима на светлом и пёстром фоне
LIGHT_BACKGROUND = 205
LIGHT_BACKGROUND_SPREAD = 28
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
    """Жёстко сокращает текст по границе слова, без обрыва на полуфразе.

    Служебные слова в конце («…ассортимент по», «…записаться в») отбрасываются:
    иначе на картинке сторис остаётся незаконченная фраза.
    """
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
    whole = _drop_dangling_tail(cleaned)
    return whole or cleaned


# Служебные слова, на которых фраза не заканчивается: «Уточните ассортимент по»
# после обрезки читается как обрыв, поэтому хвост из них снимается.
DANGLING_TAIL_WORDS = frozenset(
    {
        "а",
        "без",
        "бы",
        "в",
        "ваш",
        "ваша",
        "ваши",
        "во",
        "вы",
        "для",
        "до",
        "же",
        "за",
        "и",
        "из",
        "или",
        "к",
        "как",
        "ко",
        "который",
        "которая",
        "которые",
        "ли",
        "лучше",
        "между",
        "можно",
        "мы",
        "на",
        "надо",
        "над",
        "нам",
        "нас",
        "не",
        "него",
        "нее",
        "них",
        "но",
        "нужно",
        "о",
        "об",
        "обо",
        "он",
        "она",
        "они",
        "от",
        "перед",
        "по",
        "под",
        "после",
        "при",
        "про",
        "с",
        "свой",
        "своя",
        "свои",
        "со",
        "стоит",
        "так",
        "только",
        "тут",
        "у",
        "вас",
        "вам",
        "через",
        "что",
        "чтобы",
        "эта",
        "эти",
        "это",
        "этот",
        "я",
    }
)


def _drop_dangling_tail(value: str) -> str:
    """Снимает с конца сокращённой фразы служебные слова и висящую пунктуацию."""
    words = str(value or "").split()
    while words:
        bare = words[-1].strip(".,;:!?…—–-").lower().replace("ё", "е")
        if bare not in DANGLING_TAIL_WORDS:
            break
        words.pop()
    return " ".join(words).rstrip(" ,;:—–-")


def shorten_cta(value: str, limit: int = STORY_CTA_LIMIT) -> str:
    """Призыв на картинку: целиком, а если не помещается — законченным куском.

    Сначала берётся первая смысловая часть призыва («Закажите по телефону или в
    магазине» → «Закажите по телефону»), и только если ни одна часть не
    помещается — обычное сокращение по границе слова без висящих предлогов.
    """
    text = " ".join(str(value or "").split())
    if not text or len(text) <= limit:
        return text
    for part in re.split(r"\s*(?:,|;|—|–|\sили\s)\s*", text):
        candidate = _drop_dangling_tail(part.strip())
        if (
            candidate
            and len(candidate) <= limit
            and len(candidate.split()) >= 2
        ):
            return candidate
    return shorten_to_limit(text, limit)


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
    "cta — короткий призыв к действию: законченная фраза из 2–4 слов по смыслу "
    "текста поста (например, «Закажите по телефону», «Запишитесь онлайн»), а не "
    "обрубок и не дословная копия длинной строки «CTA поста». "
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
        # Ориентир по смыслу призыва, а не шаблон для копирования: дословная
        # копия длинной строки обрезается на полуфразе («…ассортимент по»).
        lines.append(
            f"Призыв в посте (по смыслу; для cta сформулируй коротко и целиком): {cta}"
        )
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


def _caption_context(draft, values: dict[str, str]) -> str:
    return "\n".join(
        [
            str(getattr(draft, "topic", "") or ""),
            str(getattr(draft, "title", "") or ""),
            str(getattr(draft, "text", "") or ""),
            str(values.get("title", "")),
            str(values.get("offer", "")),
            str(values.get("cta", "")),
        ]
    )


def _shorten_to_sentences(text: str, limit: int) -> str:
    """Сокращает текст по границам предложений, не оставляя полуфразу.

    Если ни одно целое предложение не помещается — возвращает пустую строку:
    вызывающая сторона подставит короткий вариант (заголовок/оффер).
    """
    value = " ".join(str(text or "").split())
    if limit <= 0 or not value:
        return ""
    if len(value) <= limit:
        return value
    sentences = [part for part in re.split(r"(?<=[.!?…])\s+", value) if part]
    kept = ""
    for sentence in sentences:
        candidate = f"{kept} {sentence}".strip()
        if len(candidate) > limit:
            break
        kept = candidate
    if not kept and sentences and len(sentences[0]) <= limit:
        kept = sentences[0]
    return kept


def _build_caption(
    caption: str,
    *,
    draft,
    values: dict[str, str],
    pieces: tuple[str, ...],
    context: str = "",
) -> tuple[str, bool]:
    """Подпись с приоритетом: дисклеймер → телефон → Telegram → запись.

    Не поместившееся отбрасывается целиком: длина считается по видимому
    тексту, потому что ссылка записи уходит в сущность ``text_link``.
    """
    context_text = (
        _caption_context(draft, values) + "\n" + str(caption or "") + "\n" + context
    )
    needs_disclaimer = (
        requires_disclaimer(context_text) and SHORT_DISCLAIMER not in caption
    )
    selected: list[str] = []
    for piece in pieces:
        trial = [
            *([SHORT_DISCLAIMER] if needs_disclaimer else []),
            *selected,
            piece,
        ]
        if (
            STORY_CAPTION_LIMIT - visible_length("\n".join(trial)) - 1
            < MIN_CAPTION_BODY
        ):
            break
        selected.append(piece)
    tail = ([SHORT_DISCLAIMER] if needs_disclaimer else []) + selected
    if not tail:
        return shorten_to_limit(caption, STORY_CAPTION_LIMIT), False
    room = STORY_CAPTION_LIMIT - visible_length("\n".join(tail)) - 1
    body = _shorten_to_sentences(caption, max(0, room)) if room > 0 else ""
    if not body:
        # Ни одно целое предложение не помещается: берём короткий вариант
        # (оффер/заголовок) вместо обрыва на полуфразе.
        for candidate in (
            str(values.get("offer", "") or ""),
            str(values.get("title", "") or ""),
        ):
            body = _shorten_to_sentences(candidate, max(0, room))
            if body:
                break
    text = "\n".join(part for part in [body, *tail] if part)
    # Остаток места отдаём основному тексту, контакты не режем по живому.
    while body and visible_length(text) > STORY_CAPTION_LIMIT:
        words = body.split()
        body = " ".join(words[:-1]).rstrip(" ,;:—–-") if len(words) > 1 else ""
        text = "\n".join(part for part in [body, *tail] if part)
    return text, needs_disclaimer


def attach_story_contacts(
    story: StoryText,
    contacts: Contacts | None,
    *,
    context: str = "",
) -> StoryText:
    """Возвращает сторис с контактами в подписи (приоритет: телефон и т.д.).

    Нужно для готовых текстов сторис (например, «Свободные окошки»), которые
    собираются до генерации: на картинку контакты не попадают.
    """
    pieces = caption_contact_pieces(contacts)
    if not pieces:
        return story
    values = {"title": story.title, "offer": story.offer, "cta": story.cta}
    caption, disclaimer_added = _build_caption(
        story.caption,
        draft=None,
        values=values,
        pieces=pieces,
        context=context,
    )
    return replace(
        story,
        caption=caption,
        disclaimer_added=story.disclaimer_added or disclaimer_added,
    )


def generate_story_text(
    draft,
    *,
    llm: StoryLLM | None = None,
    location_id: str | None = None,
    contacts: Contacts | None = None,
) -> StoryText:
    """Генерирует тексты сторис: JSON модели, лимиты, дисклеймер, контакты.

    При превышении лимитов один раз просит модель сократить; затем жёстко
    сокращает по границе слова. Дисклеймер и контакты добавляются только в
    caption (на картинку не выносятся).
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
            + ". Сократи каждое поле до лимита, сохранив смысл и границы слов; "
            "cta — законченная короткая фраза (например, «Закажите по телефону»), "
            "без обрыва на предлоге."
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
    # Призыв не обрезаем на полуфразе: если строка не помещается, берём первую
    # законченную часть («Закажите по телефону или в магазине» → «Закажите по
    # телефону»), а не «Уточните ассортимент по».
    truncated["cta"] = shorten_cta(values.get("cta", ""), STORY_CTA_LIMIT)
    pieces = caption_contact_pieces(contacts)
    if pieces:
        caption, disclaimer_added = _build_caption(
            truncated["caption"], draft=draft, values=truncated, pieces=pieces
        )
    else:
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
    warnings: tuple[str, ...] = ()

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


def _lines_bounds(
    draw, lines: list[str], font, line_step: int
) -> tuple[int, int]:
    """Верх и низ блока по реальным bbox строк (с выносными элементами)."""
    tops: list[int] = []
    bottoms: list[int] = []
    for index, line in enumerate(lines):
        bbox = draw.textbbox((0, index * line_step), line, font=font)
        tops.append(bbox[1])
        bottoms.append(bbox[3])
    if not tops:
        return 0, 0
    return min(tops), max(bottoms)


def _shorten_for_zone(
    draw,
    value: str,
    font_path: Path,
    *,
    size: int,
    max_width: int,
    max_lines: int,
    max_height: int,
) -> tuple[str, int, object, list[str], int]:
    """Сокращает текст по границе слова, чтобы он влез в зону при кегле ``size``."""
    words = value.split()
    while words:
        words.pop()
        candidate = (" ".join(words).rstrip(" ,;:—–-") + "…") if words else "…"
        font = _load_font(font_path, size)
        lines = _wrap_lines(draw, candidate, font, max_width)
        ascent, descent = font.getmetrics()
        top, bottom = _lines_bounds(draw, lines, font, ascent + descent)
        if len(lines) <= max_lines and bottom - top <= max_height:
            return candidate, size, font, lines, bottom - top
    # Даже «…» не влезает целиком: оставляем одну строку, обрезанную по ширине.
    font = _load_font(font_path, size)
    kept = ""
    for char in value:
        probe = f"{kept}{char}…"
        if kept and draw.textlength(probe, font=font) > max_width:
            break
        kept += char
    candidate = f"{kept.rstrip(' ,;:—–-')}…" if kept else "…"
    lines = _wrap_lines(draw, candidate, font, max_width)[:1]
    ascent, descent = font.getmetrics()
    top, bottom = _lines_bounds(draw, lines, font, ascent + descent)
    return candidate, size, font, lines, bottom - top


def _fit_zone_block(
    draw,
    role: str,
    text: str,
    font_path: Path,
    *,
    width: int,
    start_size: int,
    min_size: int,
    max_lines: int,
    step: int,
    max_height: int,
    warnings: list[str] | None = None,
) -> dict | None:
    """Подбирает кегль и переносы под зону: не ниже минимума и по высоте.

    Если текст не помещается при минимальном кегле, он сокращается по границе
    слова, а причина попадает в ``warnings`` — текст не теряется молча.
    """
    value = " ".join(str(text or "").split())
    if not value:
        return None
    max_width = width - 2 * SIDE_MARGIN

    def measure(
        candidate: str, size: int
    ) -> tuple[object, list[str], int]:
        font = _load_font(font_path, size)
        lines = _wrap_lines(draw, candidate, font, max_width)
        ascent, descent = font.getmetrics()
        top, bottom = _lines_bounds(draw, lines, font, ascent + descent)
        return font, lines, bottom - top

    size = max(min_size, start_size)
    font, lines, height = measure(value, size)
    while (len(lines) > max_lines or height > max_height) and size > min_size:
        size = max(min_size, size - step)
        font, lines, height = measure(value, size)
    if len(lines) > max_lines or height > max_height:
        value, size, font, lines, height = _shorten_for_zone(
            draw,
            value,
            font_path,
            size=size,
            max_width=max_width,
            max_lines=max_lines,
            max_height=max_height,
        )
        if warnings is not None:
            warnings.append(
                f"Блок «{role}» сокращён: текст не помещается в зону "
                f"при кегле {size}."
            )
    if not lines:
        return None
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
    return {
        "role": role,
        "font_path": font_path,
        "font_size": size,
        "lines": rel_lines,
        "rel_top": rel_top,
        "height": rel_bottom - rel_top,
    }


def _place_staged(item: dict, top: int, width: int) -> StoryTextBlock:
    """Ставит подготовленный блок так, чтобы его верх был на ``top``."""
    shift = top - item["rel_top"]
    story_lines: list[StoryLine] = []
    for line_text, x, y, font, bbox in item["lines"]:
        final_y = y + shift
        final_bbox = (bbox[0], bbox[1] + shift, bbox[2], bbox[3] + shift)
        story_lines.append(
            StoryLine(text=line_text, x=x, y=final_y, bbox=final_bbox)
        )
    block_bbox = (
        min(line.bbox[0] for line in story_lines),
        min(line.bbox[1] for line in story_lines),
        max(line.bbox[2] for line in story_lines),
        max(line.bbox[3] for line in story_lines),
    )
    return StoryTextBlock(
        role=item["role"],
        font_path=item["font_path"],
        font_size=item["font_size"],
        lines=tuple(story_lines),
        bbox=block_bbox,
    )


def compute_story_layout(
    story: StoryText,
    *,
    width: int = STORY_WIDTH,
    height: int = STORY_HEIGHT,
) -> StoryLayout:
    """Раскладывает title/offer/cta по зонам: центр 700–1230 остаётся чистым."""
    _require_fonts()
    from PIL import Image, ImageDraw

    bold_path = Path(FONT_BOLD)
    regular_path = Path(FONT_REGULAR)
    draw = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    content_width = width - 2 * SIDE_MARGIN
    safe_top = SAFE_MARGIN_TOP
    safe_bottom = height - SAFE_MARGIN_BOTTOM
    warnings: list[str] = []

    title_stage = _fit_zone_block(
        draw,
        "title",
        story.title,
        bold_path,
        width=width,
        start_size=120,
        min_size=STORY_MIN_FONT_SIZE,
        max_lines=2,
        step=4,
        max_height=STORY_TITLE_BOTTOM - STORY_TITLE_TOP,
        warnings=warnings,
    )
    bottom_available = STORY_BOTTOM_BOTTOM - STORY_BOTTOM_TOP
    offer_stage = _fit_zone_block(
        draw,
        "offer",
        story.offer,
        regular_path,
        width=width,
        start_size=64,
        min_size=STORY_MIN_FONT_SIZE,
        max_lines=4,
        step=4,
        max_height=max(1, bottom_available - OFFER_GAP - 2 * STORY_MIN_FONT_SIZE),
        warnings=warnings,
    )
    cta_stage = _fit_zone_block(
        draw,
        "cta",
        story.cta,
        regular_path,
        width=width,
        start_size=52,
        min_size=STORY_MIN_FONT_SIZE,
        max_lines=2,
        step=2,
        max_height=max(
            1,
            bottom_available
            - OFFER_GAP
            - (offer_stage["height"] if offer_stage else 0),
        ),
        warnings=warnings,
    )
    staged = [item for item in (title_stage, offer_stage, cta_stage) if item]

    blocks: list[StoryTextBlock] = []
    if title_stage is not None:
        blocks.append(_place_staged(title_stage, STORY_TITLE_TOP, width))
    bottom_items = [item for item in (offer_stage, cta_stage) if item]
    if bottom_items:
        total = sum(item["height"] for item in bottom_items) + OFFER_GAP * (
            len(bottom_items) - 1
        )
        cursor = STORY_BOTTOM_BOTTOM - total
        if cursor < STORY_BOTTOM_TOP:
            # Нижняя зона не резиновая: выше 1250 текст не поднимаем.
            warnings.append(
                "Нижняя зона переполнена: оффер и призыв не помещаются "
                "между 1250 и 1670."
            )
            cursor = STORY_BOTTOM_TOP
        for index, item in enumerate(bottom_items):
            if index:
                cursor += OFFER_GAP
            blocks.append(_place_staged(item, cursor, width))
            cursor += item["height"]

    if not blocks:
        empty = (SIDE_MARGIN, safe_top, SIDE_MARGIN, safe_top)
        return StoryLayout(
            width=width,
            height=height,
            safe_top=safe_top,
            safe_bottom=safe_bottom,
            blocks=(),
            text_bbox=empty,
            warnings=tuple(warnings),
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
        warnings=tuple(warnings),
    )


@dataclass(frozen=True)
class StoryImage:
    """Готовая картинка сторис с наложенным текстом."""

    path: Path
    width: int
    height: int
    background: Path
    layout: StoryLayout
    brand_applied: str = ""

    @property
    def overlay_text(self) -> str:
        return self.layout.overlay_text

    @property
    def warnings(self) -> tuple[str, ...]:
        return self.layout.warnings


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


def _luminance_stats(image, box) -> tuple[float, float]:
    """Средняя яркость и дисперсия фона под текстовым блоком."""
    from PIL import ImageStat

    left = max(0, int(box[0]))
    top = max(0, int(box[1]))
    right = min(image.width, int(box[2]))
    bottom = min(image.height, int(box[3]))
    if right <= left or bottom <= top:
        return 128.0, 0.0
    crop = image.crop((left, top, right, bottom)).convert("L")
    stats = ImageStat.Stat(crop)
    return float(stats.mean[0]), float(stats.stddev[0])


def scrim_alpha_for(mean: float, spread: float) -> int:
    """Сила скрима: светлый и пёстрый фон — сильнее, но не больше 70%."""
    alpha = SCRIM_MIN_ALPHA
    if mean > 120:
        alpha += int(
            (mean - 120) / (255 - 120) * (SCRIM_MAX_ALPHA - SCRIM_MIN_ALPHA)
        )
    if spread > 35:
        alpha += min(24, int((spread - 35) / 2))
    return int(max(SCRIM_MIN_ALPHA, min(SCRIM_MAX_ALPHA, alpha)))


def text_style_for(mean: float, spread: float) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int] | None]:
    """Белый текст с тенью; тёмный — только на очень светлом ровном фоне."""
    if mean >= LIGHT_BACKGROUND and spread <= LIGHT_BACKGROUND_SPREAD:
        return (35, 35, 35, 255), None
    return (255, 255, 255, 255), (0, 0, 0, 200)


def _draw_gradient(draw, *, width: int, top: int, bottom: int, alpha_top: int, alpha_bottom: int) -> None:
    """Вертикальный градиент скрима от alpha_top к alpha_bottom."""
    height = max(0, bottom - top)
    if not height:
        return
    for offset in range(height):
        ratio = offset / height
        alpha = int(alpha_top + (alpha_bottom - alpha_top) * ratio)
        draw.line(
            [(0, top + offset), (width, top + offset)], fill=(0, 0, 0, alpha)
        )


def _draw_scrim(image, layout: StoryLayout, overlay) -> None:
    """Скрим под верхним и нижним блоками; центр (700–1230) не трогаем."""
    from PIL import ImageDraw

    draw = ImageDraw.Draw(overlay)
    top_blocks = [block for block in layout.blocks if block.role == "title"]
    bottom_blocks = [block for block in layout.blocks if block.role != "title"]
    if top_blocks:
        bbox = top_blocks[0].bbox
        mean, spread = _luminance_stats(image, bbox)
        alpha = scrim_alpha_for(mean, spread)
        solid_bottom = min(STORY_TITLE_BOTTOM, bbox[3] + 32)
        # Плавный вход сверху: резкая кромка полосы на y=250 не нужна.
        ramp = max(24, int((solid_bottom - layout.safe_top) * 0.25))
        ramp_top = max(0, layout.safe_top - ramp)
        _draw_gradient(
            draw,
            width=layout.width,
            top=ramp_top,
            bottom=layout.safe_top + ramp,
            alpha_top=0,
            alpha_bottom=alpha,
        )
        draw.rectangle(
            [0, layout.safe_top + ramp, layout.width, solid_bottom],
            fill=(0, 0, 0, alpha),
        )
        _draw_gradient(
            draw,
            width=layout.width,
            top=solid_bottom,
            bottom=STORY_TITLE_BOTTOM,
            alpha_top=alpha,
            alpha_bottom=0,
        )
    if bottom_blocks:
        bbox = (
            min(block.bbox[0] for block in bottom_blocks),
            min(block.bbox[1] for block in bottom_blocks),
            max(block.bbox[2] for block in bottom_blocks),
            max(block.bbox[3] for block in bottom_blocks),
        )
        mean, spread = _luminance_stats(image, bbox)
        alpha = scrim_alpha_for(mean, spread)
        _draw_gradient(
            draw,
            width=layout.width,
            top=STORY_CENTER_BOTTOM,
            bottom=min(STORY_BOTTOM_TOP, max(STORY_CENTER_BOTTOM + 1, bbox[1] - 32)),
            alpha_top=0,
            alpha_bottom=alpha,
        )
        # Плавный выход снизу: резкая кромка полосы на y=1670 не нужна.
        bottom_ramp = max(24, int((layout.safe_bottom - STORY_BOTTOM_TOP) * 0.2))
        solid_end = max(STORY_BOTTOM_TOP + 1, layout.safe_bottom - bottom_ramp)
        draw.rectangle(
            [0, STORY_BOTTOM_TOP, layout.width, solid_end],
            fill=(0, 0, 0, alpha),
        )
        _draw_gradient(
            draw,
            width=layout.width,
            top=solid_end,
            bottom=layout.safe_bottom,
            alpha_top=alpha,
            alpha_bottom=0,
        )


def render_story_image(
    background: Path | str,
    story: StoryText,
    *,
    output_dir: Path | str | None = None,
    publication_id: str = "",
    location_id: str = "",
    brand: bool = True,
) -> StoryImage:
    """Накладывает текст на фон (1080×1920) и сохраняет картинку сторис.

    ``brand=False`` — макет из медиабанка уже брендирован, второй логотип
    не накладывается.
    """
    _require_fonts()
    layout = compute_story_layout(story)
    from PIL import Image, ImageDraw

    canvas = _fit_background(background, width=layout.width, height=layout.height)
    overlay = Image.new("RGBA", (layout.width, layout.height), (0, 0, 0, 0))
    _draw_scrim(canvas, layout, overlay)
    draw = ImageDraw.Draw(overlay)

    for block in layout.blocks:
        font = _load_font(Path(block.font_path), block.font_size)
        mean, spread = _luminance_stats(canvas, block.bbox)
        color, shadow = text_style_for(mean, spread)
        stroke = 2 if color[0] > 200 else 0
        for line in block.lines:
            if shadow:
                draw.text(
                    (line.x + 3, line.y + 3), line.text, font=font, fill=shadow
                )
            draw.text(
                (line.x, line.y),
                line.text,
                font=font,
                fill=color,
                stroke_width=stroke,
                stroke_fill=(0, 0, 0, 120) if stroke else None,
            )

    result = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
    brand_applied = ""
    if location_id and brand:
        from .branding import paste_brand

        result, brand_applied = paste_brand(result, location_id, kind="story")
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
        brand_applied=brand_applied,
    )






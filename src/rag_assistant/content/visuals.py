"""Визуал публикации: шаблон из медиабанка или генерация картинки.

Порядок выбора (по требованию процесса):

1. Сначала ищем шаблон в медиабанке по локации, теме и формату
   (``find_media_template``).
2. Генерация (``generate_image``) — только если шаблона нет и пользователь
   согласился (нажал «Сгенерировать картинку» в боте).

Генерация идёт через существующий OpenAI-совместимый клиент (ProxyAPI /
kosareva.cloud). Модель задаётся ``IMAGE_MODEL`` в ``.env`` (по умолчанию
``gpt-image-2``); модели Flare и Sunburst запрещены, ``n`` всегда 1.
Результат сохраняется в ``output/post_images/<pub_id>-vN.png``.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from pathlib import Path

import requests

from ..config import IMAGE_MODEL, PROJECT_ROOT
from . import alcohol
from .drafts import PostDraft
from .media_bank import (
    DEFAULT_LIMIT,
    MediaResolution,
    MediaResolver,
    load_media_index,
)
from .policies import DEFAULT_POLICY_DIR, niche_for_location
from .safety import FREE_SLOTS_FORMAT

IMAGES_DIR = PROJECT_ROOT / "output" / "post_images"
STORY_CROP_SIZE = (1080, 1920)

FORBIDDEN_MODEL_MARKERS = ("flare", "sunburst")
DEFAULT_IMAGE_SIZE = "1024x1536"
FORMAT_SIZES = {
    "Пост": "1024x1536",
    "Сторис-серия": "1024x1536",
    "Свободные окошки": "1024x1536",
    "Reels": "1024x1536",
    "Карусель": "1024x1024",
}
FORMAT_HINTS = {
    "Пост": "вертикальный пост 4:5",
    "Сторис-серия": "вертикальная история 9:16",
    "Свободные окошки": "вертикальный фон 9:16 для сторис",
    "Reels": "вертикальный кадр 9:16",
    "Карусель": "квадратный кадр 1:1 для карусели",
}
COMMON_CONSTRAINTS = (
    "без лиц и узнаваемых людей",
    "без кадров «до/после»",
    "без цен, скидок и контактных данных",
    "без логотипов сторонних брендов",
    "без текста и водяных знаков на изображении",
)
DRINKS_CONSTRAINTS = (
    "без людей и без сцен распития алкоголя",
)
ALCOHOL_VISUAL_CONSTRAINTS = (
    "без алкоголя",
    "без пивных кранов",
    "без бутылок и кружек с алкоголем",
)
# Фон сторис: свободные зоны сверху и снизу под бренд и текст, центр — объект.
STORY_FRAME_CONSTRAINTS = (
    "спокойные свободные зоны сверху и снизу",
    "главный объект по центру кадра",
    "без текста, логотипов и водяных знаков",
)
STORY_FRAME_FORMATS = frozenset({"Сторис-серия", "Reels"})
# Фон карточки «Свободные окошки» (запуск 12А): панель слотов и логотип
# накладывает бот, поэтому модель генерирует только фон. Жёсткое ограничение
# применяется к любой генерации окошек: первая картинка, «Другая картинка»,
# регенерация.
SLOTS_BG_CONSTRAINTS = (
    "только фон без текста: без букв, цифр, надписей, вывесок, табличек, "
    "досок, карточек, меню, бумаги, экранов, логотипов и водяных знаков",
    "без людей",
)
SLOTS_BG_COMPOSITION = (
    "спокойный интерьер салона или нейтральная текстура и предметы на столе, "
    "мягкий свет, приглушённые тона; свободное место по центру и сверху справа "
    "для панели и логотипа"
)
SLOTS_BG_STYLE = (
    "Стиль: фотореалистично, мягкий свет, приглушённые тона, чистая "
    "композиция; это только фон — панель со временами и логотип добавляет бот, "
    "поэтому на изображении нет надписей и символов."
)
MAX_ESSENCE_CHARS = 500
# AI-карточка «Свободные окошки» (запуск 12В): модель рисует сам список окон по
# дословным строкам данных слотов, бот накладывает только бренд и контакты из
# профиля. Ограничения 12А («только фон без текста») к этой ветви не применяются.
SLOTS_AI_HEADER = "Карточка «Свободные окошки»: вертикальный постер со списком свободных окон."
SLOTS_AI_TEXT_RULES = (
    "Нарисуй на карточке ровно эти строки, дословно и в этом порядке — ничего не меняй:",
    "Цифры, имена, должности и времена не меняй, не добавляй и не придумывай новые:",
    "никаких других цифр, времён и имён, кроме перечисленных строк.",
    "Текст крупный, читаемый, выровнен по центру карточки, высокий контраст с фоном.",
    "Никакого другого текста: без логотипов, телефонов, адресов, ссылок, Telegram, "
    "цен, скидок, акций, водяных знаков, подписей и мелких надписей.",
    "Правый верхний угол (около 25% ширины и 12% высоты) оставь пустым и спокойным "
    "под логотип: без текста и мелких деталей.",
    "Формат вертикальный (9:16).",
    "Декор и украшения — только вокруг карточки, они не перекрывают строки текста.",
)
# Пустая зона внизу, куда бот сам ставит контакты из профиля локации. Доля
# высоты по умолчанию; точное значение приходит из ``slots_card.contacts_zone``,
# чтобы промпт и отрисовка Pillow не расходились.
SLOTS_AI_CONTACTS_ZONE_PERCENT = 18
SLOTS_AI_CONTACTS_ZONE_RULE = (
    "Нижние {percent}% высоты оставь пустыми и спокойными: туда бот добавит блок "
    "контактов после генерации. Не рисуй в этой зоне ничего — ни текста, ни "
    "телефона, адреса, ссылки, Telegram, иконок контактов и мелких деталей."
)
SLOTS_AI_STYLE_TAIL = (
    "Стиль: аккуратная праздничная открытка, спокойный фон, декоративные элементы "
    "вокруг карточки; надписи на карточке остаются ровно теми, что в списке."
)
# Пожелание владельца не должно превращаться в выдуманную акцию или цену:
# такие слова вырезаются из стиля до промпта (данных о скидках на карточке нет).
STYLE_WISH_BLOCKED = (
    "скидк",
    "акци",
    "распродаж",
    "дешев",
    "бесплатн",
    "подарок",
    "подарк",
    "%",
    "цен",
    "алкогол",
    "пив",
    "вин",
    "18+",
)
_STYLE_CLAUSE = re.compile(r"[,.!;]+")
SOURCE_DRIVE = "drive"
SOURCE_GENERATED = "generated"
SOURCE_USER = "user"
SOURCE_BRIEF = "brief"
SOURCE_NONE = "none"
# Фирменный фон вместо генерации (градиент Pillow + логотип бренда).
SOURCE_PLAIN = "plain"


class VisualError(RuntimeError):
    """Ошибка подготовки визуала."""


@dataclass(frozen=True)
class GeneratedImage:
    """Сгенерированное изображение черновика."""

    path: Path
    model: str
    size: str
    prompt: str
    variant: int


def is_forbidden_model(model: str) -> bool:
    """True для моделей Flare и Sunburst: они запрещены для генерации."""
    lowered = str(model or "").lower()
    return any(marker in lowered for marker in FORBIDDEN_MODEL_MARKERS)


def size_for_format(format_name: str) -> str:
    """Размер генерации по формату публикации из Excel/плана."""
    return FORMAT_SIZES.get(" ".join(str(format_name or "").split()), DEFAULT_IMAGE_SIZE)


def format_hint(format_name: str) -> str:
    return FORMAT_HINTS.get(
        " ".join(str(format_name or "").split()), "вертикальный кадр"
    )


def niche_for_draft(draft: PostDraft) -> str:
    """Ниша политики для черновика (beauty / drinks)."""
    try:
        return niche_for_location(draft.location_id, policy_dir=DEFAULT_POLICY_DIR)
    except Exception:
        return ""


def is_story_frame(draft: PostDraft) -> bool:
    """True для форматов, у которых фон используется в сторис."""
    format_name = " ".join(str(draft.format or "").split())
    post_format = " ".join(str(getattr(draft, "post_format", "") or "").lower().split())
    return format_name in STORY_FRAME_FORMATS or post_format in {"story", "both"}


def is_slots_background(draft: PostDraft) -> bool:
    """True для постов «Свободные окошки»: генерируется только фон без текста."""
    return " ".join(str(draft.format or "").split()) == FREE_SLOTS_FORMAT


def build_image_prompt(draft: PostDraft, *, niche: str = "") -> str:
    """Промпт из заголовка, visual_description, сути текста и формата.

    Для «Свободных окошек» промпт описывает только фон: панель со временами и
    логотип накладывает бот, поэтому текст публикации в промпт не попадает, а
    ограничения запрещают любые буквы и цифры на изображении (запуск 12А).
    """
    resolved_niche = niche or niche_for_draft(draft)
    mode = alcohol.policy_mode()
    slots_background = is_slots_background(draft)
    title = " ".join(str(draft.title or draft.topic or "").split())
    topic = " ".join(str(draft.topic or "").split())
    visual = " ".join(str(draft.visual_description or "").split())
    essence = " ".join(str(draft.text or "").split())
    if mode:
        title = alcohol.clean_text(title, mode)[0] or "магазин напитков и закусок"
        topic = alcohol.clean_text(topic, mode)[0]
        visual = alcohol.clean_text(visual, mode)[0]
        essence = alcohol.clean_text(essence, mode)[0]
    format_name = " ".join(str(draft.format or "Пост").split())
    size = size_for_format(format_name)
    constraints = list(COMMON_CONSTRAINTS)
    if resolved_niche == "drinks":
        constraints.extend(DRINKS_CONSTRAINTS)
    if mode:
        constraints.extend(ALCOHOL_VISUAL_CONSTRAINTS)
    if slots_background:
        constraints = list(SLOTS_BG_CONSTRAINTS) + constraints
    if is_story_frame(draft):
        constraints.extend(STORY_FRAME_CONSTRAINTS)
    if slots_background:
        lines = [
            f"Фон для публикации: {title}.",
            f"Формат: {format_name} ({format_hint(format_name)}), размер {size}.",
            f"Композиция: {SLOTS_BG_COMPOSITION}.",
        ]
        if visual:
            lines.append(f"Фон: {visual}")
        lines.append("Ограничения: " + "; ".join(constraints) + ".")
        lines.append(SLOTS_BG_STYLE)
        return "\n".join(lines)
    lines = [
        f"Иллюстрация для публикации: {title}.",
        f"Тема: {topic}." if topic else "Тема: магазин и товары.",
        f"Формат: {format_name} ({format_hint(format_name)}), размер {size}.",
    ]
    if visual:
        lines.append(f"Кадр: {visual}")
    if essence:
        if len(essence) > MAX_ESSENCE_CHARS:
            essence = essence[:MAX_ESSENCE_CHARS].rsplit(" ", 1)[0] + "…"
        lines.append(f"Суть публикации: {essence}")
    lines.append("Ограничения: " + "; ".join(constraints) + ".")
    lines.append(
        "Стиль: фотореалистично, аккуратный свет, естественные цвета, "
        "чистая композиция; то, что описано в публикации, — в центре кадра."
    )
    return "\n".join(lines)


def sanitize_visual_wish(value: str) -> tuple[str, str]:
    """Пожелание по стилю без акций, цен и алкоголя: ``(очищенное, срезанное)``.

    Пожелание «со скидкой 50%» не должно попасть на карточку: данных о скидке
    нет, а выдуманная акция запрещена. Такие куски фразы отбрасываются, остальное
    («новогоднее настроение», «в синих тонах») остаётся стилем оформления.
    """
    text = " ".join(str(value or "").split())
    if not text:
        return "", ""
    kept: list[str] = []
    dropped: list[str] = []
    for clause in _STYLE_CLAUSE.split(text):
        piece = clause.strip()
        if not piece:
            continue
        lowered = piece.lower().replace("ё", "е")
        if any(marker in lowered for marker in STYLE_WISH_BLOCKED):
            dropped.append(piece)
        else:
            kept.append(piece)
    return ", ".join(kept), ", ".join(dropped)


def build_slots_card_prompt(
    draft: PostDraft,
    lines,
    *,
    visual_wish: str = "",
    fix_note: str = "",
    contacts_zone_percent: int = SLOTS_AI_CONTACTS_ZONE_PERCENT,
) -> str:
    """Промпт AI-карточки окошек: дословный список строк и жёсткие ограничения.

    Список приходит из уже утверждённых данных слотов (``slots_card.card_lines``):
    заголовок, даты, должности и строки «Имя: время, время». Пожелание по стилю
    добавляется только как оформление и не может изменить или дополнить текст
    карточки (запуск 12В).

    Контактов (адрес, телефон, Telegram, онлайн-запись, часы) в промпте нет:
    их рисует бот поверх карточки. Модель получает только пустую зону внизу —
    ``contacts_zone_percent`` считает :func:`slots_card.contacts_zone`, то есть
    ровно ту полосу, которую потом закрашивает Pillow.
    """
    format_name = " ".join(str(draft.format or "Пост").split())
    size = size_for_format(format_name)
    ordered = [str(line).strip() for line in (lines or ()) if str(line).strip()]
    prompt_lines = [SLOTS_AI_HEADER]
    prompt_lines.append(
        f"Формат: {format_name} ({format_hint(format_name)}), размер {size}."
    )
    prompt_lines.append(SLOTS_AI_TEXT_RULES[0])
    prompt_lines.extend(f"— {line}" for line in ordered)
    prompt_lines.extend(SLOTS_AI_TEXT_RULES[1:])
    zone_percent = max(0, min(60, int(contacts_zone_percent)))
    if zone_percent > 0:
        prompt_lines.append(
            SLOTS_AI_CONTACTS_ZONE_RULE.format(percent=zone_percent)
        )
    wish, dropped = sanitize_visual_wish(visual_wish)
    if wish:
        prompt_lines.append(
            "Пожелание по оформлению (только цвета, украшения, настроение и декор "
            f"вокруг карточки; текст карточки не меняется): {wish}."
        )
    if dropped:
        prompt_lines.append(
            "Слова о ценах, скидках, акциях и алкоголе не рисуй: таких данных нет."
        )
    if fix_note:
        prompt_lines.append(
            f"Исправь: ошибки в цифрах/именах: {fix_note}. Строки текста при этом "
            "остаются ровно теми же, что в списке."
        )
    prompt_lines.append(SLOTS_AI_STYLE_TAIL)
    return "\n".join(prompt_lines)


def generate_slots_card_image(
    draft: PostDraft,
    *,
    lines,
    visual_wish: str = "",
    fix_note: str = "",
    contacts_zone_percent: int = SLOTS_AI_CONTACTS_ZONE_PERCENT,
    client=None,
    images_dir: Path | str | None = None,
    model: str | None = None,
) -> GeneratedImage:
    """Генерирует AI-карточку окошек (список строк) и сохраняет файл версии."""
    prompt = build_slots_card_prompt(
        draft,
        lines,
        visual_wish=visual_wish,
        fix_note=fix_note,
        contacts_zone_percent=contacts_zone_percent,
    )
    return generate_image(
        draft,
        client=client,
        images_dir=images_dir,
        model=model,
        crop_story=True,
        prompt=prompt,
    )


def next_image_path(
    publication_id: str,
    *,
    images_dir: Path | str | None = None,
) -> tuple[Path, int]:
    """Следующий свободный путь ``<pub_id>-vN.png`` и номер версии."""
    directory = Path(images_dir) if images_dir is not None else IMAGES_DIR
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", publication_id or "draft")
    variant = 1
    while True:
        candidate = directory / f"{safe_id}-v{variant}.png"
        if not candidate.exists():
            return candidate, variant
        variant += 1


def _response_bytes(response) -> bytes:
    """Достаёт картинку из ответа ``images.generate`` (b64_json или url)."""
    data = getattr(response, "data", None) or []
    if not data:
        raise VisualError("Модель изображений не вернула данные.")
    item = data[0]
    encoded = getattr(item, "b64_json", None)
    if encoded:
        try:
            return base64.b64decode(encoded)
        except Exception as exc:  # noqa: BLE001
            raise VisualError(f"Некорректный base64 от модели: {exc}") from exc
    url = getattr(item, "url", None)
    if url:
        try:
            downloaded = requests.get(url, timeout=60)
            downloaded.raise_for_status()
            return downloaded.content
        except requests.RequestException as exc:
            raise VisualError(f"Не удалось скачать изображение: {exc}") from exc
    raise VisualError("Ответ модели изображений не содержит картинки.")


def crop_to_story(path: Path | str, size: tuple[int, int] = STORY_CROP_SIZE) -> Path:
    """Кроп по центру до 1080x1920, если установлен Pillow; иначе без изменений."""
    source = Path(path)
    try:
        from PIL import Image  # type: ignore
    except Exception:  # Pillow не обязателен
        return source
    try:
        with Image.open(source) as image:
            width, height = image.size
            if (width, height) == size:
                return source
            target_width, target_height = size
            ratio = max(target_width / width, target_height / height)
            resized = image.resize(
                (max(1, round(width * ratio)), max(1, round(height * ratio)))
            )
            left = (resized.width - target_width) // 2
            top = (resized.height - target_height) // 2
            cropped = resized.crop(
                (left, top, left + target_width, top + target_height)
            )
            if cropped.mode not in {"RGB", "RGBA"}:
                cropped = cropped.convert("RGB")
            cropped.save(source, format="PNG")
    except Exception:
        return source
    return source


def generate_image(
    draft: PostDraft,
    *,
    client=None,
    images_dir: Path | str | None = None,
    model: str | None = None,
    niche: str = "",
    crop_story: bool = False,
    prompt: str | None = None,
) -> GeneratedImage:
    """Генерирует картинку по черновику (n=1); сохраняет ``<pub_id>-vN.png``.

    ``prompt`` переопределяет промпт по умолчанию: так AI-карточка окошек
    рисуется по дословному списку строк (запуск 12В), а фон 12А и остальные
    форматы продолжают пользоваться ``build_image_prompt``.
    """
    resolved_model = " ".join(str(model or IMAGE_MODEL).split())
    if not resolved_model:
        raise VisualError("Не задана модель генерации изображений (IMAGE_MODEL).")
    if is_forbidden_model(resolved_model):
        raise VisualError(
            f"Модель «{resolved_model}» запрещена: Flare и Sunburst не используются."
        )
    resolved_prompt = (
        prompt if prompt is not None else build_image_prompt(draft, niche=niche)
    )
    size = size_for_format(draft.format)
    if client is None:
        from ..config import create_openai_client

        client = create_openai_client()
    try:
        response = client.images.generate(
            model=resolved_model,
            prompt=resolved_prompt,
            size=size,
            n=1,
        )
    except Exception as exc:  # noqa: BLE001
        raise VisualError(f"Генерация изображения недоступна: {exc}") from exc
    content = _response_bytes(response)
    if not content:
        raise VisualError("Модель вернула пустое изображение.")
    target, variant = next_image_path(draft.publication_id, images_dir=images_dir)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    except OSError as exc:
        raise VisualError(f"Не удалось сохранить изображение: {exc}") from exc
    if crop_story and (
        (draft.format or "").strip()
        in {"Сторис-серия", "Свободные окошки", "Reels"}
        or getattr(draft, "post_format", "post") in {"story", "both"}
    ):
        crop_to_story(target)
    return GeneratedImage(
        path=target,
        model=resolved_model,
        size=size,
        prompt=resolved_prompt,
        variant=variant,
    )


def find_media_template(
    draft: PostDraft,
    *,
    resolver: MediaResolver | None = None,
    media_index=None,
    registry_path: Path | str | None = None,
    limit: int = DEFAULT_LIMIT,
    download: bool = False,
    format_name: str | None = None,
) -> MediaResolution:
    """Ищет шаблон в медиабанке по локации, теме и формату черновика.

    Ошибки чтения реестра и Диска возвращаются предупреждениями.
    """
    if resolver is None:
        if media_index is None:
            try:
                media_index = (
                    load_media_index(registry_path)
                    if registry_path is not None
                    else load_media_index()
                )
            except FileNotFoundError as exc:
                return MediaResolution(warnings=(str(exc),))
            except Exception as exc:  # noqa: BLE001
                return MediaResolution(
                    warnings=(f"Реестр медиа недоступен: {exc}",)
                )
        resolver = MediaResolver(media_index)
    try:
        return resolver.resolve(
            draft.location_id,
            topic=draft.topic,
            format_name=draft.format if format_name is None else format_name,
            limit=limit,
            download=download,
        )
    except Exception as exc:  # noqa: BLE001
        return MediaResolution(warnings=(f"Медиабанк недоступен: {exc}",))

"""Брендирование картинок: логотип бренда или текстовая плашка.

Логотипы лежат в ``assets/brand`` (``TK.png`` — «Точка Красоты», ``ZH.png`` —
«Жидкий хлеб»). Файл используется, только если Pillow его читает и у картинки
есть альфа-канал; иначе рисуется текстовая плашка каноническим названием
шрифтом DejaVuSans-Bold на полупрозрачной подложке. Знак 18+ на картинку не
добавляется.

Пост: бренд ВСЕГДА в правом верхнем углу, ширина не больше
``BRAND_POST_WIDTH_RATIO`` (25%) ширины картинки, отступ 4% от краёв (считается
от ширины картинки — одинаково для логотипа и текстовой плашки). Сторис
1080×1920: бренд в верхней безопасной зоне (y=250–400), по центру, ширина не
больше 40% — раскладка сторис не меняется. Итоговое изображение не
перезаписывается: рядом сохраняется копия ``<имя>-brand-vN.png``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..config import PROJECT_ROOT
from ..knowledge.locations import (
    LOCATION_TK_SHARED,
    ZH_LOCATIONS,
    is_salon_location,
)

BRAND_DIR = PROJECT_ROOT / "assets" / "brand"
# Ширина бренда на посте — четверть ширины картинки (было 0.22).
BRAND_POST_WIDTH_RATIO = 0.25
POST_MAX_WIDTH_RATIO = BRAND_POST_WIDTH_RATIO
POST_MARGIN_RATIO = 0.04
STORY_MAX_WIDTH_RATIO = 0.40
STORY_ZONE_TOP = 250
STORY_ZONE_BOTTOM = 400
PLATE_ALPHA = 160
PLATE_TEXT_COLOR = (255, 255, 255, 255)

BRAND_KEYS = {"tk": "Точка Красоты", "zh": "Жидкий хлеб"}
BRAND_LOGOS = {"tk": "TK.png", "zh": "ZH.png"}
# Явные признаки того, что макет из медиабанка уже брендирован.
BRANDED_MARKERS = (
    "логотип",
    "лого",
    "брендир",
    "фирменн",
    "brand",
    "logo",
    "точка красоты",
    "жидкий хлеб",
)
_BRAND_WORD = re.compile(r"бренд", re.IGNORECASE)


@dataclass(frozen=True)
class Brand:
    """Бренд локации: ключ, название и файл логотипа (если он читается)."""

    key: str
    name: str
    logo: Path | None = None


@dataclass(frozen=True)
class BrandedImage:
    """Копия картинки с брендом: путь, способ и исходный файл."""

    path: Path
    method: str  # logo | plate
    source: Path


def brand_key_for_location(location_id: str | None) -> str:
    """Ключ бренда по существующему соответствию локаций и ниш."""
    code = str(location_id or "").strip()
    if is_salon_location(code) or code == LOCATION_TK_SHARED:
        return "tk"
    if code in ZH_LOCATIONS:
        return "zh"
    return ""


def usable_logo(path: Path | str | None) -> bool:
    """True, если файл читается Pillow и у картинки есть альфа-канал."""
    if path is None:
        return False
    file_path = Path(path)
    if not file_path.is_file():
        return False
    try:
        from PIL import Image

        with Image.open(file_path) as image:
            has_alpha = image.mode in {"RGBA", "LA"} or (
                image.mode == "P" and "transparency" in image.info
            )
            image.load()
    except Exception:  # noqa: BLE001 — битый логотип не должен ломать отрисовку
        return False
    return has_alpha


def brand_for_location(location_id: str | None) -> Brand | None:
    """Бренд локации; ``None`` для неизвестной локации."""
    key = brand_key_for_location(location_id)
    if not key:
        return None
    logo_path = BRAND_DIR / BRAND_LOGOS.get(key, "")
    logo = logo_path if usable_logo(logo_path) else None
    return Brand(key=key, name=BRAND_KEYS[key], logo=logo)


def template_is_branded(*values: object, flag: bool = False) -> bool:
    """Признак брендирования макета: поле шаблона, имя файла или явный флаг.

    Проверяются идентификатор записи, тема, рубрика, подпись макета и имя
    файла: слова «логотип», «бренд», «logo» и названия брендов. Явный флаг
    ``flag`` (поле шаблона) считается признаком без разбора текста.
    """
    if flag:
        return True
    normalized = " ".join(
        str(value or "").replace("ё", "е").lower() for value in values
    )
    if not normalized.strip():
        return False
    if _BRAND_WORD.search(normalized):
        return True
    return any(marker in normalized for marker in BRANDED_MARKERS)



def _font_path() -> Path:
    # Шрифт уже в репозитории; импорт ленивый, чтобы не было цикла с story.py.
    from .story import FONT_BOLD

    return Path(FONT_BOLD)


def _load_font(size: int):
    from PIL import ImageFont

    return ImageFont.truetype(str(_font_path()), size=max(8, int(size)))


def _plate_box(draw, text: str, max_width: int) -> tuple[int, int, int, int, int]:
    """Размеры плашки и кегль: ширина не больше max_width."""
    size = max(10, int(max_width / 6))
    while size > 10:
        font = _load_font(size)
        text_width = draw.textlength(text, font=font)
        if text_width + size <= max_width:
            break
        size -= 2
    font = _load_font(size)
    text_width = int(draw.textlength(text, font=font))
    ascent, descent = font.getmetrics()
    height = ascent + descent
    pad_x = max(8, size // 2)
    pad_y = max(4, size // 3)
    return text_width + 2 * pad_x, height + 2 * pad_y, pad_x, pad_y, size


def _draw_plate(
    image, brand: Brand, *, left: int, top: int, max_width: int
) -> tuple[int, int]:
    """Рисует текстовую плашку; возвращает её ширину и высоту."""
    from PIL import ImageDraw

    overlay = ImageDraw.Draw(image, "RGBA")
    width, height, pad_x, pad_y, size = _plate_box(
        overlay, brand.name, max_width
    )
    overlay.rounded_rectangle(
        [left, top, left + width, top + height],
        radius=max(6, height // 4),
        fill=(0, 0, 0, PLATE_ALPHA),
    )
    font = _load_font(size)
    overlay.text(
        (left + pad_x, top + pad_y), brand.name, font=font, fill=PLATE_TEXT_COLOR
    )
    return width, height


def _trim_alpha(logo):
    """Обрезает прозрачные поля логотипа, чтобы отступы считались по видимой части."""
    bbox = logo.getchannel("A").getbbox()
    if bbox and bbox != (0, 0, logo.width, logo.height):
        return logo.crop(bbox)
    return logo


def _scaled_logo(brand: Brand, max_width: int):
    """Логотип, вписанный в ``max_width`` по ширине."""
    from PIL import Image

    with Image.open(brand.logo) as opened:
        logo = _trim_alpha(opened.convert("RGBA"))
    scale = min(max_width / logo.width, 1.0)
    size = (max(1, int(logo.width * scale)), max(1, int(logo.height * scale)))
    return logo.resize(size)


def post_brand_box(
    width: int,
    height: int,
    location_id: str | None,
) -> tuple[int, int, int, int] | None:
    """Область бренда поста: правый верхний угол, отступ 4%, ширина ≤25%.

    Возвращает ``(left, top, right, bottom)`` или ``None``, если у локации нет
    бренда. Границы считаются так же, как в :func:`paste_brand`, — по ним
    раскладка карточки окошек резервирует место под логотип.
    """
    brand = brand_for_location(location_id)
    if brand is None:
        return None
    margin = max(8, int(width * POST_MARGIN_RATIO))
    max_width = max(1, int(width * BRAND_POST_WIDTH_RATIO))
    if brand.logo is not None:
        logo = _scaled_logo(brand, max_width)
        logo_width, logo_height = logo.width, logo.height
    else:
        from PIL import Image, ImageDraw

        draw = ImageDraw.Draw(Image.new("RGB", (8, 8)))
        plate_width, plate_height, _pad_x, _pad_y, _size = _plate_box(
            draw, brand.name, max_width
        )
        logo_width, logo_height = plate_width, plate_height
    left = width - margin - logo_width
    top = margin
    return (left, top, left + logo_width, top + logo_height)


def paste_brand(image, location_id: str | None, *, kind: str = "post"):
    """Накладывает бренд на PIL-картинку; возвращает (картинка, способ)."""
    brand = brand_for_location(location_id)
    if brand is None:
        return image, ""
    from PIL import Image, ImageDraw

    canvas = image.convert("RGBA")
    width, height = canvas.size
    draw = ImageDraw.Draw(canvas, "RGBA")
    if kind == "story":
        max_width = max(1, int(width * STORY_MAX_WIDTH_RATIO))
        zone_height = max(1, STORY_ZONE_BOTTOM - STORY_ZONE_TOP)
        if brand.logo is not None:
            with Image.open(brand.logo) as opened:
                logo = _trim_alpha(opened.convert("RGBA"))
            scale = min(max_width / logo.width, zone_height / logo.height, 1.0)
            size = (max(1, int(logo.width * scale)), max(1, int(logo.height * scale)))
            logo = logo.resize(size)
            left = (width - logo.width) // 2
            top = STORY_ZONE_TOP + (zone_height - logo.height) // 2
            canvas.alpha_composite(logo, (left, top))
            return canvas, "logo"
        plate_width, plate_height, _pad_x, _pad_y, _size = _plate_box(
            draw, brand.name, max_width
        )
        left = (width - plate_width) // 2
        top = STORY_ZONE_TOP + (zone_height - plate_height) // 2
        _draw_plate(canvas, brand, left=left, top=top, max_width=max_width)
        return canvas, "plate"

    box = post_brand_box(width, height, location_id)
    if box is None:
        return canvas, ""
    left, top = box[0], box[1]
    max_width = max(1, int(width * BRAND_POST_WIDTH_RATIO))
    if brand.logo is not None:
        logo = _scaled_logo(brand, max_width)
        canvas.alpha_composite(logo, (left, top))
        return canvas, "logo"
    _draw_plate(canvas, brand, left=left, top=top, max_width=max_width)
    return canvas, "plate"


def _next_brand_path(source: Path, directory: Path) -> Path:
    variant = 1
    while True:
        candidate = directory / f"{source.stem}-brand-v{variant}.png"
        if not candidate.exists():
            return candidate
        variant += 1


def apply_brand(
    source: Path | str,
    location_id: str | None,
    *,
    kind: str = "post",
    output_dir: Path | str | None = None,
) -> BrandedImage | None:
    """Сохраняет копию картинки с брендом; оригинал не перезаписывает."""
    path = Path(source)
    if not path.is_file():
        return None
    from PIL import Image

    try:
        with Image.open(path) as opened:
            image = opened.convert("RGBA")
    except Exception:  # noqa: BLE001 — нечитаемый файл брендировать нечем
        return None
    branded, method = paste_brand(image, location_id, kind=kind)
    if not method:
        return None
    directory = Path(output_dir) if output_dir is not None else path.parent
    directory.mkdir(parents=True, exist_ok=True)
    target = _next_brand_path(path, directory)
    branded.convert("RGB").save(target, format="PNG")
    return BrandedImage(path=target, method=method, source=path)

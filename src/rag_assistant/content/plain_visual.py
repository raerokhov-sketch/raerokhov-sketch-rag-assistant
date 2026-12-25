"""Фирменный фон без генерации: градиент Pillow и логотип по правилам бренда.

Используется, когда генерация картинок недоступна (402, сеть, таймаут): вместо
технической ошибки бот предлагает «Карточку без фото». Фон рисуется только
Pillow — без интернета, скачиваний и новых зависимостей. Логотип накладывается
существующим ``branding.paste_brand`` (правый верхний угол, 25% ширины, отступ
4%); на карточку «Свободных окошек» текст добавляет ``slots_card``.
"""

from __future__ import annotations

from pathlib import Path

from ..config import PROJECT_ROOT
from .branding import brand_key_for_location, paste_brand

PLAIN_SIZE = (1024, 1536)
PLAIN_OUTPUT_DIR = PROJECT_ROOT / "output" / "post_images"
# Пары цветов «светлый верх → глубокий низ» по ключу бренда.
BRAND_GRADIENTS = {
    "tk": ((252, 240, 244), (104, 82, 100)),
    "zh": ((253, 246, 228), (88, 62, 36)),
}
DEFAULT_GRADIENT = ((244, 244, 246), (104, 104, 112))


def gradient_colors(location_id: str | None) -> tuple[tuple[int, int, int], ...]:
    """Цвета градиента бренда локации: ``(светлый, тёмный)``."""
    key = brand_key_for_location(location_id)
    return BRAND_GRADIENTS.get(key, DEFAULT_GRADIENT)


def plain_background(location_id: str | None, *, size: tuple[int, int] = PLAIN_SIZE):
    """Градиентный фон бренда (Pillow, без сети)."""
    from PIL import Image, ImageDraw

    top_color, bottom_color = gradient_colors(location_id)
    width, height = size
    image = Image.new("RGB", (width, height), top_color)
    draw = ImageDraw.Draw(image)
    steps = max(1, height - 1)
    for offset in range(height):
        ratio = offset / steps
        color = tuple(
            int(top_color[index] + (bottom_color[index] - top_color[index]) * ratio)
            for index in range(3)
        )
        draw.line([(0, offset), (width, offset)], fill=color)
    return image


def next_plain_path(name: str, directory: Path) -> Path:
    """Следующий свободный путь ``<имя>-plain-vN.png``."""
    safe = "".join(
        char if char.isalnum() or char in "._-" else "_" for char in (name or "plain")
    )
    variant = 1
    while True:
        candidate = directory / f"{safe}-plain-v{variant}.png"
        if not candidate.exists():
            return candidate
        variant += 1


def render_plain_background(
    location_id: str | None,
    *,
    name: str = "",
    output_dir: Path | str | None = None,
    size: tuple[int, int] = PLAIN_SIZE,
    brand: bool = True,
) -> Path:
    """Сохраняет фирменный фон (с логотипом) и возвращает путь к файлу."""
    directory = Path(output_dir) if output_dir is not None else PLAIN_OUTPUT_DIR
    directory.mkdir(parents=True, exist_ok=True)
    image = plain_background(location_id, size=size).convert("RGBA")
    if brand:
        image, _method = paste_brand(image, location_id, kind="post")
    target = next_plain_path(name or "plain", directory)
    image.convert("RGB").save(target, format="PNG")
    return target

"""Проверка сгенерированного фона на текст (запуск 12А).

Модель картинок иногда сама рисует на фоне карточку с надписью «СВОБОДНЫЕ
ОКОШКИ» и мелким текстом: бот затем накладывает свою панель со временами и
логотип, и получается дубль. Поэтому фон окошек после генерации проверяется
вопросом к chat-модели с поддержкой изображений.

Функция ``has_text`` возвращает:

* ``True`` — на изображении есть читаемые буквы или цифры;
* ``False`` — текста нет;
* ``None`` — проверить не удалось (модель не принимает изображения, сеть,
  таймаут, битый файл). Ошибка никогда не ломает сценарий генерации.

Клиент и модель — существующие ``create_openai_client`` / ``CHAT_MODEL``.
"""

from __future__ import annotations

import base64
import logging
from pathlib import Path

from ..config import CHAT_MODEL, create_openai_client

logger = logging.getLogger(__name__)

VISION_QUESTION = (
    "есть ли на изображении читаемые буквы или цифры? ответь только да или нет"
)
VISION_TIMEOUT_SECONDS = 30.0
VISION_MAX_TOKENS = 4
YES_ANSWERS = ("да", "yes", "y", "true")
NO_ANSWERS = ("нет", "no", "n", "false")
MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def mime_type_for(path: Path | str) -> str:
    """MIME-тип изображения по расширению (по умолчанию PNG)."""
    return MIME_TYPES.get(Path(path).suffix.lower(), "image/png")


def parse_answer(raw: str) -> bool | None:
    """«да»/«нет» из ответа модели; всё остальное — ``None`` (непонятно)."""
    text = " ".join(str(raw or "").strip().lower().split())
    if not text:
        return None
    head = text.split()[0].strip(".,!?;:—-«»\"'")
    if head in YES_ANSWERS:
        return True
    if head in NO_ANSWERS:
        return False
    if text in YES_ANSWERS:
        return True
    if text in NO_ANSWERS:
        return False
    return None


def has_text(
    path: Path | str,
    *,
    client=None,
    model: str = "",
    timeout: float = VISION_TIMEOUT_SECONDS,
) -> bool | None:
    """Есть ли на изображении читаемый текст: ``True``/``False``/``None``.

    Любая ошибка (модель без поддержки изображений, сеть, таймаут, битый
    файл) возвращает ``None``: генерация картинки продолжается как обычно.
    """
    try:
        image_path = Path(path)
        data = image_path.read_bytes()
    except OSError as exc:
        logger.warning("Фон для проверки на текст не прочитан: %s", exc)
        return None
    if not data:
        return None
    try:
        if client is None:
            client = create_openai_client()
        encoded = base64.b64encode(data).decode("ascii")
        response = client.chat.completions.create(
            model=model or CHAT_MODEL,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": VISION_QUESTION},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": (
                                    f"data:{mime_type_for(image_path)};"
                                    f"base64,{encoded}"
                                )
                            },
                        },
                    ],
                }
            ],
            max_tokens=VISION_MAX_TOKENS,
            timeout=timeout,
        )
        choices = getattr(response, "choices", None) or []
        if not choices:
            return None
        message = getattr(choices[0], "message", None)
        raw = getattr(message, "content", "") or ""
    except Exception as exc:  # noqa: BLE001 — проверка не должна ломать генерацию
        logger.warning("Проверка фона на текст недоступна: %s", exc)
        return None
    answer = parse_answer(raw)
    if answer is None:
        logger.warning("Модель не ответила «да»/«нет» про текст: %s", str(raw)[:100])
    return answer

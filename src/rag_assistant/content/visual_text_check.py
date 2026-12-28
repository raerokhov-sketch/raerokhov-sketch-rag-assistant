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

Запуск 12В добавил проверку цифр AI-карточки: ``read_slots`` просит у модели
список должностей, имён и времён, которые видны на изображении, а
``verify_slots_card`` сравнивает его с данными слотов (``True``/``False``/
``None``). Клиент и модель — существующие ``create_openai_client`` /
``CHAT_MODEL``.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from collections.abc import Iterable, Mapping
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
# Проверка цифр AI-карточки окошек (запуск 12В): модель возвращает JSON со
# списком того, что видно на изображении.
SLOTS_QUESTION = (
    "прочитай текст на изображении и верни строго JSON без пояснений: "
    '{"positions": ["..."], "names": ["..."], "times": ["ЧЧ:ММ"]}. '
    "positions — должности, names — имена мастеров, times — все времена начала "
    "записи, которые видны на изображении. Только то, что реально видно; если "
    "чего-то нет — пустой список."
)
SLOTS_MAX_TOKENS = 400
_JSON_OBJECT = re.compile(r"\{.*\}", re.S)
_CODE_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")
_TRAILING_COMMA = re.compile(r",\s*([}\]])")
_TIME_VALUE = re.compile(r"(?<!\d)(\d{1,2})\s*[:.\-—–]\s*(\d{2})(?!\d)")
SLOTS_KEYS = {
    "positions": ("positions", "position", "должности", "должность"),
    "names": ("names", "name", "masters", "имена", "имя", "мастера"),
    "times": ("times", "time", "starts", "времена", "время"),
}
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


# --- проверка цифр AI-карточки «Свободные окошки» (запуск 12В) ---------------


def normalize_name(value: object) -> str:
    """Имя для сравнения: без регистра, ё и лишних пробелов."""
    return " ".join(
        str(value or "").replace("ё", "е").replace("Ё", "Е").lower().split()
    )


def normalize_time(value: object) -> str:
    """Время в виде ``ЧЧ:ММ`` из «10:00», «10.00», «10-00» и мусора."""
    match = _TIME_VALUE.search(str(value or ""))
    if not match:
        return ""
    hours, minutes = int(match.group(1)), int(match.group(2))
    if hours > 23 or minutes > 59:
        return ""
    return f"{hours:02d}:{minutes:02d}"


def _string_list(value: object) -> list[str]:
    """Список строк из значения любой формы (строка, список, вложенный список)."""
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in re.split(r"[,\n;]+", value) if part.strip()]
    if isinstance(value, Iterable):
        items: list[str] = []
        for item in value:
            items.extend(_string_list(item))
        return items
    text = str(value).strip()
    return [text] if text else []


def parse_slots_answer(raw: str) -> dict[str, tuple[str, ...]] | None:
    """JSON-ответ модели про текст карточки; ``None`` — ответ не распознан.

    Устойчиво к мусору: снимает ```json-обёртку, берёт первый JSON-объект из
    текста, терпит висячие запятые и русские ключи («имена», «времена»).
    """
    text = _CODE_FENCE.sub("", str(raw or "").strip())
    if not text:
        return None
    match = _JSON_OBJECT.search(text)
    if match is None:
        return None
    payload = _TRAILING_COMMA.sub(r"\1", match.group(0))
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, Mapping):
        return None
    lowered = {str(key).strip().lower(): value for key, value in data.items()}
    parsed: dict[str, tuple[str, ...]] = {}
    for field, keys in SLOTS_KEYS.items():
        value = next((lowered[key] for key in keys if key in lowered), None)
        parsed[field] = tuple(_string_list(value))
    if not any(parsed.values()):
        return None
    return parsed


def _image_content(image_path: Path, question: str) -> list[dict]:
    encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return [
        {"type": "text", "text": question},
        {
            "type": "image_url",
            "image_url": {
                "url": f"data:{mime_type_for(image_path)};base64,{encoded}"
            },
        },
    ]


def read_slots(
    path: Path | str,
    *,
    client=None,
    model: str = "",
    timeout: float = VISION_TIMEOUT_SECONDS,
) -> dict[str, tuple[str, ...]] | None:
    """Должности, имена и времена, видимые на карточке; ``None`` — не прочитать.

    Отправляет итоговую AI-карточку (до брендирования) chat-модели с поддержкой
    изображений. Любая ошибка — ``None``: проверка не должна ломать сценарий.
    """
    try:
        image_path = Path(path)
        data = image_path.read_bytes()
    except OSError as exc:
        logger.warning("Карточка для проверки цифр не прочитана: %s", exc)
        return None
    if not data:
        return None
    try:
        if client is None:
            client = create_openai_client()
        response = client.chat.completions.create(
            model=model or CHAT_MODEL,
            messages=[
                {
                    "role": "user",
                    "content": _image_content(image_path, SLOTS_QUESTION),
                }
            ],
            max_tokens=SLOTS_MAX_TOKENS,
            timeout=timeout,
        )
        choices = getattr(response, "choices", None) or []
        if not choices:
            return None
        message = getattr(choices[0], "message", None)
        raw = getattr(message, "content", "") or ""
    except Exception as exc:  # noqa: BLE001 — проверка не должна ломать генерацию
        logger.warning("Проверка цифр карточки недоступна: %s", exc)
        return None
    parsed = parse_slots_answer(raw)
    if parsed is None:
        logger.warning(
            "Модель не вернула список слотов карточки: %s", str(raw)[:100]
        )
    return parsed


def _expected_values(expected: object) -> tuple[set[str], set[str]]:
    """Имена и времена из ожидаемых данных: объект, отображение или строки."""
    names: list[str] = []
    times: list[str] = []
    if isinstance(expected, Mapping):
        names = _string_list(
            expected.get("names") or expected.get("masters") or expected.get("имена")
        )
        times = _string_list(
            expected.get("times") or expected.get("времена") or expected.get("время")
        )
    elif hasattr(expected, "names") and hasattr(expected, "times"):
        names = _string_list(getattr(expected, "names"))
        times = _string_list(getattr(expected, "times"))
    elif isinstance(expected, Iterable) and not isinstance(expected, (str, bytes)):
        for line in expected:
            text = str(line or "").strip()
            if not text:
                continue
            head, separator, tail = text.partition(":")
            if separator and _TIME_VALUE.search(tail):
                names.append(head)
                times.append(tail)
            elif _TIME_VALUE.search(text):
                times.append(text)
    normalized_names = {normalize_name(value) for value in names} - {""}
    normalized_times: set[str] = set()
    for value in times:
        normalized_times.update(
            normalize_time(match.group(0))
            for match in _TIME_VALUE.finditer(str(value or ""))
        )
    return normalized_names, normalized_times - {""}


def verify_slots_read(read: object, expected: object) -> bool | None:
    """Сверка прочитанного списка с ожидаемым: ``True``/``False``/``None``.

    Все имена и все времена из ожидаемых данных должны быть на карточке, лишних
    имён и времён быть не должно. Регистр, пробелы, двоеточие и тире не важны.
    """
    if not isinstance(read, Mapping):
        return None
    try:
        expected_names, expected_times = _expected_values(expected)
        if not expected_names and not expected_times:
            return None
        read_names = {
            normalize_name(value) for value in _string_list(read.get("names"))
        } - {""}
        read_times = {
            normalize_time(value) for value in _string_list(read.get("times"))
        } - {""}
        read_positions = {
            normalize_name(value) for value in _string_list(read.get("positions"))
        } - {""}
        if not read_names and not read_times and not read_positions:
            return None
        if expected_names - read_names:
            return False
        if expected_times - read_times:
            return False
        if read_names - expected_names:
            return False
        if read_times - expected_times:
            return False
        return True
    except Exception as exc:  # noqa: BLE001 — сверка не должна ломать сценарий
        logger.warning("Сверка цифр карточки упала: %s", exc)
        return None


def verify_slots_card(
    path: Path | str,
    expected: object,
    *,
    client=None,
    model: str = "",
    timeout: float = VISION_TIMEOUT_SECONDS,
) -> bool | None:
    """Проверяет цифры и имена на AI-карточке: ``True``/``False``/``None``."""
    read = read_slots(path, client=client, model=model, timeout=timeout)
    if read is None:
        return None
    return verify_slots_read(read, expected)


def slots_fix_note(expected: object) -> str:
    """Короткая подсказка для повтора: какие имена и времена обязательны."""
    try:
        names, times = _expected_values(expected)
    except Exception:  # noqa: BLE001
        return ""
    parts: list[str] = []
    if names:
        parts.append("имена: " + ", ".join(sorted(names)))
    if times:
        parts.append("времена: " + ", ".join(sorted(times)))
    return "; ".join(parts)

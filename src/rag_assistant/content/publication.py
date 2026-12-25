"""Публикация утверждённого черновика поста в Telegram-канал локации.

Публикуется только утверждённый черновик: статус «утверждён» (``approved``),
решение CQG ``approve`` и отсутствие ошибок ``error`` (warning допускаются).
Канал выбирается по локации черновика из настроек ``PUBLISH_CHAT_ID_<LOCATION_ID>``.
Текст уходит через :func:`content.contacts.prepare_for_send`: подпись к фото —
не больше 1024 символов по видимому тексту, сообщение — не больше 4096; блок
контактов не обрезается. Повторная публикация блокируется реестром, частичная
отправка запоминает ушедшие шаги и досылает только недостающее.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from ..knowledge.locations import (
    LOCATION_NAMES,
    canonical_location_id,
    same_location,
)
from .branding import brand_key_for_location, template_is_branded
from .contacts import (
    Contacts,
    find_foreign_contacts,
    prepare_for_send,
    visible_length,
)
from .drafts import POST_DRAFTS_DIR, POST_STATUS_APPROVED
from .publication_registry import (
    PUBLICATION_STATUS_PARTIAL,
    PUBLICATION_STATUS_PUBLISHED,
    PublicationRecord,
    PublicationRegistry,
    update_draft_publication,
)
from .story import (
    STORY_FORMAT_BOTH,
    STORY_FORMAT_STORY,
    normalize_post_format,
)

logger = logging.getLogger(__name__)

CHANNEL_ENV_PREFIX = "PUBLISH_CHAT_ID_"
CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_NETWORK_RETRIES = 2
NETWORK_PAUSE_SECONDS = 3.0
DEFAULT_RETRY_AFTER_SECONDS = 5.0
MAX_RETRY_AFTER_SECONDS = 60.0
AGE_MARKER = "18+"
BOOKING_WORD = "Запишись"
CONTACT_MARKERS = ("📍", "📞", "Telegram:", f"{BOOKING_WORD}:")
MOSCOW_FALLBACK = timezone(timedelta(hours=3))

try:
    from zoneinfo import ZoneInfo

    MOSCOW_TZ = ZoneInfo("Europe/Moscow")
except Exception:  # noqa: BLE001 — без tzdata считаем Москву как UTC+3
    MOSCOW_TZ = MOSCOW_FALLBACK


class PublicationError(RuntimeError):
    """Публикация не выполнена по технической причине (сеть, лимиты, файл)."""


class PublicationNotAllowed(PublicationError):
    """Черновик нельзя публиковать (не утверждён, CQG, нет канала, сторис)."""


def mask_chat_id(value: object) -> str:
    """Маскированный chat_id канала: в логах и сообщениях не печатается целиком."""
    text = str(value or "").strip()
    if not text:
        return "не задан"
    if text.startswith("@"):
        name = text[1:]
        return "@" + (f"{name[:2]}***" if len(name) > 3 else "***")
    digits = re.sub(r"\D", "", text)
    if len(digits) <= 4:
        return "***"
    return f"***{digits[-3:]}"


@dataclass(frozen=True)
class Channel:
    """Канал локации: ``chat_id`` (числовой id или ``@username``) и название."""

    location_id: str
    chat_id: str

    @property
    def title(self) -> str:
        return LOCATION_NAMES.get(self.location_id, self.location_id)

    @property
    def username(self) -> str:
        value = self.chat_id.strip()
        if value.startswith("@"):
            return value[1:]
        match = re.match(r"https?://t\.me/([A-Za-z0-9_]+)", value)
        return match.group(1) if match else ""

    @property
    def is_public(self) -> bool:
        return bool(self.username)

    @property
    def telegram_id(self):
        value = self.chat_id.strip()
        if value.lstrip("-").isdigit():
            return int(value)
        return value

    @property
    def masked_id(self) -> str:
        return mask_chat_id(self.chat_id)

    def post_url(self, message_id: int | None) -> str:
        """Ссылка на пост — только для публичного канала (с ``@username``)."""
        if not self.username or not message_id:
            return ""
        return f"https://t.me/{self.username}/{int(message_id)}"


def channels_from_env(
    env: Mapping[str, str] | None = None,
) -> tuple[dict[str, Channel], tuple[str, ...]]:
    """Соответствие «локация → канал» из переменных ``PUBLISH_CHAT_ID_<LOCATION_ID>``.

    Пустое значение — канал для локации не настроен (публикация недоступна).
    Неизвестные коды локаций и дубли пропускаются с предупреждением.
    """
    source = os.environ if env is None else env
    channels: dict[str, Channel] = {}
    warnings: list[str] = []
    for key, raw in source.items():
        name = str(key or "")
        if not name.upper().startswith(CHANNEL_ENV_PREFIX):
            continue
        code = name[len(CHANNEL_ENV_PREFIX):].strip().upper()
        value = str(raw or "").strip()
        if not value:
            continue
        if not code:
            warnings.append(
                f"{name}: не указана локация в имени переменной, значение пропущено."
            )
            continue
        location_id = canonical_location_id(code)
        if location_id not in LOCATION_NAMES:
            warnings.append(
                f"{name}: неизвестная локация «{code}», значение пропущено."
            )
            continue
        if location_id in channels:
            warnings.append(
                f"{name}: канал для локации «{LOCATION_NAMES[location_id]}» "
                "уже задан, значение пропущено."
            )
            continue
        channels[location_id] = Channel(location_id=location_id, chat_id=value)
    return channels, tuple(warnings)


def channel_for(
    location_id: str | None, channels: Mapping[str, Channel]
) -> Channel | None:
    """Канал локации черновика (``TK`` и ``TK_BB`` — одна точка)."""
    value = str(location_id or "").strip()
    if not value:
        return None
    if value in channels:
        return channels[value]
    for code, channel in channels.items():
        if same_location(code, value):
            return channel
    return None



def ensure_age_marker_last(text: str) -> str:
    """Пометка «18+» остаётся последней строкой текста (как при отправке)."""
    value = str(text or "")
    lines = value.splitlines()
    if not any(line.strip() == AGE_MARKER for line in lines):
        return value.rstrip()
    body = [line for line in lines if line.strip() != AGE_MARKER]
    while body and not body[-1].strip():
        body.pop()
    joined = "\n".join(body).rstrip()
    return f"{joined}\n\n{AGE_MARKER}" if joined else AGE_MARKER


def is_contact_paragraph(paragraph: str) -> bool:
    """True для абзаца с блоком контактов (адрес, телефон, Telegram, запись)."""
    return any(marker in paragraph for marker in CONTACT_MARKERS)


def _split_long_line(line: str, limit: int) -> list[str]:
    """Делит одну строку без потери текста: сначала по словам, потом жёстко."""
    if visible_length(line) <= limit:
        return [line]
    pieces: list[str] = []
    current = ""
    for word in line.split(" "):
        candidate = f"{current} {word}".strip()
        if current and visible_length(candidate) > limit:
            pieces.append(current)
            current = word
        else:
            current = candidate
    if current:
        pieces.append(current)
    result: list[str] = []
    for piece in pieces or [line]:
        if visible_length(piece) <= limit:
            result.append(piece)
            continue
        step = max(1, limit)
        for start in range(0, len(piece), step):
            result.append(piece[start : start + step])
    return result or [line]


def _fit_part(part: str, limit: int) -> list[str]:
    """Делит часть по строкам; блок контактов не обрезается и не дробится."""
    if is_contact_paragraph(part) or visible_length(part) <= limit:
        return [part]
    chunks: list[str] = []
    current = ""
    for line in part.splitlines():
        candidate = f"{current}\n{line}" if current else line
        if current and visible_length(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    result: list[str] = []
    for chunk in chunks:
        result.extend(_split_long_line(chunk, limit))
    return result or [part]


def split_chunks(text: str, limit: int = MESSAGE_LIMIT) -> tuple[str, ...]:
    """Делит текст на сообщения не длиннее ``limit`` по видимому тексту.

    Абзацы склеиваются, пока помещаются; блок контактов остаётся целиком
    (даже если он один длиннее лимита — контакты не обрезаются).
    """
    value = str(text or "").strip()
    if not value:
        return ()
    paragraphs = value.split("\n\n")
    parts: list[str] = []
    current: list[str] = []
    for paragraph in paragraphs:
        if current:
            candidate = "\n\n".join([*current, paragraph])
            if visible_length(candidate) > limit:
                parts.append("\n\n".join(current))
                current = [paragraph]
                continue
        current.append(paragraph)
    if current:
        parts.append("\n\n".join(current))
    result: list[str] = []
    for part in parts:
        result.extend(_fit_part(part, limit))
    return tuple(result)


def split_caption(text: str, limit: int = CAPTION_LIMIT) -> tuple[str, str]:
    """Первая часть подписи к фото (≤ ``limit``) и остаток текста.

    Если в подпись не помещается даже первый абзац, подпись пустая — фото
    уходит без подписи, а текст — следом отдельными сообщениями.
    """
    value = str(text or "").strip()
    if visible_length(value) <= limit:
        return value, ""
    paragraphs = value.split("\n\n")
    head: list[str] = []
    rest_start = len(paragraphs)
    for index, paragraph in enumerate(paragraphs):
        candidate = "\n\n".join([*head, paragraph])
        if head and visible_length(candidate) > limit:
            rest_start = index
            break
        head.append(paragraph)
        if visible_length(candidate) > limit:
            # Первый же абзац длиннее лимита подписи: подпись не берём.
            return "", value
    else:
        rest_start = len(paragraphs)
    caption = "\n\n".join(head)
    rest = "\n\n".join(paragraphs[rest_start:])
    if not caption:
        return "", value
    return caption, rest


@dataclass(frozen=True)
class SendStep:
    """Один шаг отправки в канал: фото с подписью или текстовое сообщение."""

    key: str
    kind: str  # "photo" | "message"
    text: str


def plan_steps(
    text: str,
    *,
    has_photo: bool,
    caption_limit: int = CAPTION_LIMIT,
    message_limit: int = MESSAGE_LIMIT,
) -> tuple[SendStep, ...]:
    """План отправки поста: фото-подпись ≤1024 и/или сообщения ≤4096."""
    value = ensure_age_marker_last(text)
    if not value.strip():
        return ()
    if not has_photo:
        return tuple(
            SendStep(key=f"text:{index}", kind="message", text=chunk)
            for index, chunk in enumerate(split_chunks(value, message_limit))
        )
    if visible_length(value) <= caption_limit:
        return (SendStep(key="photo", kind="photo", text=value),)
    caption, rest = split_caption(value, caption_limit)
    steps = [SendStep(key="photo", kind="photo", text=caption)]
    for index, chunk in enumerate(split_chunks(rest, message_limit)):
        steps.append(SendStep(key=f"text:{index}", kind="message", text=chunk))
    return tuple(steps)



def report_errors(report) -> list:
    """Ошибки (severity=error) отчёта CQG; отчёт может быть SimpleNamespace."""
    if report is None:
        return []
    errors_attr = getattr(report, "errors", None)
    if callable(errors_attr):
        try:
            return list(errors_attr())
        except TypeError:
            pass
    issues = getattr(report, "issues", ()) or ()
    return [
        issue for issue in issues if str(getattr(issue, "severity", "")) == "error"
    ]


def report_warnings(report) -> list:
    """Предупреждения отчёта CQG (warning) для показа в предпросмотре."""
    if report is None:
        return []
    warnings_attr = getattr(report, "warnings", None)
    if callable(warnings_attr):
        try:
            return list(warnings_attr())
        except TypeError:
            pass
    issues = getattr(report, "issues", ()) or ()
    return [
        issue for issue in issues if str(getattr(issue, "severity", "")) == "warning"
    ]


def post_format_of(draft) -> str:
    return normalize_post_format(getattr(draft, "post_format", "") or "post")


def check_publishable(
    draft,
    report,
    channels: Mapping[str, Channel],
    *,
    contacts: Contacts | None = None,
) -> Channel:
    """Проверяет черновик перед публикацией; возвращает канал локации.

    Бросает :class:`PublicationNotAllowed` с понятной причиной. Канал, бренд и
    локация черновика должны быть согласованы (чужой канал не выбирается).
    """
    if draft is None:
        raise PublicationNotAllowed("Нет черновика для публикации.")
    publication_id = str(getattr(draft, "publication_id", "") or "").strip()
    status = str(getattr(draft, "status", "") or "").strip().lower()
    if status != POST_STATUS_APPROVED:
        raise PublicationNotAllowed(
            f"Черновик {publication_id or 'без ID'} не утверждён: "
            "опубликовать можно только утверждённый пост."
        )
    decision = str(getattr(report, "decision", "") or "").strip()
    if report is None:
        raise PublicationNotAllowed(
            "Нет решения CQG для черновика: утвердите пост заново."
        )
    if decision != "approve":
        raise PublicationNotAllowed(
            f"Публикация запрещена: CQG {decision or 'без решения'}."
        )
    errors = report_errors(report)
    if errors:
        messages = "; ".join(
            str(getattr(issue, "message", "") or "").strip() for issue in errors[:3]
        )
        raise PublicationNotAllowed(
            "Публикация запрещена: в отчёте CQG есть ошибки"
            + (f" ({messages})." if messages else ".")
        )
    post_format = post_format_of(draft)
    if post_format == STORY_FORMAT_STORY:
        raise PublicationNotAllowed(
            "Сторис не публикуется автоматически: картинка и подпись отправляются "
            "для ручной выкладки."
        )
    location_id = str(getattr(draft, "location_id", "") or "").strip()
    channel = channel_for(location_id, channels)
    if channel is None:
        title = LOCATION_NAMES.get(location_id, location_id or "не выбрана")
        code = canonical_location_id(location_id) or location_id
        raise PublicationNotAllowed(
            f"Публикация в канал недоступна: для локации «{title}» канал не "
            f"настроен (добавьте PUBLISH_CHAT_ID_{code} в .env)."
        )
    if brand_key_for_location(location_id) != brand_key_for_location(
        channel.location_id
    ):
        raise PublicationNotAllowed(
            "Канал не совпадает с брендом локации черновика: публикация "
            "отменена, чтобы пост не ушёл в чужой канал."
        )
    if contacts is not None and contacts.location_id:
        if not same_location(contacts.location_id, location_id):
            raise PublicationNotAllowed(
                "Контакты в черновике относятся к другой локации: публикация "
                "отменена."
            )
        foreign = find_foreign_contacts(str(getattr(draft, "text", "") or ""), contacts)
        if foreign:
            raise PublicationNotAllowed(
                "В тексте есть контакты другой локации: публикация отменена."
            )
    return channel


def is_branded_copy(path: Path | str) -> bool:
    """True для брендированной копии картинки (``…-brand-vN.png``)."""
    file_path = Path(path)
    if re.search(r"-brand-v\d+", file_path.stem):
        return True
    return template_is_branded(file_path.name)



def _draft_photo_path(draft) -> Path | None:
    """Брендированная копия картинки черновика (оригинал не меняется)."""
    paths = [
        Path(str(item))
        for item in (getattr(draft, "visual_paths", ()) or ())
        if str(item)
    ]
    existing = [path for path in paths if path.is_file()]
    if not existing:
        return None
    branded = [path for path in existing if is_branded_copy(path)]
    return branded[0] if branded else existing[0]


def _compress_photo(source: Path, *, output_dir: Path) -> Path | None:
    """Сжимает копию картинки (Pillow) до лимита; оригинал не перезаписывается."""
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001 — без Pillow сжать нечем
        return None
    try:
        with Image.open(source) as opened:
            image = opened.convert("RGB")
    except Exception:  # noqa: BLE001 — нечитаемый файл не сжать
        logger.warning("Картинка %s не прочитана Pillow.", source.name, exc_info=True)
        return None
    output_dir.mkdir(parents=True, exist_ok=True)
    variant = 1
    while True:
        target = output_dir / f"{source.stem}-send-v{variant}.jpg"
        if not target.exists():
            break
        variant += 1
    width, height = image.size
    attempt = image
    for scale in (1.0, 0.75, 0.5, 0.35):
        if scale < 1.0:
            size = (max(1, int(width * scale)), max(1, int(height * scale)))
            attempt = image.resize(size)
        for quality in (85, 70, 55, 40):
            attempt.save(target, format="JPEG", quality=quality, optimize=True)
            if target.stat().st_size <= MAX_PHOTO_BYTES:
                return target
    return target if target.is_file() else None


def prepare_photo(
    draft,
    *,
    output_dir: Path | str | None = None,
) -> tuple[Path | None, tuple[str, ...]]:
    """Картинка для отправки: брендированная копия, при >10 МБ — сжатая копия.

    Возвращает ``(путь, предупреждения)``; если картинки нет — ``(None, ())``.
    """
    source = _draft_photo_path(draft)
    if source is None:
        return None, ()
    try:
        size = source.stat().st_size
    except OSError:
        return None, ("Картинка черновика недоступна для чтения.",)
    if size <= MAX_PHOTO_BYTES:
        return source, ()
    target_dir = (
        Path(output_dir)
        if output_dir is not None
        else Path(POST_DRAFTS_DIR).parent / "post_images"
    )
    compressed = _compress_photo(source, output_dir=target_dir)
    if compressed is None or not compressed.is_file():
        raise PublicationError(
            "Картинка больше 10 МБ, сжать копию не удалось. Уменьшите файл и "
            "повторите публикацию."
        )
    if compressed.stat().st_size > MAX_PHOTO_BYTES:
        raise PublicationError(
            "Картинка больше 10 МБ даже после сжатия. Уменьшите файл и "
            "повторите публикацию."
        )
    return compressed, ("Картинка больше 10 МБ: отправляется сжатая копия.",)



_RETRY_AFTER = re.compile(r'"retry_after"\s*:\s*(\d+)')
_STATUS_CODE = re.compile(r"ошибку\s+(\d{3})")


def _is_telegram_error(exc: Exception) -> bool:
    try:
        from ..bot.client import TelegramError
    except Exception:  # noqa: BLE001 — без клиента ошибка считается прочей
        return False
    return isinstance(exc, TelegramError)


def telegram_status_code(exc: Exception) -> int | None:
    """HTTP-код ошибки Telegram из текста исключения (400/403/429…)."""
    match = _STATUS_CODE.search(str(exc or ""))
    return int(match.group(1)) if match else None


def retry_after_seconds(exc: Exception) -> float | None:
    """Пауза из ответа 429 (``retry_after``) или ``None``, если это не 429."""
    text = str(exc or "")
    code = telegram_status_code(exc)
    if code != 429 and not ("429" in text and "retry_after" in text):
        return None
    match = _RETRY_AFTER.search(text)
    value = float(match.group(1)) if match else DEFAULT_RETRY_AFTER_SECONDS
    return min(max(value, 0.0), MAX_RETRY_AFTER_SECONDS)


def is_network_error(exc: Exception) -> bool:
    """True для сетевых сбоев (нет связи, таймаут, обрыв соединения)."""
    if isinstance(exc, requests.RequestException):
        return True
    return _is_telegram_error(exc) and "Не удалось связаться" in str(exc or "")


def human_error_text(exc: Exception | None) -> str:
    """Понятное пользователю сообщение об ошибке: без токенов и сырого JSON."""
    if exc is None:
        return "Не удалось опубликовать пост. Подробности в логе бота."
    if isinstance(exc, PublicationError):
        return str(exc)
    code = telegram_status_code(exc)
    if code == 429:
        return (
            "Telegram временно ограничил частоту публикаций (429). "
            "Повторите отправку через минуту."
        )
    if code == 403:
        return (
            "Telegram отклонил публикацию (403): у бота нет прав писать в этот канал."
        )
    if code == 400:
        return (
            "Telegram отклонил публикацию (400): проверьте текст и картинку."
        )
    if is_network_error(exc):
        return (
            "Не удалось связаться с Telegram: проверьте интернет и повторите "
            "публикацию."
        )
    return "Не удалось опубликовать пост. Подробности в логе бота."


def _call_with_retries(action: Callable[[], object], *, sleep: Callable[[float], None]) -> object:
    """Повтор на 429 (один раз с ``retry_after``) и на сетевую ошибку (до 2 раз)."""
    network_retries = 0
    retried_429 = False
    while True:
        try:
            return action()
        except Exception as exc:  # noqa: BLE001 — классифицируем ниже
            wait = retry_after_seconds(exc)
            if wait is not None and not retried_429:
                retried_429 = True
                logger.warning("Telegram вернул 429: повтор через %.1f с.", wait)
                sleep(wait)
                continue
            if is_network_error(exc) and network_retries < MAX_NETWORK_RETRIES:
                network_retries += 1
                logger.warning(
                    "Сетевая ошибка публикации: повтор %d из %d.",
                    network_retries,
                    MAX_NETWORK_RETRIES,
                )
                sleep(NETWORK_PAUSE_SECONDS)
                continue
            raise


def _message_id(response: object) -> int:
    """message_id из ответа Bot API (``{"ok": true, "result": {...}}``)."""
    result = response.get("result") if isinstance(response, Mapping) else None
    payload = result if isinstance(result, Mapping) else response
    if isinstance(payload, Mapping) and payload.get("message_id") is not None:
        try:
            return int(payload["message_id"])
        except (TypeError, ValueError):
            return 0
    return 0



def _send_step(
    client,
    channel: Channel,
    step: SendStep,
    *,
    photo: Path | None,
    sleep: Callable[[float], None],
) -> object:
    """Отправляет один шаг через клиент Telegram с повторами."""
    visible, entities = prepare_for_send(step.text)
    if step.kind == "photo":
        if photo is None:
            raise PublicationError("Картинка для публикации не найдена.")
        kwargs: dict = {}
        if visible:
            kwargs["caption"] = visible
        if visible and entities:
            kwargs["caption_entities"] = entities

        def action():
            return client.send_photo(
                channel.telegram_id, str(photo), **kwargs
            )

    else:
        kwargs = {}
        if entities:
            kwargs["entities"] = entities

        def action():
            return client.send_message(channel.telegram_id, visible, **kwargs)

    return _call_with_retries(action, sleep=sleep)


def moscow_now(now: datetime | None = None) -> str:
    """Дата-время по Москве в ISO-формате (для реестра и черновика)."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(MOSCOW_TZ).replace(microsecond=0).isoformat()


@dataclass(frozen=True)
class PublicationOutcome:
    """Результат публикации: статус, текст для пользователя и запись реестра."""

    status: str  # "published" | "partial" | "dry_run"
    text: str
    record: PublicationRecord | None = None
    missing: tuple[str, ...] = ()


DRY_RUN_TEXT = (
    "Сухой прогон: пост ушёл бы в канал «{channel}». В канал ничего не "
    "отправлено, черновик не помечен опубликованным "
    "(боевая отправка — PUBLISH_DRY_RUN=false)."
)
PARTIAL_TEXT = (
    "Пост опубликован частично: {description} Повторная отправка дошлёт "
    "только недостающее."
)
PUBLISHED_TEXT = "Пост опубликован в канал «{channel}» ({chat}).{link}"
ALREADY_PUBLISHED_TEXT = (
    "Пост {publication_id} уже опубликован: повторная публикация заблокирована."
)


def _steps_label(keys: list[str] | tuple[str, ...]) -> str:
    photos = sum(1 for key in keys if key == "photo")
    texts = sum(1 for key in keys if key.startswith("text:"))
    parts: list[str] = []
    if photos:
        parts.append("фото")
    if texts:
        parts.append(f"текст ({texts})")
    return ", ".join(parts) or "нет"



def publish_draft(
    draft,
    *,
    report,
    channels: Mapping[str, Channel],
    client=None,
    dry_run: bool = True,
    registry: PublicationRegistry | None = None,
    contacts: Contacts | None = None,
    output_dir: Path | str | None = None,
    drafts_dir: Path | str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now: datetime | None = None,
) -> PublicationOutcome:
    """Публикует утверждённый черновик в канал его локации.

    Бросает :class:`PublicationNotAllowed` (не утверждён, CQG, нет канала,
    сторис, уже опубликован) и :class:`PublicationError` (сеть/Telegram/файл).
    При частичной отправке сохраняется статус «Опубликован частично».
    """
    registry = registry if registry is not None else PublicationRegistry()
    channel = check_publishable(draft, report, channels, contacts=contacts)
    publication_id = str(draft.publication_id)
    existing = registry.get(publication_id)
    if existing is not None and existing.status == PUBLICATION_STATUS_PUBLISHED:
        raise PublicationNotAllowed(
            ALREADY_PUBLISHED_TEXT.format(publication_id=publication_id)
        )
    photo, photo_warnings = prepare_photo(draft, output_dir=output_dir)
    steps = plan_steps(
        str(getattr(draft, "text", "") or ""), has_photo=photo is not None
    )
    if not steps:
        raise PublicationError("В черновике нет текста для публикации.")
    if dry_run:
        return PublicationOutcome(
            status="dry_run",
            text=DRY_RUN_TEXT.format(channel=channel.title),
            record=None,
        )
    if client is None:
        raise PublicationError("Клиент Telegram не настроен: публикация недоступна.")
    step_keys = [step.key for step in steps]
    done = list(existing.steps) if existing is not None else []
    message_ids = list(existing.message_ids) if existing is not None else []
    sent_now: list[str] = []
    failure: Exception | None = None
    for step in steps:
        if step.key in done:
            continue
        try:
            response = _send_step(client, channel, step, photo=photo, sleep=sleep)
        except Exception as exc:  # noqa: BLE001 — классифицируем ниже
            failure = exc
            logger.warning(
                "Публикация %s: шаг %s не отправлен (%s).",
                publication_id,
                step.key,
                type(exc).__name__,
            )
            break
        done.append(step.key)
        sent_now.append(step.key)
        msg_id = _message_id(response)
        if msg_id:
            message_ids.append(msg_id)
    missing = [key for key in step_keys if key not in set(done)]
    published_at = moscow_now(now)
    first_id = message_ids[0] if message_ids else 0
    if failure is not None and not sent_now:
        reason = human_error_text(failure)
        raise PublicationError(f"Пост не опубликован: {reason}")
    if missing:
        reason = (
            human_error_text(failure)
            if failure is not None
            else "часть шагов не отправлена"
        )
        description = (
            f"отправлено — {_steps_label(done)}; осталось — {_steps_label(missing)}. "
            f"{reason}"
        )
        record = PublicationRecord(
            publication_id=publication_id,
            location_id=channel.location_id,
            status=PUBLICATION_STATUS_PARTIAL,
            published_at=published_at,
            chat_id_masked=channel.masked_id,
            channel_title=channel.title,
            steps=tuple(done),
            message_ids=tuple(message_ids),
            post_url=channel.post_url(first_id),
            description=description,
        )
        registry.save(record)
        update_draft_publication(record, directory=drafts_dir)
        return PublicationOutcome(
            status="partial",
            text=PARTIAL_TEXT.format(description=description),
            record=record,
            missing=tuple(missing),
        )
    record = PublicationRecord(
        publication_id=publication_id,
        location_id=channel.location_id,
        status=PUBLICATION_STATUS_PUBLISHED,
        published_at=published_at,
        chat_id_masked=channel.masked_id,
        channel_title=channel.title,
        steps=tuple(done),
        message_ids=tuple(message_ids),
        post_url=channel.post_url(first_id),
        description="; ".join(photo_warnings),
    )
    registry.save(record)
    update_draft_publication(record, directory=drafts_dir)
    link = f" Ссылка: {record.post_url}" if record.post_url else ""
    return PublicationOutcome(
        status="published",
        text=PUBLISHED_TEXT.format(
            channel=channel.title, chat=channel.masked_id, link=link
        ),
        record=record,
    )



def preview_text(
    draft,
    *,
    channel: Channel,
    report=None,
    photo: Path | None = None,
    steps: tuple[SendStep, ...] = (),
    dry_run: bool = True,
    existing: PublicationRecord | None = None,
    extra_notes: tuple[str, ...] = (),
) -> str:
    """Предпросмотр ровно в том виде, как пост уйдёт в канал.

    Показывает текст с активной ссылкой «Запишись», картинку, канал и локацию,
    замечания warning, пометку 18+ отдельной строкой и режим сухого прогона.
    """
    text = ensure_age_marker_last(str(getattr(draft, "text", "") or ""))
    steps = tuple(steps) or plan_steps(
        text, has_photo=photo is not None
    )
    visible_parts = [prepare_for_send(step.text)[0] for step in steps if step.text]
    body = "\n\n".join(part for part in visible_parts if part)
    location_id = str(getattr(draft, "location_id", "") or "")
    lines = [
        "Предпросмотр публикации в Telegram-канал",
        f"Канал: «{channel.title}» ({channel.masked_id})",
        f"Локация: {LOCATION_NAMES.get(location_id, location_id or 'не выбрана')}",
        "",
        "Текст, как он уйдёт в канал:",
        body or "—",
    ]
    if photo is not None:
        lines.append(f"Картинка: {Path(photo).name}")
    else:
        lines.append("Картинка: нет (пост без картинки)")
    if len(steps) > 1:
        lines.append(
            f"Длинный текст: частей — {len(steps)} "
            f"(подпись к фото ≤ {CAPTION_LIMIT}, сообщение ≤ {MESSAGE_LIMIT})."
        )
    _, entities = prepare_for_send(text)
    seen_urls: set[str] = set()
    for entity in entities:
        url = str(entity.get("url", "") or "")
        if entity.get("type") == "text_link" and url and url not in seen_urls:
            seen_urls.add(url)
            lines.append(f"Активная ссылка «{BOOKING_WORD}»: {url}")
    if text.splitlines() and text.splitlines()[-1].strip() == AGE_MARKER:
        lines.append(f"Пометка 18+: да (последняя строка текста — {AGE_MARKER})")
    warnings = report_warnings(report)
    if warnings:
        lines.append("Замечания (warning):")
        lines.extend(
            f"- {getattr(issue, 'message', '')}" for issue in warnings[:10]
        )
    if post_format_of(draft) == STORY_FORMAT_BOTH:
        lines.append(
            "Сторис не публикуется автоматически: картинка и подпись — для "
            "ручной выкладки."
        )
    for note in extra_notes:
        if str(note).strip():
            lines.append(str(note).strip())
    if existing is not None and existing.status == PUBLICATION_STATUS_PARTIAL:
        lines.append(
            "Уже отправлено частично: "
            f"{existing.description} Повтор уйдёт только недостающее."
        )
    if dry_run:
        lines.append(
            "Режим: сухой прогон (PUBLISH_DRY_RUN=true) — в канал ничего не уйдёт."
        )
    lines.extend(["", "Подтвердите публикацию кнопкой «Опубликовать сейчас»."])
    return "\n".join(lines)


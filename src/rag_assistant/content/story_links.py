"""Активные области сторис на карточке «Свободные окошки» (запуск 14).

Картинка сама не кликается. Строки телефона, Telegram и онлайн-записи внизу
карточки остаются текстом, а бот сохраняет для них прямоугольные области (доли
0..1 от размера картинки) и ссылки в черновике поста. Администратор ставит на
эти строки стикеры «Ссылка» в редакторе сторис (нужен Premium), будущая
автопубликация возьмёт области из черновика.

Источники значений жёстко ограничены:

* телефон, Telegram и ссылка онлайн-записи — только строки контактов карточки,
  которые собраны из профиля локации (лист «01_Профиль бизнеса»,
  :func:`rag_assistant.content.facts.collect_profile`);
* необязательные переопределения — ``STORY_LINK_BOOKING_<LOCATION_ID>`` и
  ``STORY_LINK_TELEGRAM_<LOCATION_ID>``;
* схема ссылки телефона — ``STORY_PHONE_LINK_MODE`` (tel / tme / none).

Ни телефонов, ни ссылок, ни ``@username`` в коде нет: всё приходит из профиля
и настроек.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from .. import config
from .contacts import first_phone, normalize_telegram

KIND_PHONE = "phone"
KIND_TELEGRAM = "telegram"
KIND_BOOKING = "booking"
KINDS = (KIND_PHONE, KIND_TELEGRAM, KIND_BOOKING)
# Подписи областей в черновике (JSON) и в сообщении бота.
KIND_LABELS = {
    KIND_PHONE: "Телефон",
    KIND_TELEGRAM: "Telegram",
    KIND_BOOKING: "Онлайн-запись",
}
KIND_MENTIONS = {
    KIND_PHONE: "телефон",
    KIND_TELEGRAM: "Telegram",
    KIND_BOOKING: "онлайн-запись",
}
# Подписи строк блока контактов → вид области. Порядок важен: проверяем префикс.
LINE_PREFIXES = (
    ("Телефон:", KIND_PHONE),
    ("Telegram:", KIND_TELEGRAM),
    ("Онлайн-запись:", KIND_BOOKING),
    ("Запишись:", KIND_BOOKING),
)
STORY_LINKS_HINT = (
    "Чтобы строки были активными, добавьте в редакторе сторис стикеры "
    "«Ссылка» (нужен Premium) на строки: {kinds}."
)
STORY_LINKS_HEADER = "Ссылки для копирования:"
STORY_ACCOUNT_LINE = "Аккаунт для публикации: {account}"
TELEGRAM_URL_PREFIX = "https://t.me/"
_TME_LINK = re.compile(
    r"(?i)^(?:https?://)?(?:t\.me|telegram\.me)/(?:@)?([A-Za-z0-9_]+)$"
)
_SITE_LINK = re.compile(r"(?i)^(?:https?://|www\.)[^\s<>\"']+$")


def contact_line_kind(line: object) -> str:
    """Вид строки контактов карточки: ``phone``/``telegram``/``booking`` или ""."""
    text = " ".join(str(line or "").split())
    for prefix, kind in LINE_PREFIXES:
        if text.startswith(prefix):
            return kind
    return ""


def contact_line_value(line: object) -> str:
    """Значение строки без подписи: «Телефон: …» → номер."""
    text = " ".join(str(line or "").split())
    for prefix, _kind in LINE_PREFIXES:
        if text.startswith(prefix):
            return text[len(prefix) :].strip()
    return text


def phone_digits(value: object) -> str:
    """Цифры первого телефона в формате ``7XXXXXXXXXX`` (иначе "")."""
    phone = first_phone(value)
    if not phone:
        return ""
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 11 and digits.startswith("8"):
        return "7" + digits[1:]
    if len(digits) == 11 and digits.startswith("7"):
        return digits
    if len(digits) == 10:
        return "7" + digits
    return ""


def phone_url(value: object, mode: str | None = None) -> str:
    """Ссылка на первый телефон по схеме ``STORY_PHONE_LINK_MODE`` (или "")."""
    resolved = str(mode or config.story_phone_link_mode()).strip().lower()
    digits = phone_digits(value)
    if not digits:
        return ""
    if resolved == "tel":
        return f"tel:+{digits}"
    if resolved == "tme":
        return f"{TELEGRAM_URL_PREFIX}+{digits}"
    return ""


def telegram_url(value: object) -> str:
    """Ссылка Telegram: ``@username`` или ``t.me/…`` → ``https://t.me/username``."""
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    match = _TME_LINK.match(text)
    if match is not None:
        return f"{TELEGRAM_URL_PREFIX}{match.group(1)}"
    username = normalize_telegram(text)
    if username:
        return f"{TELEGRAM_URL_PREFIX}{username.lstrip('@')}"
    return ""


def booking_url(value: object) -> str:
    """Ссылка онлайн-записи из профиля: только http(s)-ссылка, иначе ""."""
    text = " ".join(str(value or "").replace("\u00a0", " ").split())
    text = text.rstrip(".,);")
    if not text or not _SITE_LINK.match(text):
        return ""
    if text.lower().startswith("www."):
        return f"https://{text}"
    return text


def story_links_enabled(location_id: object) -> bool:
    """True, если для локации включены активные области (``STORY_LINK_LOCATIONS``)."""
    return config.story_link_enabled(str(location_id or ""))


def story_link_urls(
    contact_lines: Iterable[object],
    *,
    location_id: object = "",
    phone_mode: str | None = None,
) -> dict[str, str]:
    """Ссылки активных строк карточки: ``{kind: url}`` (нет данных — нет ключа).

    Значения берутся из строк контактов (они собраны из профиля локации) и из
    переопределений ``STORY_LINK_BOOKING_<LOCATION_ID>`` /
    ``STORY_LINK_TELEGRAM_<LOCATION_ID>``. Если локации нет в
    ``STORY_LINK_LOCATIONS``, ссылки не собираются вовсе.
    """
    code = str(location_id or "").strip()
    if not config.story_link_enabled(code):
        return {}
    values: dict[str, str] = {}
    for line in contact_lines or ():
        kind = contact_line_kind(line)
        if not kind or kind in values:
            continue
        values[kind] = contact_line_value(line)
    urls: dict[str, str] = {}
    if values.get(KIND_PHONE):
        url = phone_url(values[KIND_PHONE], phone_mode)
        if url:
            urls[KIND_PHONE] = url
    telegram_override = config.story_link_override(code, KIND_TELEGRAM)
    telegram = telegram_url(telegram_override) or telegram_url(
        values.get(KIND_TELEGRAM, "")
    )
    if telegram:
        urls[KIND_TELEGRAM] = telegram
    booking_override = config.story_link_override(code, KIND_BOOKING)
    booking = booking_url(booking_override) or booking_url(
        values.get(KIND_BOOKING, "")
    )
    if booking:
        urls[KIND_BOOKING] = booking
    return urls


def link_areas(
    urls: Mapping[str, str],
    boxes: Iterable[tuple],
) -> tuple[dict, ...]:
    """Области сторис из ссылок и прямоугольников: список словарей для черновика.

    ``boxes`` — ``(kind, x, y, width, height)`` в долях 0..1. Порядок kinds
    фиксирован (:data:`KINDS`), чтобы JSON черновика был стабильным.
    """
    by_kind: dict[str, tuple] = {}
    for item in boxes or ():
        kind = str(item[0] or "").strip()
        if kind and kind not in by_kind:
            by_kind[kind] = tuple(item[1:5])
    areas: list[dict] = []
    for kind in KINDS:
        url = str((urls or {}).get(kind, "") or "").strip()
        box = by_kind.get(kind)
        if not url or box is None or len(box) < 4:
            continue
        x, y, width, height = (round(float(value), 4) for value in box[:4])
        areas.append(
            {
                "kind": kind,
                "url": url,
                "label": KIND_LABELS[kind],
                "x": x,
                "y": y,
                "width": width,
                "height": height,
            }
        )
    return tuple(areas)


def missing_link_warnings(
    urls: Mapping[str, str], contact_lines: Iterable[object]
) -> tuple[str, ...]:
    """Предупреждения администратору о строках без активной ссылки.

    Если в профиле нет телефона, Telegram или ссылки онлайн-записи (и
    переопределения тоже нет), область не создаётся. Администратор должен
    знать, почему строка осталась обычным текстом.
    """
    present = {contact_line_kind(line) for line in contact_lines or ()}
    warnings: list[str] = []
    for kind in (KIND_PHONE, KIND_TELEGRAM, KIND_BOOKING):
        if urls.get(kind):
            continue
        if kind == KIND_PHONE and config.story_phone_link_mode() == "none":
            continue
        if kind in present:
            warnings.append(
                f"{KIND_LABELS[kind]}: нет данных для активной ссылки сторис, "
                "строка осталась текстом."
            )
        else:
            warnings.append(
                f"{KIND_LABELS[kind]}: в профиле локации нет данных, "
                "строка и активная область не созданы."
            )
    return tuple(warnings)


def links_instruction(areas: Iterable[Mapping], account: object = "") -> str:
    """Сообщение бота под картинкой сторис: стикеры «Ссылка» и ссылки текстом.

    Обещаний, что строки на картинке кликабельны сами по себе, нет: картинка —
    растровая, активные области появляются только из стикеров Telegram.
    Пустой список областей (локация не настроена) → пустая строка.
    """
    ordered: list[Mapping] = [
        area for area in (areas or ()) if str(area.get("kind", "")) in KIND_LABELS
    ]
    if not ordered:
        return ""
    kinds: list[str] = []
    for area in ordered:
        mention = KIND_MENTIONS[str(area["kind"])]
        if mention not in kinds:
            kinds.append(mention)
    lines = [STORY_LINKS_HINT.format(kinds=", ".join(kinds))]
    lines.append(STORY_LINKS_HEADER)
    for area in ordered:
        label = KIND_LABELS[str(area["kind"])]
        lines.append(f"{label}: {area.get('url', '')}")
    name = " ".join(str(account or "").split())
    if name:
        lines.append(STORY_ACCOUNT_LINE.format(account=name))
    return "\n".join(lines)


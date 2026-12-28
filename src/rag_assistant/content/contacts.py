"""Контакты локации из листа «01_Профиль бизнеса» и контактный блок поста.

Контакты никогда не генерирует модель: адрес, телефон, Telegram и ссылка
онлайн-записи берутся только из профиля локации (метаданные строки листа
«01_Профиль бизнеса», их читает :func:`facts.collect_profile`). Телефоны,
ссылки и ``@username``, которых нет в таблице, из текста удаляются.

Контактный блок добавляется в конец текста поста один раз (перед хештегами
и пометкой 18+), а ссылка записи остаётся простой строкой «Запишись: <url>»:
активную ссылку в Telegram собирает :func:`prepare_for_send` на этапе
отправки (сущность ``text_link``), потому что бот отправляет посты обычным
текстом без ``parse_mode``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..knowledge.locations import location_label
from .facts import Facts, collect_profile
from .place_names import canonical_location_name

ADDRESS_ICON = "📍"
PHONE_ICON = "📞"
TELEGRAM_LABEL = "Telegram"
BOOKING_WORD = "Запишись"
AGE_MARKER = "18+"
DEFAULT_TEXT_LIMIT = 3500
MIN_BODY_CHARS = 20

_PHONE = re.compile(r"(?<!\d)(?:\+\d[\d\s()\-]{8,}\d|8[\d\s()\-]{9,}\d)")
_URL = re.compile(r"(?i)(?:https?://|www\.)[^\s<>\"']+")
_TELEGRAM_URL = re.compile(
    r"(?i)^https?://(?:t\.me|telegram\.me|telegram\.dog)/([A-Za-z0-9_]+)"
)
_USERNAME = re.compile(r"(?<![\w@/])@([A-Za-z][A-Za-z0-9_]{2,})")
_HASHTAG_LINE = re.compile(r"^(?:#[^\s#]+\s*)+$")
_BOOKING_LINE = re.compile(rf"(?<!\w){BOOKING_WORD}:\s*(https?://[^\s<>\"']+)")


@dataclass(frozen=True)
class Contacts:
    """Подтверждённые контакты локации; пустое значение — ``None``."""

    location_id: str = ""
    name: str = ""
    address: str | None = None
    phone: str | None = None
    telegram: str | None = None
    booking_url: str | None = None

    @property
    def has_contacts(self) -> bool:
        """Есть хотя бы один способ связи (телефон, Telegram или ссылка)."""
        return bool(self.phone or self.telegram or self.booking_url)

    @property
    def has_any(self) -> bool:
        return bool(self.name or self.address or self.has_contacts)


def _text(value: object) -> str:
    return " ".join(str(value or "").replace("\u00a0", " ").split())


def _digits(value: object) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _normalize_url(value: object) -> str:
    return _text(value).rstrip(".,);").lower()


def _raw_phone_text(value: object) -> str:
    """Сырое значение телефона: число из таблицы («9853330869.0») → цифры."""
    text = _text(value)
    if re.fullmatch(r"\d+[.,]0+", text):
        text = re.split(r"[.,]", text, 1)[0]
    return text


def phone_key(value: object) -> str:
    """Ключ телефона по цифрам: ведущая 8 → 7, 10 цифр без кода → с 7.

    Так один и тот же номер в любом формате («8 (985)…», «+7 985…»,
    «9853330869») даёт один ключ ``79853330869``.
    """
    digits = _digits(_raw_phone_text(value))
    if len(digits) == 11 and digits.startswith("8"):
        return "7" + digits[1:]
    if len(digits) == 10:
        return "7" + digits
    return digits


def format_phone(value: object) -> str | None:
    """Телефон для показа: российский → «+7 (985) 333-08-69», иначе как в таблице.

    Пустое значение → ``None``. Нероссийские номера (другая длина или код)
    не искажаются и остаются как в таблице.
    """
    raw = _raw_phone_text(value)
    if not raw:
        return None
    digits = _digits(raw)
    if raw.startswith("+") and not digits.startswith("7"):
        # Явный иностранный код страны (например, «+49 …») не трогаем.
        return raw
    if len(digits) in {10, 11}:
        key = phone_key(digits)
        if len(key) == 11 and key.startswith("7"):
            return f"+7 ({key[1:4]}) {key[4:7]}-{key[7:9]}-{key[9:11]}"
    return raw


def first_phone(value: object) -> str | None:
    """Первый телефон из значения профиля: несколько номеров — берём первый.

    В профиле номер может лежать числом с «.0» (``9853330869.0``), а несколько
    номеров — через запятую, точку с запятой или «/». Активной областью сторис
    становится только первый номер: второй и остальные остаются текстом, чтобы
    бот не выдумывал ссылку. Пустое значение → ``None``.
    """
    raw = _raw_phone_text(value)
    if not raw:
        return None
    head = _raw_phone_text(re.split(r"[,;/]|\s+или\s+", raw, maxsplit=1)[0].strip())
    match = _PHONE.search(head) or _PHONE.search(raw)
    if match is not None:
        return match.group(0).strip()
    return head or raw


def display_phone(value: object) -> str:
    """Телефон для текста промпта: без кода страны — форматируем, готовый — как есть."""
    raw = _raw_phone_text(value)
    if not raw:
        return ""
    if re.search(r"[+\s()\-]", raw):
        return raw
    return format_phone(raw) or raw


def _utf16_length(value: str) -> int:
    """Длина строки в единицах UTF-16: так Telegram считает offset сущностей."""
    return len(str(value or "").encode("utf-16-le")) // 2


def visible_text(text: str) -> str:
    """Видимый текст после отправки: ``Запишись: <url>`` → ``Запишись``.

    Ссылка записи живёт в тексте, но в Telegram она превращается в сущность
    ``text_link``, поэтому лимиты длины считаются по видимому тексту.
    """
    return _BOOKING_LINE.sub(BOOKING_WORD, str(text or ""))


def visible_length(text: str) -> int:
    """Длина видимого текста (URL за словом «Запишись» не считается)."""
    return len(visible_text(text))


def normalize_telegram(value: object) -> str | None:
    """Приводит Telegram к ``@username``; ссылка ``t.me/…`` тоже понимается."""
    raw = _text(value)
    if not raw:
        return None
    match = _TELEGRAM_URL.match(raw)
    if match is not None:
        raw = match.group(1)
    if raw.startswith("@"):
        raw = raw[1:]
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,}", raw):
        return None
    return f"@{raw}"


def contacts_from_profile(
    location_id: str | None, profile: dict | None
) -> Contacts:
    """Собирает контакты из метаданных профиля; пустые поля остаются ``None``."""
    code = str(location_id or "").strip()
    values = profile or {}
    name = canonical_location_name(code) or location_label(code) or ""
    return Contacts(
        location_id=code,
        name=name,
        address=_text(values.get("address")) or None,
        phone=format_phone(values.get("phone")),
        telegram=normalize_telegram(values.get("telegram")),
        booking_url=_normalize_url(values.get("booking_url")) or None,
    )


def get_contacts(
    location_id: str,
    *,
    facts: Facts | None = None,
    profile: dict | None = None,
) -> Contacts:
    """Контакты локации из профиля бизнеса (через существующий код знаний)."""
    code = str(location_id or "").strip()
    values = profile
    if values is None:
        if facts is not None:
            values = facts.profile
        else:
            values = collect_profile(code)
    return contacts_from_profile(code, values or {})



def _address_in_name(name: str, address: str) -> bool:
    """Адрес уже часть канонического названия (улица и дом совпадают)."""
    if "," not in name:
        return False
    tail = name.split(",", 1)[1]
    words = [
        word for word in re.findall(r"[A-Za-zА-Яа-яЁё\-]+", tail) if len(word) > 3
    ]
    numbers = re.findall(r"\d+", tail)
    normalized = _text(address).lower().replace("ё", "е")
    if not words or not any(word.lower() in normalized for word in words):
        return False
    return all(number in normalized for number in numbers)


def place_line(contacts: Contacts) -> str:
    """Строка места: каноническое название и адрес без дублирования улицы."""
    name = _text(contacts.name)
    address = _text(contacts.address)
    if address and name and _address_in_name(name, address):
        address = ""
    parts = [part for part in (name, address) if part]
    if not parts:
        return ""
    return f"{ADDRESS_ICON} " + ", ".join(parts)


def contact_lines(contacts: Contacts) -> tuple[str, ...]:
    """Строки контактного блока: место, телефон, Telegram, запись."""
    lines: list[str] = []
    place = place_line(contacts)
    if place:
        lines.append(place)
    if contacts.phone:
        lines.append(f"{PHONE_ICON} {contacts.phone}")
    if contacts.telegram:
        lines.append(f"{TELEGRAM_LABEL}: {contacts.telegram}")
    if contacts.booking_url:
        lines.append(f"{BOOKING_WORD}: {contacts.booking_url}")
    return tuple(lines)


def contact_block(contacts: Contacts) -> str:
    """Контактный блок поста (видимый текст, без разметки)."""
    return "\n".join(contact_lines(contacts))


def caption_contact_pieces(contacts: Contacts | None) -> tuple[str, ...]:
    """Контакты для подписи сторис: телефон → Telegram → запись."""
    if contacts is None:
        return ()
    pieces: list[str] = []
    if contacts.phone:
        pieces.append(f"{PHONE_ICON} {contacts.phone}")
    if contacts.telegram:
        pieces.append(f"{TELEGRAM_LABEL}: {contacts.telegram}")
    if contacts.booking_url:
        pieces.append(f"{BOOKING_WORD}: {contacts.booking_url}")
    return tuple(pieces)


def phone_numbers(text: str) -> list[str]:
    """Ключи телефонов в тексте (только цифры, 8… → 7…, 10 цифр → с 7)."""
    return [phone_key(match.group(0)) for match in _PHONE.finditer(str(text or ""))]


def text_has_phone(text: str, phone: str | None) -> bool:
    expected = phone_key(phone)
    return bool(expected) and expected in phone_numbers(text)


def text_has_url(text: str, url: str | None) -> bool:
    target = _normalize_url(url)
    if not target:
        return False
    return any(
        _normalize_url(match.group(0)) == target
        for match in _URL.finditer(str(text or ""))
    )


def text_has_telegram(text: str, telegram: str | None) -> bool:
    """Telegram есть в тексте как @username или ссылка t.me."""
    expected = normalize_telegram(telegram)
    if not expected:
        return False
    value = str(text or "")
    for match in _USERNAME.finditer(value):
        if f"@{match.group(1)}".lower() == expected.lower():
            return True
    for match in _URL.finditer(value):
        telegram_match = _TELEGRAM_URL.match(match.group(0).rstrip(".,);"))
        if (
            telegram_match is not None
            and f"@{telegram_match.group(1)}".lower() == expected.lower()
        ):
            return True
    return False


def contacts_present(text: str, contacts: Contacts) -> bool:
    """Контакты уже в тексте: проверка по телефону, ссылке записи и Telegram."""
    if contacts.phone and text_has_phone(text, contacts.phone):
        return True
    if contacts.booking_url and text_has_url(text, contacts.booking_url):
        return True
    if contacts.telegram and text_has_telegram(text, contacts.telegram):
        return True
    return False



def find_foreign_contacts(text: str, contacts: Contacts) -> list[str]:
    """Телефоны, ссылки и @username в тексте, которых нет в таблице профиля."""
    value = str(text or "")
    allowed_phones = {phone_key(contacts.phone)} if contacts.phone else set()
    allowed_urls = (
        {_normalize_url(contacts.booking_url)} if contacts.booking_url else set()
    )
    allowed_telegram = normalize_telegram(contacts.telegram) or ""
    foreign: list[str] = []
    for match in _PHONE.finditer(value):
        if phone_key(match.group(0)) not in allowed_phones:
            foreign.append(match.group(0))
    for match in _URL.finditer(value):
        url = match.group(0).rstrip(".,);")
        if _normalize_url(url) in allowed_urls:
            continue
        telegram_match = _TELEGRAM_URL.match(url)
        if (
            telegram_match is not None
            and allowed_telegram
            and f"@{telegram_match.group(1)}".lower() == allowed_telegram.lower()
        ):
            continue
        foreign.append(url)
    for match in _USERNAME.finditer(value):
        username = f"@{match.group(1)}"
        if allowed_telegram and username.lower() == allowed_telegram.lower():
            continue
        foreign.append(username)
    return foreign


def _tidy(text: str) -> str:
    """Убирает следы удаления: двойные пробелы, пустые строки, висячие знаки."""
    lines: list[str] = []
    for line in str(text or "").splitlines():
        cleaned = " ".join(line.split())
        cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
        cleaned = cleaned.strip(" ,;:—-")
        if cleaned:
            lines.append(cleaned)
        elif lines and lines[-1] != "":
            lines.append("")
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def strip_foreign_contacts(
    text: str, contacts: Contacts
) -> tuple[str, tuple[str, ...]]:
    """Удаляет из текста контакты, которых нет в таблице профиля."""
    value = str(text or "")
    if not find_foreign_contacts(value, contacts):
        return value, ()
    fixes: list[str] = []
    allowed_phones = {phone_key(contacts.phone)} if contacts.phone else set()
    allowed_urls = (
        {_normalize_url(contacts.booking_url)} if contacts.booking_url else set()
    )
    allowed_telegram = normalize_telegram(contacts.telegram) or ""

    def replace_phone(match: re.Match[str]) -> str:
        if phone_key(match.group(0)) in allowed_phones:
            return match.group(0)
        fixes.append("Удалён телефон вне таблицы профиля.")
        return ""

    def replace_url(match: re.Match[str]) -> str:
        url = match.group(0).rstrip(".,);")
        if _normalize_url(url) in allowed_urls:
            return match.group(0)
        telegram_match = _TELEGRAM_URL.match(url)
        if (
            telegram_match is not None
            and allowed_telegram
            and f"@{telegram_match.group(1)}".lower() == allowed_telegram.lower()
        ):
            return match.group(0)
        fixes.append("Удалена ссылка вне таблицы профиля.")
        return ""

    def replace_username(match: re.Match[str]) -> str:
        username = f"@{match.group(1)}"
        if allowed_telegram and username.lower() == allowed_telegram.lower():
            return match.group(0)
        fixes.append("Удалён Telegram вне таблицы профиля.")
        return ""

    value = _PHONE.sub(replace_phone, value)
    value = _URL.sub(replace_url, value)
    value = _USERNAME.sub(replace_username, value)
    return _tidy(value), tuple(dict.fromkeys(fixes))


def _split_tail(text: str) -> tuple[str, list[str]]:
    """Отделяет хвост из хештегов и пометки 18+ (18+ остаётся последней)."""
    lines = str(text or "").rstrip().splitlines()
    tail: list[str] = []
    while lines:
        stripped = lines[-1].strip()
        if not stripped:
            lines.pop()
            continue
        if stripped == AGE_MARKER or _HASHTAG_LINE.match(stripped):
            tail.insert(0, stripped)
            lines.pop()
            continue
        break
    return "\n".join(lines).rstrip(), tail


def _compose(body: str, block: str, tail: list[str]) -> str:
    parts = [part for part in (body.strip(), block.strip(), "\n".join(tail)) if part]
    return "\n\n".join(parts)


def _shrink_body(body: str, block: str, tail: list[str], limit: int) -> str:
    """Сокращает основной текст (абзацы без контактов), блок не трогает."""
    paragraphs = [part for part in re.split(r"\n\s*\n", body) if part.strip()]
    while (
        len(paragraphs) > 1
        and visible_length(_compose("\n\n".join(paragraphs), block, tail)) > limit
    ):
        paragraphs.pop()
    while paragraphs and (
        visible_length(_compose("\n\n".join(paragraphs), block, tail)) > limit
    ):
        sentences = re.split(r"(?<=[.!?…])\s+", paragraphs[-1])
        if len(sentences) <= 1:
            break
        sentences.pop()
        paragraphs[-1] = " ".join(sentences).strip()
    return "\n\n".join(paragraphs)


def append_contact_block(
    text: str,
    contacts: Contacts | None,
    *,
    limit: int | None = DEFAULT_TEXT_LIMIT,
) -> tuple[str, bool]:
    """Добавляет контактный блок один раз, перед хештегами и пометкой 18+.

    Возвращает (новый текст, добавлен ли блок). Если контакты уже есть в
    тексте (например, «Свободные окошки» вывели их из профиля), блок не
    дублируется. При ограничении длины сокращается основной текст, блок
    остаётся целиком.
    """
    value = str(text or "").rstrip()
    if contacts is None or not contacts.has_any:
        return value, False
    if contacts_present(value, contacts):
        return value, False
    block = contact_block(contacts)
    if not block:
        return value, False
    body, tail = _split_tail(value)
    candidate = _compose(body, block, tail)
    # Лимит считается по видимому тексту: «Запишись: <url>» уйдёт в сущность.
    if limit is not None and visible_length(candidate) > limit:
        if visible_length(block) > limit:
            # Блок не помещается даже отдельно: контакты не обрезаем.
            return candidate, True
        body = _shrink_body(body, block, tail, limit)
        candidate = _compose(body, block, tail)
    return candidate, True


def profile_lines(facts: Facts | None) -> list[str]:
    """Адрес и способы записи из подтверждённого профиля (общий хелпер)."""
    if facts is None:
        return []
    profile = facts.profile or {}
    lines: list[str] = []
    address = _text(profile.get("address"))
    if address:
        lines.append(f"Адрес: {address}.")
    parts: list[str] = []
    phone = format_phone(profile.get("phone")) or ""
    if phone:
        parts.append(f"по телефону {phone}")
    telegram = _text(profile.get("telegram"))
    if telegram:
        parts.append(f"в Telegram {telegram}")
    booking = _text(profile.get("booking_url"))
    if booking:
        parts.append(f"через онлайн-запись {booking}")
    if parts:
        lines.append("Записаться можно " + ", ".join(parts) + ".")
    return lines


def prepare_for_send(text: str) -> tuple[str, tuple[dict, ...]]:
    """Готовит текст к отправке: «Запишись: <url>» → «Запишись» + text_link.

    Бот отправляет посты обычным текстом (без ``parse_mode``), поэтому
    активная ссылка собирается сущностью ``text_link`` на этапе отправки.
    ``offset`` и ``length`` считаются в единицах UTF-16, как требует Bot API.
    """
    value = str(text or "")
    entities: list[dict] = []
    result = ""
    position = 0
    for match in _BOOKING_LINE.finditer(value):
        url = match.group(1).rstrip(".,);")
        if not url:
            continue
        result += value[position : match.start()]
        offset = _utf16_length(result)
        result += BOOKING_WORD
        entities.append(
            {
                "type": "text_link",
                "offset": offset,
                "length": _utf16_length(BOOKING_WORD),
                "url": url,
            }
        )
        # Хвостовая пунктуация после ссылки остаётся в тексте.
        position = match.start(1) + len(url)
    result += value[position:]
    return result, tuple(entities)

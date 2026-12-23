"""Политика «реклама алкоголя в публичных текстах» (38-ФЗ ст. 21).

Политика включается только при явно заданной переменной ``ALCOHOL_POLICY``:

- ``soft`` — алкогольные упоминания вырезаются и дают error; безалкогольное
  пиво с явной пометкой разрешено, но требует проверки человеком;
- ``block`` — вырезается и безалкогольное пиво;
- ``warn`` — ничего не вырезается, только предупреждения (после решения юриста).

Без переменной поведение прежнее: фильтрация не применяется.
"""

from __future__ import annotations

import os
import re

ALCOHOL_POLICY_ENV = "ALCOHOL_POLICY"
MODE_OFF = ""
MODE_SOFT = "soft"
MODE_BLOCK = "block"
MODE_WARN = "warn"
VALID_MODES = (MODE_SOFT, MODE_BLOCK, MODE_WARN)

UNSET_WARNING = "ALCOHOL_POLICY не задан: реклама алкоголя не фильтруется"
ALCOHOL_REMOVED_NOTE = (
    "Удалены упоминания алкоголя (реклама алкоголя в интернете запрещена, "
    "38-ФЗ ст. 21)."
)
ALCOHOL_TOPIC_MESSAGE = (
    "Тема связана с рекламой алкоголя. Выберите другую тему "
    "(безалкогольные напитки, закуски, магазин в целом)."
)
NON_ALCOHOLIC_BEER_MESSAGE = (
    "Проверьте, что объект рекламы — безалкогольный продукт (≤0,5%), "
    "пометка видна в тексте и на картинке"
)

# Сильные признаки безалкогольного продукта. «Алкоголь 0» сам по себе
# слабее: он не легализует алкогольный продукт (пометка может быть уловкой).
_STRONG_NON_ALCOHOLIC = re.compile(
    r"безалкогольн|б\s*/\s*а|(?<!\d)0\s*[,.]\s*0|(?<!\d)0\s*%",
    re.IGNORECASE,
)
_WEAK_NON_ALCOHOLIC = re.compile(r"алкоголь\s*0(?!\s*[,.]\s*\d)", re.IGNORECASE)

# Корни признаков алкоголя. Для обычного текста — с границей слова, чтобы
# «ромашка» и «ромб» не считались ромом.
_TEXT_ROOTS = (
    (r"пив", "пив"),
    (r"пенн", "пенн"),
    (r"эль(?:я|ю|ем|е)?(?![а-яёa-z])", "эль"),
    (r"лагер(?:а|у|ом|е|ы|ов|ами|ах)?(?![а-яёa-z])", "лагер"),
    (r"портер\w*(?![а-яёa-z])", "портер"),
    (r"стаут\w*(?![а-яёa-z])", "стаут"),
    (r"ipa(?![a-zа-яё])", "ipa"),
    (r"вин(?:о|а|у|ом|е|ой|ою)(?![а-яёa-z])", "вино"),
    (r"винн\w*", "винн"),
    (r"шампанск\w*", "шампанск"),
    (r"игрист\w*", "игрист"),
    (r"сидр\w*", "сидр"),
    (r"медовух\w*", "медовух"),
    (r"водк\w*", "водк"),
    (r"виски", "виски"),
    (r"коньяк\w*", "коньяк"),
    (r"(?<![а-яёa-z])ром(?:а|у|ом|е)?(?![а-яёa-z])", "ром"),
    (r"(?<![а-яёa-z])джин(?:а|у|ом|е)?(?![а-яёa-z])", "джин"),
    (r"текил\w*", "текил"),
    (r"лик(?:ё|е)р\w*", "ликёр"),
    (r"настойк\w*", "настойк"),
    (r"самогон\w*", "самогон"),
    (r"бренди", "бренди"),
    (r"алкогол\w*", "алкогол"),
    (r"спиртн\w*", "спиртн"),
    (r"крепк\w*\s+напит\w*", "крепкий напиток"),
)
_TEXT_PATTERNS = tuple(
    (re.compile(pattern, re.IGNORECASE), label)
    for pattern, label in _TEXT_ROOTS
)
# Для хештегов границы слова нет: #РазливноеПиво — единый токен.
_SUBSTRING_ROOTS = (
    "пив",
    "пенн",
    "эль",
    "лагер",
    "портер",
    "стаут",
    "ipa",
    "вино",
    "винн",
    "шампанск",
    "игрист",
    "сидр",
    "медовух",
    "водк",
    "виски",
    "коньяк",
    "текил",
    "ликёр",
    "ликер",
    "настойк",
    "самогон",
    "бренди",
    "алкогол",
    "спиртн",
)
_PAIRING_BEER = re.compile(
    r"разливн\w*[^.!?]{0,40}?пив|пив[^.!?]{0,40}?разливн\w*",
    re.IGNORECASE,
)
_SENTENCE_SEPARATOR = re.compile(r"(?<=[.!?…])\s+")
_LIST_MARKER = re.compile(r"\d{1,2}[.)]")
_PERCENT = re.compile(r"(?<![\d,.])(\d+(?:[.,]\d+)?)\s*%")
_ALKOHOL_PERCENT = re.compile(r"алк\.?\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE)
_WORD = re.compile(r"[0-9a-zа-яё]{4,}")
_GENERIC_PRODUCT_WORDS = frozenset(
    {"пиво", "пивной", "пивная", "пивное", "напиток", "напитки", "разлив", "разливное", "разливной"}
)



def policy_mode() -> str:
    """Текущий режим политики; пустая строка — политика отключена."""
    value = os.getenv(ALCOHOL_POLICY_ENV, "").strip().lower()
    return value if value in VALID_MODES else MODE_OFF


def policy_configured() -> bool:
    """Переменная ALCOHOL_POLICY задана (даже неверным значением)."""
    return bool(os.getenv(ALCOHOL_POLICY_ENV, "").strip())


def policy_active() -> bool:
    return bool(policy_mode())


def startup_warning() -> str:
    """Предупреждение для лога при старте бота (или пустая строка)."""
    raw = os.getenv(ALCOHOL_POLICY_ENV, "").strip().lower()
    if not raw:
        return UNSET_WARNING
    if raw not in VALID_MODES:
        return (
            f"ALCOHOL_POLICY={raw!r} не распознан: "
            "реклама алкоголя не фильтруется"
        )
    return ""


def normalize(text: object) -> str:
    return " ".join(str(text or "").lower().replace("ё", "е").split())


def _masked(text: str) -> str:
    """Убирает сильные и слабые безалкогольные пометки перед поиском корней."""
    value = _WEAK_NON_ALCOHOLIC.sub(" ", text)
    return _STRONG_NON_ALCOHOLIC.sub(" ", value)


def non_alcoholic_strong(text: object) -> bool:
    return bool(_STRONG_NON_ALCOHOLIC.search(str(text or "")))


def non_alcoholic_weak(text: object) -> bool:
    return bool(_WEAK_NON_ALCOHOLIC.search(str(text or "")))


def find_markers(text: object) -> tuple[str, ...]:
    """Корни-признаки алкоголя в обычном тексте (с границами слов)."""
    value = _masked(str(text or ""))
    found: list[str] = []
    for pattern, label in _TEXT_PATTERNS:
        if pattern.search(value) and label not in found:
            found.append(label)
    if _PAIRING_BEER.search(value) and "разливн+пив" not in found:
        found.append("разливн+пив")
    return tuple(found)


def hashtag_markers(tag: object) -> tuple[str, ...]:
    """Корни-признаки алкоголя в хештеге (#РазливноеПиво)."""
    value = _masked(str(tag or "").lstrip("#").lower())
    found = [root for root in _SUBSTRING_ROOTS if root in value]
    if re.search(r"ром(?![а-яёa-z])", value):
        found.append("ром")
    if re.search(r"джин(?!с)", value):
        found.append("джин")
    return tuple(dict.fromkeys(found))


def is_alcohol_hashtag(tag: object) -> bool:
    if non_alcoholic_strong(tag):
        return False
    return bool(hashtag_markers(tag))


def known_alcohol_names(products) -> tuple[str, ...]:
    """Названия и брендовые токены подтверждённых алкогольных товаров."""
    names: list[str] = []
    for row in products or ():
        if not product_is_alcohol(row):
            continue
        name = normalize(row.get("entity_name", ""))
        if name and name not in names:
            names.append(name)
        for token in _WORD.findall(name):
            if token not in _GENERIC_PRODUCT_WORDS and token not in names:
                names.append(token)
    return tuple(names)


def _known_name_hit(text: str, known_names) -> bool:
    value = normalize(text)
    if not value:
        return False
    return any(name and name in value for name in known_names or ())


def classify(text: object, known_names=()) -> str:
    """Класс фрагмента: ``none`` / ``alcohol`` / ``non_alcoholic``."""
    value = str(text or "")
    if not value.strip():
        return "none"
    markers = find_markers(value)
    if _known_name_hit(value, known_names):
        return "alcohol"
    if not markers:
        # «Алкоголь 0» без сильной пометки — это упоминание алкоголя.
        if non_alcoholic_weak(value) and not non_alcoholic_strong(value):
            return "alcohol"
        return "none"
    if non_alcoholic_strong(value):
        return "non_alcoholic"
    return "alcohol"


def alcohol_sentences(text: object, known_names=()) -> tuple[tuple[str, str], ...]:
    """Предложения с признаками алкоголя и их класс."""
    result: list[tuple[str, str]] = []
    for line in str(text or "").strip().split("\n"):
        for sentence in _SENTENCE_SEPARATOR.split(line):
            stripped = sentence.strip()
            if not stripped:
                continue
            state = classify(stripped, known_names)
            if state != "none":
                result.append((stripped, state))
    return tuple(result)


def clean_text(
    text: object,
    mode: str,
    known_names=(),
) -> tuple[str, int]:
    """Удаляет алкогольные предложения (soft/block); warn не трогает."""
    if mode not in (MODE_SOFT, MODE_BLOCK):
        return str(text or ""), 0
    removed = 0
    kept_lines: list[str] = []
    for line in str(text or "").strip().split("\n"):
        kept: list[str] = []
        pending_marker = ""
        for sentence in _SENTENCE_SEPARATOR.split(line):
            stripped = sentence.strip()
            if not stripped:
                continue
            if _LIST_MARKER.fullmatch(stripped):
                pending_marker = f"{pending_marker} {stripped}".strip()
                continue
            candidate = (
                f"{pending_marker} {stripped}".strip()
                if pending_marker
                else stripped
            )
            pending_marker = ""
            state = classify(candidate, known_names)
            if state == "alcohol" or (
                state == "non_alcoholic" and mode == MODE_BLOCK
            ):
                removed += 1
                continue
            kept.append(candidate)
        if kept:
            kept_lines.append(" ".join(kept))
    return "\n".join(kept_lines).strip(), removed


def hashtag_allowed(tag: object, post_text: object, mode: str) -> bool:
    """Алкогольный хештег допустим только с явной безалкогольной пометкой."""
    if mode not in (MODE_SOFT, MODE_BLOCK):
        return True
    if not is_alcohol_hashtag(tag):
        return True
    if mode == MODE_BLOCK:
        return False
    return non_alcoholic_strong(post_text)


def strength_percent(value: object) -> float | None:
    """Крепость из «Крепость/IBU»: максимум процентов или «алк. 0,45»."""
    text = str(value or "").replace(",", ".")
    numbers = [float(match.group(1)) for match in _PERCENT.finditer(text)]
    if not numbers:
        numbers = [
            float(match.group(1)) for match in _ALKOHOL_PERCENT.finditer(text)
        ]
    return max(numbers) if numbers else None


def product_is_alcohol(row: dict) -> bool:
    """Товар алкогольный: крепость > 0,5% или словарь по названию/категории."""
    strength = strength_percent(
        row.get("alcohol_strength") or row.get("strength") or ""
    )
    if strength is not None:
        return strength > 0.5
    text = " ".join(
        str(row.get(key, ""))
        for key in ("entity_name", "category", "producer")
    )
    return classify(text) == "alcohol"


def promotion_is_alcohol(row: dict) -> bool:
    """Акция про алкоголь: название, условия или ограничения."""
    text = " ".join(
        str(row.get(key, ""))
        for key in ("entity_name", "conditions", "restrictions")
    )
    return classify(text) == "alcohol"


def topic_is_alcohol(row: dict) -> bool:
    text = " ".join(
        str(row.get(key, ""))
        for key in ("entity_name", "category", "notes")
    )
    return classify(text) == "alcohol"

    return tuple(result)

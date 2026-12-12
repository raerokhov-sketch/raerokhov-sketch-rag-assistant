"""Сверка названий товаров и услуг с полем entity_name базы знаний."""

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .safety import Issue

ENTITY_LINE_MARKER = "ИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ:"
_PUNCTUATION = re.compile(r"[«»\"'`.,:;!?()\[\]{}—–-]+")
_WORD = re.compile(r"[А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z\-]{3,}")
_WORD_SPLIT = re.compile(r"[^0-9a-zа-я]+")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_LIST_MARKER = re.compile(r"\d{1,2}[.)]")
# Корни товарных слов, которые часто появляются в галлюцинациях модели.
PRODUCT_ROOTS = (
    "сельд",
    "арахис",
    "креветк",
    "фисташк",
    "сухарик",
    "чипс",
    "кальмар",
    "таранк",
    "скумбри",
    "икр",
    "колбас",
    "шоколад",
    "конфет",
    "зефир",
    "мармелад",
    "вафл",
    "попкорн",
    "семечк",
    "орешк",
    "варень",
    "квас",
    "морс",
    "паштет",
    "оливк",
    "маслин",
    "веник",
)
# Окончания русских слов: нужны, чтобы сравнивать названия в падежах.
_ENDINGS = (
    "ого",
    "его",
    "ому",
    "ему",
    "ыми",
    "ими",
    "ами",
    "ями",
    "ией",
    "иях",
    "иям",
    "ах",
    "ях",
    "ам",
    "ям",
    "ов",
    "ев",
    "ой",
    "ей",
    "ом",
    "ем",
    "им",
    "ым",
    "ий",
    "ый",
    "ая",
    "ое",
    "ые",
    "ую",
    "юю",
    "ия",
    "ье",
    "ью",
    "и",
    "ы",
    "а",
    "я",
    "у",
    "ю",
    "е",
    "о",
    "ь",
)


@dataclass(frozen=True)
class EntityResult:
    """Результат сверки названий."""

    text: str
    fixes: tuple[str, ...] = ()
    issues: tuple = ()
    replaced: tuple[tuple[str, str], ...] = field(default_factory=tuple)


def normalize_name(value: str) -> str:
    """Нормализует название: регистр, ё, кавычки, пунктуация, пробелы."""
    text = str(value or "").lower().replace("ё", "е").replace("\u00a0", " ")
    text = _PUNCTUATION.sub(" ", text)
    return " ".join(text.split())


def _words(value: str) -> list[str]:
    """Слова названия в нормализованном виде."""
    return [word for word in _WORD_SPLIT.split(normalize_name(value)) if word]


# Слова CTA и вежливых фраз: кавычки вокруг них — не название товара.
_CTA_WORDS = frozenset(
    {
        "приходите",
        "приезжайте",
        "заходите",
        "загляните",
        "заезжайте",
        "записывайтесь",
        "забронируйте",
        "звоните",
        "пишите",
        "делитесь",
        "выбирайте",
        "пробуйте",
        "уточняйте",
        "уточните",
        "ждем",
    }
)


def is_phrase_not_name(value: str) -> bool:
    """True для CTA-фраз и предложений: это не название товара или услуги."""
    text = str(value or "").strip()
    if not text:
        return True
    if any(marker in text for marker in "!?") or text.endswith("."):
        return True
    words = _words(text)
    if not words:
        return True
    return any(word in _CTA_WORDS for word in words)


def _stem(word: str) -> str:
    """Грубая основа слова: убирает падежное окончание."""
    if len(word) <= 4:
        return word
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word


def _common_prefix(first: str, second: str) -> int:
    limit = min(len(first), len(second))
    index = 0
    while index < limit and first[index] == second[index]:
        index += 1
    return index


def words_match(first: str, second: str) -> bool:
    """Совпадают ли слова с учётом падежных окончаний."""
    if not first or not second:
        return False
    if first == second:
        return True
    return _stem(first) == _stem(second)


def _sequence_contains(haystack: list[str], needle: list[str]) -> bool:
    """Идут ли слова needle подряд внутри haystack (с учётом основ)."""
    if not needle or len(needle) > len(haystack):
        return False
    for start in range(len(haystack) - len(needle) + 1):
        if all(
            words_match(haystack[start + offset], needle[offset])
            for offset in range(len(needle))
        ):
            return True
    return False


def names_match(first: str, second: str) -> bool:
    """Совпадают ли названия целиком или одно входит в другое подряд."""
    first_words = _words(first)
    second_words = _words(second)
    if not first_words or not second_words:
        return False
    return _sequence_contains(first_words, second_words) or _sequence_contains(
        second_words, first_words
    )


def contains_name(text: str, name: str) -> bool:
    """Встречается ли название в тексте подряд, с учётом падежей."""
    name_words = _words(name)
    if not name_words or not any(len(word) >= 4 for word in name_words):
        return False
    return _sequence_contains(_words(text), name_words)


def _tokens_cover(shorter: list[str], longer: list[str]) -> bool:
    """Все ли слова короткого названия есть в длинном (порядок не важен)."""
    if not shorter or not longer:
        return False
    if not any(len(word) >= 4 for word in shorter):
        return False
    return all(any(words_match(word, item) for item in longer) for word in shorter)


def extract_declared_entities(text: str) -> tuple[list[str], str]:
    """Достаёт список позиций, заявленных моделью, и убирает служебную строку."""
    kept: list[str] = []
    declared: list[str] = []
    for line in text.splitlines():
        if line.strip().upper().startswith(ENTITY_LINE_MARKER):
            payload = line.split(":", 1)[1] if ":" in line else ""
            declared.extend(
                item.strip()
                for item in re.split(r"[|;]", payload)
                if item.strip()
            )
            continue
        kept.append(line)

    cleaned = "\n".join(kept).strip()
    # После склейки предложений маркер может оказаться не в начале строки.
    match = re.search(
        re.escape(ENTITY_LINE_MARKER) + r"\s*([^\n]*)", cleaned, re.IGNORECASE
    )
    if match:
        declared.extend(
            item.strip()
            for item in re.split(r"[|;]", match.group(1))
            if item.strip()
        )
        cleaned = (cleaned[: match.start()] + cleaned[match.end() :]).strip()
    return list(dict.fromkeys(declared)), cleaned


def find_canonical(candidate: str, known_names: list[str]) -> tuple[str, float]:
    """Ищет подтверждённое название и возвращает его с оценкой похожести."""
    normalized = normalize_name(candidate)
    if not normalized:
        return "", 0.0

    candidate_words = _words(candidate)
    best_name = ""
    best_ratio = 0.0
    for name in known_names:
        normalized_name = normalize_name(name)
        if not normalized_name:
            continue
        if normalized == normalized_name:
            return name, 1.0
        name_words = _words(name)
        if names_match(candidate, name):
            return name, 0.95
        if _tokens_cover(candidate_words, name_words) or _tokens_cover(
            name_words, candidate_words
        ):
            return name, 0.92
        ratio = SequenceMatcher(None, normalized, normalized_name).ratio()
        if ratio > best_ratio:
            best_name, best_ratio = name, ratio
    return best_name, best_ratio


def _is_generic(candidate: str, known_names: list[str]) -> bool:
    """True, если слово общее и встречается в нескольких названиях базы."""
    normalized = normalize_name(candidate)
    if not normalized or len(normalized.split()) > 2:
        return False
    words = _words(candidate)
    if not words:
        return False
    matches = 0
    for name in known_names:
        name_words = _words(name)
        if all(any(words_match(word, item) for item in name_words) for word in words):
            matches += 1
    return matches >= 2


def _is_protected(candidate: str, protected: list[str]) -> bool:
    """Названия локаций, контакты и общие слова не являются товарами."""
    candidate_words = _words(candidate)
    if not candidate_words:
        return True
    for item in protected:
        item_words = _words(item)
        if not item_words:
            continue
        if _sequence_contains(item_words, candidate_words):
            return True
        if _sequence_contains(candidate_words, item_words):
            return True
    return False


def replace_unknown_entities(
    text: str,
    known_names: list[str],
    categories: list[str],
    protected: list[str] | None = None,
) -> EntityResult:
    """Сверяет заявленные моделью позиции и помечает неизвестные названия.

    Проверяются только позиции из служебной строки
    ``ИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ:``. Известные названия в падежах приводятся к
    каноническому виду, неизвестные не заменяются случайной позицией каталога,
    а остаются в тексте с замечанием для ручной проверки.
    """
    protected_names = protected or []
    declared, cleaned = extract_declared_entities(text)
    fixes: list[str] = []
    replaced: list[tuple[str, str]] = []
    issues: list[Issue] = []

    for candidate in declared:
        if is_phrase_not_name(candidate):
            continue
        if _is_protected(candidate, protected_names):
            continue
        if _is_generic(candidate, known_names):
            continue
        canonical, ratio = find_canonical(candidate, known_names)
        if canonical and ratio >= 0.9:
            if candidate != canonical:
                pattern = re.compile(re.escape(candidate), re.IGNORECASE)
                if pattern.search(cleaned):
                    cleaned = pattern.sub(canonical, cleaned)
                    fixes.append(
                        f"название «{candidate}» приведено к подтверждённому "
                        f"«{canonical}»"
                    )
            continue

        fixes.append(
            f"название «{candidate}» отсутствует в entity_name базы знаний: "
            "оставлено без изменений (нужен ручной фактчек)"
        )
        severity = "critical" if not known_names and not categories else "warning"
        issues.append(
            Issue(
                code="unknown_entity",
                severity=severity,
                message=(
                    f"Название «{candidate}» не найдено в базе знаний — "
                    "проверьте вручную"
                ),
                fragment=candidate,
            )
        )

    return EntityResult(
        text=cleaned,
        fixes=tuple(fixes),
        issues=tuple(issues),
        replaced=tuple(replaced),
    )


def find_unknown_products(
    text: str,
    known_names: list[str],
    categories: list[str],
) -> list[str]:
    """Ищет товарные слова, которых нет ни в entity_name, ни в категориях."""
    vocabulary = normalize_name(" ".join([*known_names, *categories]))
    unknown: list[str] = []
    for word in _WORD.findall(text):
        normalized = normalize_name(word)
        if len(normalized) < 4:
            continue
        if not any(normalized.startswith(root) for root in PRODUCT_ROOTS):
            continue
        if normalized in vocabulary or normalized[:5] in vocabulary:
            continue
        if normalized not in unknown:
            unknown.append(normalized)
    return unknown


def sanitize_unknown_products(
    text: str,
    known_names: list[str],
    categories: list[str],
) -> EntityResult:
    """Удаляет предложения с неподтверждёнными товарами и объясняет правку.

    Переносы строк сохраняются: пункты списков не склеиваются в одну строку.
    """
    unknown = find_unknown_products(text, known_names, categories)
    if not unknown:
        return EntityResult(text=text)

    kept_lines: list[str] = []
    fixes: list[str] = []
    for line in str(text).split("\n"):
        kept: list[str] = []
        pending_marker = ""
        for sentence in _SENTENCE_SPLIT.split(line):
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
            lowered = candidate.lower()
            matched = next((word for word in unknown if word in lowered), "")
            if matched:
                fixes.append(
                    f"удалено предложение «{candidate}» "
                    f"(товара «{matched}» нет в базе знаний)"
                )
                continue
            kept.append(candidate)
        if kept:
            kept_lines.append(" ".join(kept))

    issues = tuple(
        Issue(
            code="unknown_product",
            severity="warning",
            message=(
                f"В базе знаний нет товара или услуги «{word}» — "
                "упоминание удалено"
            ),
            fragment=word,
        )
        for word in unknown
    )
    return EntityResult(
        text="\n".join(kept_lines).strip(),
        fixes=tuple(fixes),
        issues=issues,
    )

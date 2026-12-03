"""Сверка названий товаров и услуг с полем entity_name базы знаний."""

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .safety import Issue

ENTITY_LINE_MARKER = "ИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ:"
_QUOTED = re.compile(r"[«\"]([^«»\"]{3,80})[»\"]")
_PUNCTUATION = re.compile(r"[«»\"'`.,:;!?()\[\]{}—–-]+")
_WORD = re.compile(r"[А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z\-]{3,}")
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
    return declared, cleaned


def _tokens_cover(shorter: str, longer: str) -> bool:
    """Все слова короткого названия есть в длинном (порядок не важен)."""
    short_tokens = set(shorter.split())
    long_tokens = set(longer.split())
    if not short_tokens or not long_tokens:
        return False
    if len(shorter) < 8 and len(short_tokens) < 2:
        return False
    return short_tokens.issubset(long_tokens)


def find_canonical(candidate: str, known_names: list[str]) -> tuple[str, float]:
    """Ищет подтверждённое название и возвращает его с оценкой похожести."""
    normalized = normalize_name(candidate)
    if not normalized:
        return "", 0.0

    best_name = ""
    best_ratio = 0.0
    for name in known_names:
        normalized_name = normalize_name(name)
        if not normalized_name:
            continue
        if normalized == normalized_name:
            return name, 1.0
        if len(normalized) >= 5 and (
            normalized in normalized_name or normalized_name in normalized
        ):
            return name, max(best_ratio, 0.95)
        if _tokens_cover(normalized, normalized_name) or _tokens_cover(
            normalized_name, normalized
        ):
            return name, max(best_ratio, 0.92)
        ratio = SequenceMatcher(None, normalized, normalized_name).ratio()
        if ratio > best_ratio:
            best_name, best_ratio = name, ratio
    return best_name, best_ratio


def _replacement_for(
    candidate: str,
    known_names: list[str],
    categories: list[str],
) -> str:
    best_name, ratio = find_canonical(candidate, known_names)
    if best_name and ratio >= 0.55:
        return best_name
    if categories:
        normalized = normalize_name(candidate)
        best_category = max(
            categories,
            key=lambda category: SequenceMatcher(
                None, normalized, normalize_name(category)
            ).ratio(),
        )
        return f"раздел «{best_category}»"
    return "подтверждённую позицию из ассортимента"


def _is_generic(candidate: str, known_names: list[str]) -> bool:
    """True, если слово общее и встречается в нескольких названиях базы."""
    normalized = normalize_name(candidate)
    if not normalized or len(normalized.split()) > 2:
        return False
    matches = [
        name for name in known_names if normalized in normalize_name(name)
    ]
    return len(matches) >= 2


def _is_protected(candidate: str, protected: list[str]) -> bool:
    """Названия локаций и контакты не являются товарами или услугами."""
    normalized = normalize_name(candidate)
    if not normalized:
        return True
    for item in protected:
        protected_name = normalize_name(item)
        if protected_name and (
            normalized in protected_name or protected_name in normalized
        ):
            return True
    return False


def replace_unknown_entities(
    text: str,
    known_names: list[str],
    categories: list[str],
    protected: list[str] | None = None,
) -> EntityResult:
    """Заменяет неподтверждённые названия на подтверждённые позиции.

    Проверяются явно заявленные моделью позиции
    (``ИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ:``) и все названия в кавычках.
    Названия локаций и общие слова категорий не заменяются.
    """
    protected_names = protected or []
    declared, cleaned = extract_declared_entities(text)
    fixes: list[str] = []
    replaced: list[tuple[str, str]] = []
    issues: list[Issue] = []

    candidates: list[str] = list(declared)
    candidates.extend(_QUOTED.findall(cleaned))

    for candidate in candidates:
        if _is_protected(candidate, protected_names):
            continue
        if _is_generic(candidate, known_names):
            continue
        canonical, ratio = find_canonical(candidate, known_names)
        if canonical and ratio >= 0.9:
            if candidate != canonical and candidate in cleaned:
                cleaned = cleaned.replace(candidate, canonical)
                fixes.append(
                    f"название «{candidate}» приведено к подтверждённому "
                    f"«{canonical}»"
                )
            continue

        replacement = _replacement_for(candidate, known_names, categories)
        pattern = re.compile(re.escape(candidate), re.IGNORECASE)
        occurrences = len(pattern.findall(cleaned))
        if occurrences:
            cleaned = pattern.sub(replacement, cleaned)
            fixes.append(
                f"название «{candidate}» отсутствует в entity_name базы знаний: "
                f"заменено на {replacement} (причина: нет подтверждённой позиции)"
            )
            replaced.append((candidate, replacement))
        else:
            fixes.append(
                f"позиция «{candidate}» отсутствует в entity_name базы знаний "
                f"и не найдена в тексте; используйте {replacement}"
            )
            replaced.append((candidate, replacement))

        if not known_names and not categories:
            issues.append(
                Issue(
                    code="unknown_entity",
                    severity="critical",
                    message=(
                        f"«{candidate}» нет в базе знаний, подтверждённых "
                        "категорий тоже нет — нужен уточняющий вопрос"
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
    """Удаляет предложения с неподтверждёнными товарами и объясняет правку."""
    unknown = find_unknown_products(text, known_names, categories)
    if not unknown:
        return EntityResult(text=text)

    kept: list[str] = []
    fixes: list[str] = []
    for sentence in re.split(r"(?<=[.!?\n])\s+", text):
        lowered = sentence.lower()
        matched = next((word for word in unknown if word in lowered), "")
        if matched:
            fixes.append(
                f"удалено предложение «{sentence.strip()}» "
                f"(товара «{matched}» нет в базе знаний)"
            )
            continue
        kept.append(sentence)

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
        text=" ".join(kept).strip(),
        fixes=tuple(fixes),
        issues=issues,
    )

"""Проверки безопасности контента: стоп-слова, дисклеймеры, 18+, адрес."""

import re
from dataclasses import dataclass

from ..knowledge.locations import ZH_LOCATIONS, is_salon_location
from . import alcohol

DISCLAIMER = (
    "Предварительная консультация обязательна. Есть противопоказания; "
    "необходимость и частоту процедур определяет специалист."
)
ALCOHOL_MARKER = "18+"
AVAILABILITY_PHRASE = "Наличие уточняйте перед поездкой"
AVAILABILITY_CONFIRMATION_PHRASE = "уточняйте наличие"
PAIRING_WARNING = "нельзя использовать поле «Когда и с чем лучше употреблять»"

SALON_STOP_WORDS = (
    "самый лучший",
    "лучший",
    "№1",
    "единственный",
    "гарантируем результат",
    "100% результат",
    "лечит",
    "лечебный эффект",
    "медицинские услуги",
    "омоложение",
    "навсегда уберём",
    "безопасно для всех",
    # Правило владельца (шаблон T-08 «перемены»): «без гарантий „идеальный цвет“».
    "идеальный цвет",
)
SHOP_STOP_WORDS = (
    "самый лучший",
    "лучший",
    "идеальный",
    "идеально",
    "новинки",
    "в магазине доступны",
    "вечеринка",
    "отдых с пивом",
    "самая свежая рыба",
    "гарантируем",
    "идеальный вечер",
    "расслабление гарантировано",
    "выпейте",
    "отдохните с пивом",
    "попробуй и почувствуй",
    "гарантированное настроение",
)
DISCLAIMER_PROCEDURES = (
    "пилинг",
    "микронидлинг",
    "уход для лица",
    "уход за лицом",
    "уходы для лица",
    "уходовой процедур",
    "массаж лица",
    "массаж тела",
    "чистк лица",
    "чистки лица",
    "чистк спины",
    "чистки спины",
    "аппаратн",
    "прокол ушей",
    # Темы про смену цвета и окрашивание: правило владельца (шаблон T-08
    # «перемены») требует дисклеймер о противопоказаниях.
    "окраш",
    "тониров",
    "мелиров",
    "блонд",
    "смена цвета",
    "цвет волос",
)
# Депиляция — косметическая услуга: дисклеймер только при медицинских
# или категоричных формулировках.
DEPILATION_MARKERS = ("депиляц",)
DEPILATION_RISK_MARKERS = (
    "лечит",
    "лечебный эффект",
    "восстанавливает здоровье",
    "оздоравлива",
    "гарантированный результат",
    "безопасно для всех",
    "навсегда уберём волосы",
    "гарантируем отсутствие раздражения",
)
PRESSURE_MARKERS = (
    "осталось последнее место",
    "осталось последнее",
    "успейте записаться",
    "только сегодня",
    "срочно",
    "последний шанс",
    "успей купить",
    "осталось мало",
    "не упустите",
    "спешите",
    "торопитесь",
    "успей",
)
VISUAL_FORBIDDEN_MARKERS = (
    "до/после",
    "до и после",
    "до—после",
    "фото клиента",
    "фото клиентов",
    "фотографии клиентов",
    "счастливых клиентов",
    "довольных клиентов",
    "отзыв клиента",
    "отзывы клиентов",
    "отзывами клиентов",
    "фото мастера",
    "фото мастеров",
    "фотографии мастеров",
    "фото помещения",
    "фото интерьера",
    "фотографии помещения",
)
SAFE_VISUAL_NOTE = (
    "Визуал: нейтральный фон, текстовый макет или подтверждённый материал "
    "из медиабанка; без фото клиентов и мастеров, без «до/после»."
)
FREE_SLOTS_FORMAT = "Свободные окошки"
FREE_SLOTS_SAFE_PHRASE = "Свободные окна уточняйте у администратора"

ALCOHOL_WORDS = (
    "пиво",
    "сидр",
    "пуаре",
    "медовуха",
    "вино",
    "алкогол",
    "крепость",
    "ipa",
    "лагер",
    "эль",
)
PAIRING_MARKERS = (
    "когда и с чем лучше употреблять",
    "лучше употреблять",
)
FORBIDDEN_LOCATION_CONTEXT = "серпухов"
ALLOWED_SERPUKHOV_PHRASE = "рядом с серпуховом"

_SENTENCE_SEPARATOR = re.compile(r"(?<=[.!?…])\s+")
_LIST_MARKER = re.compile(r"\d{1,2}[.)]")

_PRICE_PATTERN = re.compile(r"\d[\d\s\u00a0]*(?:[.,]\d+)?\s*(?:₽|руб)")


@dataclass(frozen=True)
class Issue:
    """Найденная проблема в тексте."""

    code: str
    severity: str
    message: str
    fragment: str = ""

    @property
    def critical(self) -> bool:
        return self.severity == "critical"


_SERP_ALLOWED = re.compile(
    r"рядом\s+с\s+Серпухов\w*(?:\s*,?\s*за\s+рекой)?", re.IGNORECASE
)
_SERP_PLACE = re.compile(
    r"(?<![а-яa-z])(?:(?:в|во|из|под|г\.?|город[а-яё]*)\s+)?серпухов[а-яё]*",
    re.IGNORECASE,
)
SERPUKHOV_PLACE_PHRASE = "рядом с Серпуховом, за рекой"


def replace_serpukhov_place(text: str) -> tuple[str, list[str]]:
    """Заменяет «Серпухов» как место на «рядом с Серпуховом, за рекой»."""
    value = str(text or "")
    if not value or "серпухов" not in value.lower():
        return value, []
    protected: list[str] = []

    def keep(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"\x00SER{len(protected) - 1}\x00"

    staged = _SERP_ALLOWED.sub(keep, value)
    fixes: list[str] = []

    def replace(_match: re.Match[str]) -> str:
        fixes.append(
            "«Серпухов» как место заменён на "
            f"«{SERPUKHOV_PLACE_PHRASE}»"
        )
        return SERPUKHOV_PLACE_PHRASE

    staged = _SERP_PLACE.sub(replace, staged)
    for index, original in enumerate(protected):
        staged = staged.replace(f"\x00SER{index}\x00", original)
    return staged, fixes


def _stop_words(location_id: str) -> tuple[str, ...]:
    return SALON_STOP_WORDS if is_salon_location(location_id) else SHOP_STOP_WORDS


def _find_word(text: str, word: str) -> str:
    pattern = re.compile(re.escape(word), re.IGNORECASE)
    match = pattern.search(text)
    return match.group(0) if match else ""


def requires_disclaimer(text: str) -> bool:
    """True, если текст требует обязательного дисклеймера.

    Депиляция — косметическая услуга: дисклеймер только при медицинских или
    категоричных формулировках.
    """
    lowered = text.lower()
    if any(procedure in lowered for procedure in DISCLAIMER_PROCEDURES):
        return True
    if any(marker in lowered for marker in DEPILATION_MARKERS) and any(
        risk in lowered for risk in DEPILATION_RISK_MARKERS
    ):
        return True
    return False


def needs_disclaimer(text: str) -> bool:
    """Совместимый псевдоним ``requires_disclaimer``."""
    return requires_disclaimer(text)


def mentions_alcohol(text: str) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in ALCOHOL_WORDS)


def extract_prices(text: str) -> set[str]:
    """Возвращает все числа, рядом с которыми стоит обозначение цены."""
    prices: set[str] = set()
    for match in _PRICE_PATTERN.finditer(text):
        digits = re.sub(r"[^\d]", "", match.group(0))
        if digits:
            prices.add(digits)
    return prices


def check_text(text: str, *, location_id: str) -> list[Issue]:
    """Проверяет текст публикации и возвращает список проблем."""
    issues: list[Issue] = []
    lowered = text.lower()

    for word in _stop_words(location_id):
        fragment = _find_word(text, word)
        if fragment:
            issues.append(
                Issue(
                    code="stop_word",
                    severity="critical",
                    message=f"Запрещённая формулировка «{word}»",
                    fragment=fragment,
                )
            )

    for marker in PAIRING_MARKERS:
        if marker in lowered:
            issues.append(
                Issue(
                    code="pairing_leak",
                    severity="critical",
                    message=PAIRING_WARNING,
                    fragment=marker,
                )
            )

    if location_id in ZH_LOCATIONS:
        stripped = lowered.replace(ALLOWED_SERPUKHOV_PHRASE, "")
        if FORBIDDEN_LOCATION_CONTEXT in stripped:
            issues.append(
                Issue(
                    code="forbidden_location",
                    severity="critical",
                    message=(
                        "«Серпухов» нельзя указывать как место расположения магазина. "
                        "Допустимо только «рядом с Серпуховом, за рекой»."
                    ),
                    fragment="Серпухов",
                )
            )
        if mentions_alcohol(text) and ALCOHOL_MARKER not in text:
            issues.append(
                Issue(
                    code="alcohol_marker",
                    severity="warning",
                    message="Для алкогольной продукции нужна пометка 18+",
                )
            )
        availability = ("в наличии", "есть в наличии", "есть сегодня")
        if (
            any(phrase in lowered for phrase in availability)
            and "уточня" not in lowered
        ):
            issues.append(
                Issue(
                    code="unverified_availability",
                    severity="warning",
                    message=(
                        "Наличие товара не подтверждено в базе: нужна формулировка "
                        f"«{AVAILABILITY_PHRASE}»"
                    ),
                )
            )

    if needs_disclaimer(text) and DISCLAIMER not in text:
        issues.append(
            Issue(
                code="missing_disclaimer",
                severity="warning",
                message="Для процедуры из обязательного списка нужен дисклеймер",
            )
        )

    return issues


@dataclass(frozen=True)
class SanitizeResult:
    """Результат автоматической правки текста."""

    text: str
    fixes: tuple[str, ...] = ()
    issues: tuple[Issue, ...] = ()

    @property
    def blocked(self) -> bool:
        return any(issue.critical for issue in self.issues)


def _remove_forbidden_sentences(
    text: str,
    location_id: str,
    *,
    alcohol_names=(),
) -> tuple[str, list[str]]:
    removed: list[str] = []
    markers = (
        *_stop_words(location_id),
        *PAIRING_MARKERS,
        *PRESSURE_MARKERS,
        *VISUAL_FORBIDDEN_MARKERS,
    )
    mode = alcohol.policy_mode()
    alcohol_removed = False
    kept_lines: list[str] = []
    for line in str(text).strip().split("\n"):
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
            matched = next(
                (marker for marker in markers if marker in candidate.lower()),
                "",
            )
            alcohol_hit = False
            if mode in (alcohol.MODE_SOFT, alcohol.MODE_BLOCK):
                state = alcohol.classify(candidate, alcohol_names)
                alcohol_hit = state == "alcohol" or (
                    state == "non_alcoholic" and mode == alcohol.MODE_BLOCK
                )
            if alcohol_hit and not matched:
                removed.append(
                    f"удалено предложение «{candidate}» (алкоголь)"
                )
                alcohol_removed = True
                continue
            if matched:
                if alcohol_hit:
                    alcohol_removed = True
                removed.append(f"удалено предложение «{candidate}» ({matched})")
                continue
            kept.append(candidate)
        if kept:
            kept_lines.append(" ".join(kept))
    if alcohol_removed:
        removed.append(alcohol.ALCOHOL_REMOVED_NOTE)
    return "\n".join(kept_lines).strip(), removed


def remove_forbidden_sentences(
    text: str,
    *,
    location_id: str,
    alcohol_names=(),
) -> tuple[str, tuple[str, ...]]:
    """Удаляет предложения с запрещёнными формулировками (тот же фильтр)."""
    cleaned, fixes = _remove_forbidden_sentences(
        text, location_id, alcohol_names=alcohol_names
    )
    return cleaned, tuple(fixes)


def _availability_markers(location_id, policy_dir=None):
    """Маркеры неподтверждённого наличия из политики ниши."""
    from .policies import supply_confirmation_markers_for_location

    if policy_dir is None:
        return supply_confirmation_markers_for_location(location_id)
    return supply_confirmation_markers_for_location(
        location_id, policy_dir=policy_dir
    )


def _rewrite_availability_sentence(sentence, pattern, add_phrase=True):
    """Переписывает предложение с утверждением наличия без потери смысла."""
    stripped = sentence.strip()
    ending = ""
    if stripped and stripped[-1] in ".!?…":
        ending = stripped[-1]
        stripped = stripped[:-1].rstrip()
    match = re.search(
        rf"^(.*?)\s*(?:{pattern.pattern})\s*[:\-—]\s*(.+)$",
        stripped,
        re.IGNORECASE | re.DOTALL,
    )
    if match and match.group(2).strip():
        tail = match.group(2).strip()
        tail = tail[0].upper() + tail[1:] if tail else tail
        base = f"{tail}{ending or '.'}"
        return base + (f" {AVAILABILITY_PHRASE}." if add_phrase else "")
    cleaned = pattern.sub("", stripped)
    cleaned = re.sub(r"\s*[:\-—]\s*$", "", cleaned).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    if cleaned:
        if cleaned[-1] not in ".!?…":
            cleaned = f"{cleaned}{ending or '.'}"
        return cleaned + (f" {AVAILABILITY_PHRASE}." if add_phrase else "")
    return f"{AVAILABILITY_PHRASE}." if add_phrase else ""


def _neutralize_availability(text, markers):
    """Убирает утверждения наличия, добавляя нейтральную фразу один раз."""
    values = [str(marker).strip() for marker in markers if str(marker).strip()]
    if not values:
        return text, False
    pattern = re.compile(
        "|".join(
            re.escape(marker) for marker in sorted(values, key=len, reverse=True)
        ),
        re.IGNORECASE,
    )
    if not pattern.search(text):
        return text, False
    result_lines: list[str] = []
    changed = False
    phrase_present = "уточня" in text.lower()
    for line in str(text).strip().split("\n"):
        result: list[str] = []
        for sentence in _SENTENCE_SEPARATOR.split(line):
            if not pattern.search(sentence) or "уточня" in sentence.lower():
                result.append(sentence)
                continue
            changed = True
            add_phrase = not phrase_present
            result.append(
                _rewrite_availability_sentence(sentence, pattern, add_phrase)
            )
            if add_phrase:
                phrase_present = True
        joined = " ".join(part for part in result if part).strip()
        if joined:
            result_lines.append(joined)
    return "\n".join(result_lines).strip(), changed


def sanitize_text(
    text: str,
    *,
    location_id: str,
    policy_dir=None,
    alcohol_names=(),
) -> SanitizeResult:
    """Автоматически исправляет текст и объясняет каждую правку.

    Удаляются предложения с запрещёнными формулировками, при необходимости
    добавляются дисклеймер, пометка 18+ и формулировка про наличие.
    Неустранимые нарушения возвращаются как критические проблемы.
    """
    disclaimer_needed = requires_disclaimer(text)
    cleaned, fixes = _remove_forbidden_sentences(
        text, location_id, alcohol_names=alcohol_names
    )
    issues: list[Issue] = []
    had_visual_risk = any(
        marker in text.lower() for marker in VISUAL_FORBIDDEN_MARKERS
    )

    if disclaimer_needed and DISCLAIMER not in cleaned:
        cleaned = f"{cleaned}\n\n{DISCLAIMER}".strip()
        fixes.append("добавлен обязательный дисклеймер для процедуры")

    if location_id in ZH_LOCATIONS and mentions_alcohol(cleaned):
        if ALCOHOL_MARKER not in cleaned:
            cleaned = f"{cleaned}\n\n{ALCOHOL_MARKER}".strip()
            fixes.append("добавлена пометка 18+ для алкогольной продукции")

    markers = _availability_markers(location_id, policy_dir)
    if markers:
        neutralized, changed = _neutralize_availability(cleaned, markers)
        if changed:
            cleaned = neutralized
            fixes.append(
                f"формулировка о наличии заменена на «{AVAILABILITY_PHRASE}»"
            )

    if had_visual_risk:
        cleaned = f"{cleaned}\n\n{SAFE_VISUAL_NOTE}".strip()
        fixes.append(
            "неподтверждённый визуал заменён на безопасный вариант "
            "(нейтральный фон, макет или материал из медиабанка)"
        )

    stripped = cleaned.lower().replace(ALLOWED_SERPUKHOV_PHRASE, "")
    if location_id in ZH_LOCATIONS and FORBIDDEN_LOCATION_CONTEXT in stripped:
        issues.append(
            Issue(
                code="forbidden_location",
                severity="critical",
                message=(
                    "«Серпухов» указан как место магазина. Перепишите адрес "
                    "или используйте «рядом с Серпуховом, за рекой»."
                ),
                fragment="Серпухов",
            )
        )

    for issue in check_text(cleaned, location_id=location_id):
        if issue.code in {"stop_word", "pairing_leak", "missing_disclaimer"}:
            continue
        if issue.code == "alcohol_marker":
            continue
        issues.append(issue)

    return SanitizeResult(text=cleaned, fixes=tuple(fixes), issues=tuple(issues))


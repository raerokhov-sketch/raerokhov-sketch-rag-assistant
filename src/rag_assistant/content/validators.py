"""Валидаторы контента: контент-план, цены, сущности, хештеги, локации."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from difflib import SequenceMatcher

from ..knowledge.locations import (
    FREE_SLOTS_LOCATIONS,
    LOCATION_NAMES,
    LOCATION_TK_BB,
    LOCATION_TK_BL,
    LOCATION_ZH_L,
    LOCATION_ZH_S,
    SALON_LOCATIONS,
    hashtag_allowed_for,
    is_salon_location,
    salon_branch,
    same_location,
)
from .entities import is_phrase_not_name, names_match, normalize_name
from .safety import (
    FREE_SLOTS_FORMAT,
    FREE_SLOTS_SAFE_PHRASE,
    PRESSURE_MARKERS,
    VISUAL_FORBIDDEN_MARKERS,
    Issue,
    extract_prices,
)

WEEKDAY_NAMES = (
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
    "Воскресенье",
)
# Формы дней недели для разбора инструкций: основы и аббревиатуры.
WEEKDAY_FORMS = (
    ("понедельник", 0),
    ("пн", 0),
    ("вторник", 1),
    ("вт", 1),
    ("среда", 2),
    ("среду", 2),
    ("среды", 2),
    ("ср", 2),
    ("четверг", 3),
    ("чт", 3),
    ("пятница", 4),
    ("пятницу", 4),
    ("пятницы", 4),
    ("пт", 4),
    ("суббота", 5),
    ("субботу", 5),
    ("субботы", 5),
    ("сб", 5),
    ("воскресенье", 6),
    ("вс", 6),
)
FORMATION_POST = "Пост"
FORMATION_STORIES = "Сторис-серия"
KIND_POST = "post"
KIND_STORIES = "stories"
KIND_FREE_SLOTS = "free_slots"

# Раскладка публикаций по дням недели (0 — понедельник).
# Ключ группы: «SALON» — обе точки салона, «ZH» — оба магазина.
SCHEDULE_TEMPLATES = {
    "SALON": {
        0: KIND_POST,
        1: KIND_STORIES,
        2: KIND_POST,
        3: KIND_STORIES,
        4: KIND_POST,
        5: KIND_STORIES,
        6: KIND_POST,
    },
    "ZH": {
        1: KIND_POST,
        3: KIND_STORIES,
        4: KIND_POST,
        5: KIND_POST,
        6: KIND_STORIES,
    },
}
WEEKLY_TARGETS = {
    "SALON": {KIND_POST: 4, KIND_STORIES: 3},
    "ZH": {KIND_POST: 3, KIND_STORIES: 2},
}
OTHER_VILLAGE = {
    LOCATION_ZH_L: ("скрипово",),
    LOCATION_ZH_S: ("лукьяново",),
}
_QUOTED = re.compile(r"[«\"]([^«»\"]{3,80})[»\"]")
_HASHTAG = re.compile(r"#[A-Za-zА-Яа-яЁё0-9_]+")
_CTA_LINE = re.compile(r"CTA\s*[:\-—]\s*([^\n]+)", re.IGNORECASE)
# Граница следующей секции: новый markdown-заголовок «**Метка:**»
# или текстовый ярлык секции. Нужна, потому что модель иногда выдаёт
# CTA и хештеги одной строкой.
_CTA_SECTION_BOUNDARY = re.compile(
    r"(?:\*\*\s*[А-ЯЁA-Z][^:*\n]{0,40}:\s*\*\*"
    r"|\b(?:Хештеги|Визуал|Рекомендации(?:\s+по\s+публикации)?|"
    r"Статус|Заголовок|Текст)\s*:)",
    re.IGNORECASE,
)
NEUTRAL_CTA_MARKERS = (("уточня", "наличи"), ("свободн", "администратор"))


@dataclass(frozen=True)
class PlanSlot:
    """Ячейка контент-плана."""

    date: date
    weekday: str
    formation: str
    kind: str
    location_id: str
    topic: str = ""


def _schedule_group(location_id: str) -> str:
    """Группа частоты публикаций: обе точки салона или оба магазина."""
    return "SALON" if is_salon_location(location_id) else "ZH"


def schedule_template(location_id: str) -> dict[int, str]:
    return SCHEDULE_TEMPLATES[_schedule_group(location_id)]


def weekly_target(location_id: str) -> dict[str, int]:
    return WEEKLY_TARGETS[_schedule_group(location_id)]


def weeks_in_period(days: int) -> int:
    """Сколько недель покрывает период (неполная неделя считается за неделю)."""
    if days < 1:
        raise ValueError("Период должен быть положительным.")
    return max(1, (days + 6) // 7)


def build_schedule(location_id: str, start: date, days: int) -> list[PlanSlot]:
    """Строит каркас плана: даты, дни недели и форматы без тем."""
    if days < 1:
        raise ValueError("Период должен быть положительным.")
    template = schedule_template(location_id)
    slots: list[PlanSlot] = []
    for offset in range(days):
        current = start + timedelta(days=offset)
        kind = template.get(current.weekday())
        if kind is None:
            continue
        slots.append(
            PlanSlot(
                date=current,
                weekday=WEEKDAY_NAMES[current.weekday()],
                formation=FORMATION_POST if kind == KIND_POST else FORMATION_STORIES,
                kind=kind,
                location_id=location_id,
            )
        )
    return slots


def validate_plan(
    slots: list[PlanSlot],
    location_id: str,
    start: date,
    days: int,
) -> list[Issue]:
    """Проверяет число публикаций, локации и даты контент-плана."""
    issues: list[Issue] = []
    content_slots = [
        slot for slot in slots if slot.kind != KIND_FREE_SLOTS
    ]
    expected_slots = build_schedule(location_id, start, days)
    expected_posts = sum(1 for slot in expected_slots if slot.kind == KIND_POST)
    expected_stories = len(expected_slots) - expected_posts
    weeks = weeks_in_period(days)

    posts = sum(1 for slot in content_slots if slot.kind == KIND_POST)
    stories = sum(1 for slot in content_slots if slot.kind == KIND_STORIES)
    if posts != expected_posts:
        issues.append(
            Issue(
                code="plan_posts_count",
                severity="critical",
                message=(
                    f"Постов и видео должно быть {expected_posts} за {weeks} нед., "
                    f"а в плане {posts}"
                ),
            )
        )
    if stories != expected_stories:
        issues.append(
            Issue(
                code="plan_stories_count",
                severity="critical",
                message=(
                    f"Сторис-серий должно быть {expected_stories} за {weeks} нед., "
                    f"а в плане {stories}"
                ),
            )
        )

    end = start + timedelta(days=days - 1)
    for slot in slots:
        if not same_location(slot.location_id, location_id):
            issues.append(
                Issue(
                    code="plan_location_mix",
                    severity="critical",
                    message=(
                        "В плане для «"
                        f"{LOCATION_NAMES.get(location_id, location_id)}» есть "
                        "публикация для «"
                        f"{LOCATION_NAMES.get(slot.location_id, slot.location_id)}»"
                    ),
                    fragment=slot.date.isoformat(),
                )
            )
        if not (start <= slot.date <= end):
            issues.append(
                Issue(
                    code="plan_date_out_of_range",
                    severity="critical",
                    message=f"Дата {slot.date} вне периода плана",
                )
            )
    return issues


def has_meaningful_text(value: object) -> bool:
    """True, если после удаления эмодзи и пунктуации остались буквы/цифры."""
    return bool(re.search(r"[0-9A-Za-zА-Яа-яЁё]", str(value or "")))


def validate_plan_ideas(
    rows: Sequence[tuple[str, str, str]],
) -> list[Issue]:
    """Пустые темы и идеи плана (только эмодзи/знаки) недопустимы."""
    issues: list[Issue] = []
    for date_value, topic, idea in rows:
        if not has_meaningful_text(topic):
            issues.append(
                Issue(
                    code="empty_plan_topic",
                    severity="critical",
                    message=(
                        f"Пункт {date_value}: пустая тема публикации, "
                        "нужна перегенерация пункта"
                    ),
                    fragment=str(idea)[:150],
                )
            )
            continue
        if not has_meaningful_text(idea):
            issues.append(
                Issue(
                    code="empty_plan_idea",
                    severity="critical",
                    message=(
                        f"Пункт {date_value}: пустая идея (только эмодзи или "
                        "знаки), нужна перегенерация пункта"
                    ),
                    fragment=str(topic)[:150],
                )
            )
    return issues


def validate_locations(text: str, location_id: str) -> list[Issue]:
    """Не разрешает упоминать другую локацию в том же посте."""
    lowered = text.lower()
    if is_salon_location(location_id):
        shop_markers = ("жидкий хлеб", "лукьяново", "скрипово")
        if any(marker in lowered for marker in shop_markers):
            return [
                Issue(
                    code="location_mix",
                    severity="critical",
                    message="В посте для салона упомянут магазин напитков",
                )
            ]
        own_branch = salon_branch(location_id)
        other_markers = {
            # Беляево нельзя упоминать в посте Бабушкинской и наоборот.
            LOCATION_TK_BB: ("беляево", "миклухо", "юзао"),
            LOCATION_TK_BL: ("менжинск", "бабушкинск", "свао"),
        }.get(own_branch, ())
        issues: list[Issue] = []
        for marker in other_markers:
            if marker in lowered:
                issues.append(
                    Issue(
                        code="location_mix",
                        severity="critical",
                        message=(
                            "В посте для одной точки салона упомянута другая: "
                            f"«{marker}»"
                        ),
                        fragment=marker,
                    )
                )
        return issues

    issues = []
    for marker in OTHER_VILLAGE.get(location_id, ()):
        if marker in lowered:
            issues.append(
                Issue(
                    code="location_mix",
                    severity="critical",
                    message=f"В посте для одной точки упомянута другая: «{marker}»",
                    fragment=marker,
                )
            )
    return issues


def validate_prices(text: str, allowed_prices: set[str]) -> list[Issue]:
    """Любая цена в тексте должна быть подтверждена базой знаний."""
    issues: list[Issue] = []
    for price in sorted(extract_prices(text)):
        if price not in allowed_prices:
            issues.append(
                Issue(
                    code="invented_price",
                    severity="critical",
                    message=f"Цена {price} не найдена в базе знаний",
                    fragment=price,
                )
            )
    return issues



def validate_entities(
    text: str,
    known_names: list[str],
    categories: list[str] | None = None,
):
    """Названия в кавычках должны встречаться в базе знаний.

    Падежные формы подтверждённых названий распознаются по основам слов.
    Подтверждённые категории («закуска», «Булылки/банки») не считаются
    неизвестными названиями.
    """
    issues = []
    names = [name for name in known_names if name]
    normalized_categories = [
        normalize_name(category) for category in (categories or []) if category
    ]
    for candidate in _QUOTED.findall(text):
        if is_phrase_not_name(candidate):
            continue
        found = any(names_match(candidate, name) for name in names)
        if not found and normalized_categories:
            normalized_candidate = normalize_name(candidate)
            found = any(
                normalized_candidate == category
                or normalized_candidate in category
                or category in normalized_candidate
                for category in normalized_categories
            )
        if not found:
            issues.append(
                Issue(
                    code="unknown_entity",
                    severity="warning",
                    message=f"Название «{candidate}» не найдено в базе знаний",
                    fragment=candidate,
                )
            )
    return issues


def validate_hashtags(
    tags: list[str],
    location_id: str,
    geo_hints: dict[str, str],
) -> list[Issue]:
    """Хештеги должны быть из банка и не смешивать гео-локации."""
    issues: list[Issue] = []
    for tag in tags:
        clean_tag = tag if tag.startswith("#") else f"#{tag}"
        if clean_tag not in geo_hints:
            issues.append(
                Issue(
                    code="unknown_hashtag",
                    severity="critical",
                    message=(
                        f"Хештега {clean_tag} нет в банке хештегов — замените на "
                        "подтверждённый"
                    ),
                    fragment=clean_tag,
                )
            )
            continue
        if not hashtag_allowed_for(geo_hints[clean_tag], location_id):
            issues.append(
                Issue(
                    code="wrong_geo_hashtag",
                    severity="critical",
                    message=(
                        f"Хештег {clean_tag} относится к другой локации "
                        f"({LOCATION_NAMES.get(geo_hints[clean_tag], geo_hints[clean_tag])})"
                    ),
                    fragment=clean_tag,
                )
            )
    return issues


def validate_alcohol_platform(platform: str, text: str) -> list[Issue]:
    """В Яндекс Директе алкоголь упоминать нельзя."""
    if "директ" not in platform.lower():
        return []
    if any(word in text.lower() for word in ("пиво", "сидр", "медовуха", "алкогол")):
        return [
            Issue(
                code="alcohol_in_direct",
                severity="critical",
                message="В Яндекс Директе алкоголь упоминать нельзя",
            )
        ]
    return []


def ensure_single_location(location_ids: set[str]) -> list[Issue]:
    """В одном посте допустима только одна локация."""
    concrete = {
        salon_branch(location) or location
        for location in location_ids
        if location in SALON_LOCATIONS or location in (LOCATION_ZH_L, LOCATION_ZH_S)
    }
    if len(concrete) > 1:
        return [
            Issue(
                code="multiple_locations",
                severity="critical",
                message="В одном посте смешаны локации: "
                + ", ".join(sorted(concrete)),
            )
        ]
    return []



PROMO_MARKERS = (
    "акция",
    "акции",
    "скидк",
    "спецпредложение",
    "специальное предложение",
    "распродаж",
    "подарок при покупке",
    "выгодное предложение",
)
FREE_MARKERS = ("бесплатн",)


def validate_no_invented_promotions(text: str, promotions_absent: bool) -> list[Issue]:
    """Если в базе акций нет, акционные формулировки запрещены."""
    if not promotions_absent:
        return []
    lowered = text.lower()
    for marker in PROMO_MARKERS:
        if marker in lowered:
            return [
                Issue(
                    code="invented_promotion",
                    severity="critical",
                    message=(
                        "В базе знаний указано «Акции отсутствуют»: акционные "
                        f"формулировки использовать нельзя (найдено «{marker}»)"
                    ),
                    fragment=marker,
                )
            ]
    return []


PROMO_PHRASES = (
    "акция на",
    "акции на",
    "акцию на",
    "скидка на",
    "скидки на",
    "скидку на",
    "спецпредложен",
    "специальн",
)


def validate_confirmed_promotions(
    text: str,
    promo_names: list[str],
) -> list[Issue]:
    """Акцию можно упоминать только если она подтверждена в базе знаний."""
    names = [name for name in promo_names if name]
    if not names:
        return []
    lowered = text.lower()
    matched_phrase = next(
        (phrase for phrase in PROMO_PHRASES if phrase in lowered),
        "",
    )
    if not matched_phrase:
        return []
    if any(name.lower() in lowered for name in names):
        return []
    fragment = ""
    for sentence in re.split(r"(?<=[.!?\u2026])\s+", text):
        if matched_phrase in sentence.lower():
            fragment = sentence.strip()[:150]
            break
    return [
        Issue(
            code="unconfirmed_promotion",
            severity="critical",
            message=(
                "В базе знаний нет подтверждённой акции с такими условиями: "
                "уберите акционную формулировку или уточните её у владельца"
            ),
            fragment=fragment or matched_phrase,
        )
    ]


def validate_no_stock_claims(
    text: str,
    markers: Sequence[str] = (),
) -> list[Issue]:
    """Формулировки наличия из политики ниши без подтверждения недопустимы.

    Список маркеров задаётся в ``policies/<ниша>.yaml``
    (``supply_confirmation_markers``). Если список пуст, проверка не
    применяется: ниша не требует подтверждения наличия.
    """
    if not markers:
        return []
    lowered = text.lower().replace("ё", "е")
    for marker in markers:
        normalized = str(marker).strip().lower().replace("ё", "е")
        if normalized and normalized in lowered:
            return [
                Issue(
                    code="unverified_availability",
                    severity="critical",
                    message=(
                        "Наличие товара не подтверждено базой. Используйте "
                        f"«уточняйте наличие» вместо «{marker}»"
                    ),
                    fragment=marker,
                )
            ]
    return []


def validate_free_slots(text: str, user_request: str = "") -> list[Issue]:
    """«Свободные окошки» разрешены, но без давления и выдуманных слотов."""
    issues: list[Issue] = []
    lowered = text.lower()
    for marker in PRESSURE_MARKERS:
        if marker in lowered:
            issues.append(
                Issue(
                    code="pressure_language",
                    severity="critical",
                    message=f"Недопустимая формулировка давления: «{marker}»",
                    fragment=marker,
                )
            )
    times = re.findall(r"\b([01]?\d|2[0-3]):[0-5]\d\b", text)
    if times and not re.search(r"\b([01]?\d|2[0-3]):[0-5]\d\b", user_request):
        issues.append(
            Issue(
                code="unconfirmed_slot_time",
                severity="warning",
                message=(
                    "В тексте указано конкретное время свободных окон, но "
                    "пользователь его не подтверждал. Проверьте у администратора."
                ),
            )
        )
    return issues


def validate_soon_services(
    text: str,
    soon_names: list[str],
    user_request: str = "",
) -> list[Issue]:
    """Услуги со статусом «Скоро» нельзя подавать как доступные и с ценой."""
    issues: list[Issue] = []
    lowered = text.lower()
    for name in soon_names:
        if not name or name.lower() not in lowered:
            continue
        issues.append(
            Issue(
                code="soon_service_advertised",
                severity="critical",
                message=(
                    f"Услуга «{name}» имеет статус «Скоро»: нельзя указывать её "
                    "как доступную или с действующей ценой"
                ),
                fragment=name,
            )
        )
    for marker in ("записаться", "запись", "забронировать"):
        if marker in lowered and any(name.lower() in lowered for name in soon_names):
            issues.append(
                Issue(
                    code="soon_service_booking",
                    severity="critical",
                    message=(
                        "Нельзя предлагать запись на услугу со статусом «Скоро». "
                        "Допустимо только «скоро появится»."
                    ),
                    fragment=marker,
                )
            )
            break
    return issues


def validate_visuals(text: str) -> list[Issue]:
    """До загрузки подтверждённых материалов визуалы «до/после» и людей запрещены."""
    lowered = text.lower()
    for marker in VISUAL_FORBIDDEN_MARKERS:
        if marker in lowered:
            return [
                Issue(
                    code="unconfirmed_visual",
                    severity="critical",
                    message=(
                        f"Визуал «{marker}» не подтверждён: используйте нейтральный "
                        "фон, макет или материал из медиабанка"
                    ),
                    fragment=marker,
                )
            ]
    return []


def validate_prices_for_entities(
    text: str,
    price_map: dict[str, set[str]],
    known_names: list[str],
) -> list[Issue]:
    """Цена допустима только для того товара или услуги, к которому она привязана."""
    issues: list[Issue] = []
    normalized_names = sorted(known_names, key=len, reverse=True)
    for sentence in re.split(r"(?<=[.!?\n])\s+", text):
        lowered = sentence.lower()
        matched = [name for name in normalized_names if name.lower() in lowered]
        if len(matched) != 1:
            continue
        matched_name = matched[0]
        allowed = price_map.get(matched_name, set())
        for price in extract_prices(sentence):
            if price not in allowed:
                issues.append(
                    Issue(
                        code="price_mismatch",
                        severity="critical",
                        message=(
                            f"Цена {price} ₽ не относится к «{matched_name}» "
                            "по данным базы знаний"
                        ),
                        fragment=price,
                    )
                )
    return issues


def validate_no_free_services(text: str) -> list[Issue]:
    """Бесплатных услуг в базе нет, обещать их нельзя."""
    lowered = text.lower()
    for marker in FREE_MARKERS:
        if marker in lowered:
            return [
                Issue(
                    code="invented_free_service",
                    severity="critical",
                    message=(
                        "В базе знаний нет бесплатных услуг: уберите «бесплатно» "
                        "или уточните условия у владельца"
                    ),
                    fragment=marker,
                )
            ]
    return []


_CTA_REPLACE_LINE = re.compile(
    r"(CTA\s*[:\-—]\s*\**\s*)([^\n]+)", re.IGNORECASE
)
_PHONE_NUMBER = re.compile(r"(?<!\d)(?:\+7|8)[\d\s()\-]{9,}\d")


def _cta_is_allowed(candidate: str, allowed_cta: list[str]) -> bool:
    normalized = normalize_cta(candidate)
    allowed = [normalize_cta(value) for value in allowed_cta if str(value).strip()]
    if any(
        normalized == value or value in normalized or normalized in value
        for value in allowed
    ):
        return True
    return any(
        all(marker in normalized for marker in markers)
        for markers in NEUTRAL_CTA_MARKERS
    )


def _phone_digits(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _has_unlisted_phone(candidate: str, allowed_cta: list[str]) -> bool:
    candidates = list(_PHONE_NUMBER.findall(candidate))
    if not candidates:
        return False
    allowed_digits = {
        digits
        for value in allowed_cta
        for match in _PHONE_NUMBER.findall(value)
        for digits in (_phone_digits(match),)
        if digits
    }
    return any(_phone_digits(match) not in allowed_digits for match in candidates)


def replace_unconfirmed_cta(
    text: str,
    allowed_cta,
) -> tuple[str, list[str]]:
    """Заменяет CTA не из листа 05 на подтверждённый; убирает чужие телефоны."""
    allowed = [str(value).strip() for value in allowed_cta if str(value).strip()]
    if not allowed or not text:
        return text, []
    replacement = next(
        (value for value in allowed if not _has_unlisted_phone(value, allowed)),
        allowed[0],
    )
    fixes: list[str] = []

    def replace(match: re.Match[str]) -> str:
        prefix, raw = match.group(1), match.group(2)
        boundary = _CTA_SECTION_BOUNDARY.search(raw)
        candidate_raw = raw[: boundary.start()] if boundary else raw
        tail = raw[boundary.start() :] if boundary else ""
        candidate = candidate_raw.strip().strip("*_` ")
        if not candidate:
            return match.group(0)
        if _cta_is_allowed(candidate, allowed) and not _has_unlisted_phone(
            candidate, allowed
        ):
            return match.group(0)
        fixes.append(
            f"CTA «{candidate}» заменён на подтверждённый «{replacement}»"
        )
        return prefix + replacement + (f" {tail}" if tail else "")

    replaced = _CTA_REPLACE_LINE.sub(replace, text)
    return replaced, fixes


def validate_cta(text: str, allowed_cta: list[str]) -> list[Issue]:
    """CTA допустим только из листа 05 или нейтральный.

    Нейтральными считаются формулировки про уточнение наличия и про
    свободные окна у администратора.
    """
    allowed = [normalize_cta(value) for value in allowed_cta if value]
    issues: list[Issue] = []
    for raw in _CTA_LINE.findall(text):
        candidate = _CTA_SECTION_BOUNDARY.split(raw, 1)[0].strip().strip("*_` ")
        if not candidate:
            issues.append(
                Issue(
                    code="cta_missing",
                    severity="warning",
                    message="В блоке CTA нет текста",
                )
            )
            continue
        normalized = normalize_cta(candidate)
        if any(
            normalized == value
            or value in normalized
            or normalized in value
            for value in allowed
        ):
            continue
        if any(
            all(marker in normalized for marker in markers)
            for markers in NEUTRAL_CTA_MARKERS
        ):
            continue
        issues.append(
            Issue(
                code="cta_not_allowed",
                severity="critical",
                message=(
                    "CTA не из листа 05 и не нейтральный: используйте "
                    "подтверждённую формулировку"
                ),
                fragment=candidate[:80],
            )
        )
    return issues


def normalize_cta(value: str) -> str:
    """Нормализует CTA для сравнения."""
    import re as _re

    text = str(value or "").lower().replace("ё", "е").replace("\u00a0", " ")
    text = _re.sub(r"[^0-9a-zа-я]+", " ", text)
    return " ".join(text.split())


def extract_hashtags(text: str) -> list[str]:
    """Возвращает все хештеги из текста без повторов."""
    seen: list[str] = []
    for tag in _HASHTAG.findall(text):
        if tag not in seen:
            seen.append(tag)
    return seen


def validate_text_hashtags(
    text: str,
    location_id: str,
    geo_hints: dict[str, str],
) -> list[Issue]:
    """Проверяет хештеги, найденные прямо в тексте публикации."""
    return validate_hashtags(extract_hashtags(text), location_id, geo_hints)


def count_numbered_items(text: str) -> int:
    """Считает пункты нумерованного списка (для проверки 4–5 идей)."""
    return sum(1 for line in text.splitlines() if _NUMBERED_LINE.match(line))


def replace_unknown_hashtags(
    text: str,
    location_id: str,
    geo_hints: dict[str, str],
    limit: int = 8,
) -> tuple[str, list[str]]:
    """Убирает неподтверждённые хештеги и подставляет разрешённые.

    Возвращает исправленный текст и список выполненных правок.
    """
    tags = extract_hashtags(text)
    unknown = [
        tag
        for tag in tags
        if tag not in geo_hints or not hashtag_allowed_for(geo_hints[tag], location_id)
    ]
    if not unknown:
        return text, []

    approved = [
        tag
        for tag, geo in geo_hints.items()
        if hashtag_allowed_for(geo, location_id)
    ][:limit]

    cleaned = text
    for tag in tags:
        cleaned = cleaned.replace(tag, "")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if approved:
        cleaned = f"{cleaned}\n\nХештеги: {' '.join(approved)}"
    return cleaned, [
        "неподтверждённые хештеги убраны: "
        + ", ".join(unknown)
        + ("; подставлены хештеги из банка" if approved else "")
    ]



def build_free_slots(
    location_id: str,
    start: date,
    days: int,
) -> list[PlanSlot]:
    """Ежедневный формат «Свободные окошки» — только для салона.

    Не заменяет обычные публикации: строки добавляются к плану отдельно
    и не входят в недельную частоту 7 публикаций. Список локаций для строк
    плана единый — ``FREE_SLOTS_LOCATIONS`` (Бабушкинская и Беляево).
    """
    if location_id not in FREE_SLOTS_LOCATIONS:
        return []
    if days < 1:
        raise ValueError("Период должен быть положительным.")
    slots: list[PlanSlot] = []
    for offset in range(days):
        current = start + timedelta(days=offset)
        slots.append(
            PlanSlot(
                date=current,
                weekday=WEEKDAY_NAMES[current.weekday()],
                formation=FREE_SLOTS_FORMAT,
                kind=KIND_FREE_SLOTS,
                location_id=location_id,
                topic=FREE_SLOTS_SAFE_PHRASE,
            )
        )
    return slots


def validate_free_slots_plan(slots: list[PlanSlot], location_id: str, days: int) -> list[Issue]:
    """Свободные окошки обязательны каждый день для локаций формата."""
    if location_id not in FREE_SLOTS_LOCATIONS:
        return []
    free_slots = [slot for slot in slots if slot.kind == KIND_FREE_SLOTS]
    if len(free_slots) != days:
        return [
            Issue(
                code="free_slots_missing",
                severity="warning",
                message=(
                    f"Формат «Свободные окошки» должен быть каждый день: "
                    f"ожидалось {days}, найдено {len(free_slots)}"
                ),
            )
        ]
    return []


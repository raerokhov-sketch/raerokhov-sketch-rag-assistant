"""Подготовка подтверждённых фактов и structured-промпта для поста."""

import re
from dataclasses import dataclass, field
from datetime import date

from ..knowledge.locations import ZH_LOCATIONS, hashtag_allowed_for, is_salon_location
from . import alcohol
from .contacts import display_phone
from .entities import contains_name, normalize_name, words_match
from .facts import Facts, has_promotion_intent, is_promotional_hashtag
from .policies import DEFAULT_POLICY_DIR, content_generic_words_for_location
from .post_source import MONTHS_GENITIVE

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_NUMERIC_DATE = re.compile(r"(?<!\d)(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2,4}))?(?!\d)")
_NAME_DATE = re.compile(r"(?<!\d)(\d{1,2})\s+([а-я]+)(?:\s+(\d{4}))?(?!\d)")
_MONTHS_BY_NAME = {title: number for number, title in MONTHS_GENITIVE.items()}
SUPPORTED_DATE_FORMATS = (
    "ГГГГ-ММ-ДД (ISO), ДД.ММ.ГГГГ, ДД.ММ.ГГ, ДД/ММ/ГГГГ, ДД-ММ-ГГГГ, "
    "ДД.ММ, «31 декабря 2027», «31 декабря»"
)
VISUAL_RULE = (
    "visual_description — только текстовое описание визуала; "
    "не генерируй изображение."
)
TEMPLATES_WARNING = (
    "06_Шаблоны постов/08_Примеры постов недоступны: "
    "использован нейтральный тон."
)
PUBLICATION_TIME_RULE = (
    "Не указывай дату и время публикации: их задаёт план или человек. "
    "В тексте не должно быть выдуманных дат и часов."
)
CATALOG_MISS_RULE = (
    "Позиции из идеи нет в каталоге: не называй конкретный товар, цену "
    "и наличие, не подставляй другой товар. Напиши пост по теме без "
    "утверждений о наличии."
)
SUPPLY_CONFIRMATION_RULE = (
    "Тема требует подтверждения поставки: используй формулировку "
    "«Наличие уточняйте перед поездкой», не пиши «свежие», «в наличии», "
    "«поступили» и другие маркеры наличия."
)
PROMO_VERBATIM_RULE = (
    "Акционная идея: используй акции из блока «Действующие акции» дословно — "
    "название, условия и размер скидки (например, «Скидка 10%») и срок "
    "«действует до ДД.ММ.ГГГГ». Не заменяй цифры и условия общими словами "
    "«дешевле», «экономия», «выгодно» и не придумывай новых условий."
)
PROMO_NO_PRODUCTS_RULE = (
    "В акционном посте не перечисляй товары и их цены, если они не названы "
    "в условиях акции."
)
DISCLAIMER_LAYOUT_RULE = (
    "Пометку «18+» и обязательный дисклеймер выводи отдельной строкой в конце "
    "текста, один раз. CTA — один раз, отдельной строкой, не дублируй его в тексте."
)
ALCOHOL_RULE = (
    "Не упоминай алкоголь, марки алкогольных напитков, цены и скидки на них; "
    "пиши о безалкогольных товарах и магазине в целом."
)
TOPICS_LIMIT = 10
PRODUCTS_LIMIT = 12
# Служебные слова темы: не участвуют в подборе товаров (языковые, не бизнес-данные).
PRODUCT_STOPWORDS = frozenset(
    {
        "для",
        "про",
        "как",
        "что",
        "чем",
        "или",
        "под",
        "при",
        "без",
        "это",
        "наш",
        "наши",
        "наше",
        "свой",
        "свои",
        "ваш",
        "ваши",
        "его",
        "их",
        "все",
        "еще",
        "уже",
        "тоже",
        "также",
        "очень",
        "самый",
        "самые",
        "пост",
        "поста",
        "тема",
        "темы",
        "идея",
        "идеи",
        "день",
        "дня",
        "дню",
        "который",
        "которая",
        "которые",
    }
)


@dataclass(frozen=True)
class PromptFacts:
    """Только подтверждённые и актуальные на дату поста факты."""

    profile: dict[str, str] = field(default_factory=dict)
    services: tuple[dict, ...] = ()
    products: tuple[dict, ...] = ()
    promotions: tuple[dict, ...] = ()
    promo_intent: bool = False
    cta: tuple[str, ...] = ()
    hashtags: tuple[str, ...] = ()
    season_note: str = ""
    templates: str = ""
    topics: tuple[dict, ...] = ()
    warnings: tuple[str, ...] = ()


def _valid_date(
    day: int,
    month: int,
    year: int | None,
    post_date: date,
) -> date | None:
    """Дата из разобранных частей; без года берётся год поста."""
    if day < 1 or day > 31 or month < 1 or month > 12:
        return None
    try:
        return date(year if year else post_date.year, month, day)
    except ValueError:
        return None


def parse_valid_until(value: object, *, post_date: date) -> date | None:
    """Парсит «Действует до» в поддерживаемых форматах, иначе ``None``.

    Поддержаны ISO (``2027-03-31``), ``31.03.2027``, ``31.03.27``, ``31.03``,
    ``31/03/2027``, ``31-03-2027``, ``31 декабря 2027``, ``31 декабря``.
    Если год не указан, подставляется год поста: дата не выдумывается.
    """
    text = " ".join(str(value or "").split())
    if not text:
        return None
    iso_match = _ISO_DATE.match(text)
    if iso_match is not None:
        try:
            return date.fromisoformat(iso_match.group(0))
        except ValueError:
            return None
    numeric = _NUMERIC_DATE.search(text)
    if numeric is not None:
        day_text, month_text, year_text = numeric.groups()
        if len(day_text) < 2 and not year_text:
            return None
        year: int | None = None
        if year_text:
            year = int(year_text)
            if len(year_text) == 2:
                year += 2000
        return _valid_date(int(day_text), int(month_text), year, post_date)
    named = _NAME_DATE.search(text.lower().replace("ё", "е"))
    if named is not None:
        month = _MONTHS_BY_NAME.get(named.group(2))
        if month is None:
            return None
        year = int(named.group(3)) if named.group(3) else None
        return _valid_date(int(named.group(1)), month, year, post_date)
    return None


def format_valid_until(value: object, *, post_date: date) -> str:
    """Человекочитаемая дата «Действует до» для промпта и фактов."""
    parsed = parse_valid_until(value, post_date=post_date)
    if parsed is None:
        return " ".join(str(value or "").split())
    return parsed.strftime("%d.%m.%Y")


def _post_date(plan_row: dict[str, str], fallback: date) -> date:
    try:
        return date.fromisoformat(str(plan_row.get("date", "")).strip())
    except ValueError:
        return fallback


def _topic_words(plan_row: dict) -> list[str]:
    """Слова темы и идеи для лексического подбора товаров."""
    text = normalize_name(
        f"{plan_row.get('topic', '')} {plan_row.get('idea', '')}"
    )
    return [
        word
        for word in text.split()
        if len(word) >= 3 and word not in PRODUCT_STOPWORDS
    ]


def _matches_row(words: list[str], value: object) -> bool:
    row_words = [
        word for word in normalize_name(value).split() if len(word) >= 3
    ]
    return any(
        words_match(word, row_word) for word in words for row_word in row_words
    )


def select_products(
    plan_row: dict,
    products: tuple[dict, ...],
    *,
    limit: int = PRODUCTS_LIMIT,
    only_matches: bool = False,
) -> tuple[dict, ...]:
    """Отбирает товары под тему: сначала совпадения слов, затем остальные.

    Товары уже отфильтрованы по локации (``facts.products``), поэтому здесь
    только лексическое сравнение названия и категории с темой/идеей.
    Порядок детерминированный: релевантность, затем название.
    ``only_matches`` отключает запасной список: для акционной идеи берутся
    только товары, напрямую совпавшие с темой.
    """
    if not products:
        return ()
    words = _topic_words(plan_row)
    ranked: list[tuple[int, str, int, dict]] = []
    for index, row in enumerate(products):
        name = str(row.get("entity_name", ""))
        category = str(row.get("category", ""))
        score = 0
        if words:
            if _matches_row(words, name):
                score += 2
            elif _matches_row(words, category):
                score += 1
        if only_matches and score == 0:
            continue
        ranked.append((-score, normalize_name(name), index, row))
    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return tuple(item[3] for item in ranked[: max(1, limit)])


def _active_services(facts: Facts) -> tuple[dict, ...]:
    return tuple(
        row
        for row in facts.services
        if row.get("is_active") is True
        and str(row.get("service_status", "")).strip().lower()
        not in {"скоро", "неактивна", "архив"}
    )


def _actual_promotions(
    facts: Facts,
    post_date: date,
    warnings: list[str],
) -> tuple[dict, ...]:
    actual: list[dict] = []
    for row in facts.promotions:
        if row.get("promo_available") is not True:
            continue
        until = parse_valid_until(row.get("valid_until", ""), post_date=post_date)
        if until is None:
            warnings.append(
                "Акция «"
                + str(row.get("entity_name", ""))
                + "» исключена: не удалось разобрать «Действует до» "
                + f"(поддержаны форматы: {SUPPORTED_DATE_FORMATS})."
            )
            continue
        if until < post_date:
            warnings.append(
                "Акция «"
                + str(row.get("entity_name", ""))
                + f"» исключена: истекла {until.isoformat()}."
            )
            continue
        actual.append(row)
    return tuple(actual)


def _norm(text: object) -> str:
    """Нормализация фразы для поиска триггеров поставки."""
    return " ".join(str(text or "").lower().replace("ё", "е").split())


# Отрицание перед триггером («не обещать поставку») — это инструкция,
# а не требование подтверждения поставки. Слова языковые, не бизнес-данные.
NEGATION_WORDS = frozenset({"не", "нет", "без", "нельзя", "кроме"})
NEGATION_PREFIXES = ("запрещ", "избег", "нельз")


def _is_negated(sentence: str) -> bool:
    for token in _norm(sentence).split():
        if token in NEGATION_WORDS:
            return True
        if any(token.startswith(prefix) for prefix in NEGATION_PREFIXES):
            return True
    return False


def _has_positive_trigger(text: str, triggers: list[str]) -> bool:
    """Триггер найден в предложении без отрицания."""
    for sentence in re.split(r"(?<=[.!?])\s+", str(text or "")):
        if _is_negated(sentence):
            continue
        if any(contains_name(sentence, trigger) for trigger in triggers):
            return True
    return False


def supply_note_required(plan_row: dict, facts: Facts, triggers) -> bool:
    """Нужно ли подтверждение поставки по заметке из листа идей."""
    values = [_norm(trigger) for trigger in triggers if _norm(trigger)]
    if not values:
        return False
    fields = _norm(
        " ".join(
            str(plan_row.get(key, "")) for key in ("topic", "idea", "notes")
        )
    )
    if _has_positive_trigger(fields, values):
        return True
    generic = {
        _norm(word)
        for word in content_generic_words_for_location(
            str(plan_row.get("location_id", "") or facts.location_id),
            policy_dir=facts.policy_dir or DEFAULT_POLICY_DIR,
        )
        if _norm(word)
    }
    idea_words = [
        word
        for word in _norm(
            f"{plan_row.get('topic', '')} {plan_row.get('idea', '')}"
        ).split()
        if len(word) >= 4 and word not in generic
    ]
    if not idea_words:
        return False
    for row in facts.topics:
        name_words = [
            word
            for word in _norm(row.get("entity_name", "")).split()
            if len(word) >= 4
        ]
        if not name_words:
            continue
        related = any(
            words_match(word, name_word)
            for word in idea_words
            for name_word in name_words
        )
        if not related:
            continue
        notes = " ".join(str(note) for note in (row.get("notes") or ()))
        if _has_positive_trigger(notes, values):
            return True
    return False


def collect_prompt_facts(
    plan_row: dict[str, str],
    facts: Facts,
    *,
    platform: str,
    today: date,
    templates: str = "",
    catalog_miss: bool = False,
    require_supply_note: bool = False,
) -> PromptFacts:
    """Фильтрует facts по локации, активности, сроку акции и платформе."""
    post_date = _post_date(plan_row, today)
    warnings: list[str] = list(facts.warnings)
    location_id = str(plan_row.get("location_id", facts.location_id))
    promo_intent = has_promotion_intent(
        " ".join(str(plan_row.get(key, "")) for key in ("topic", "idea", "notes"))
    )
    services = _active_services(facts) if is_salon_location(location_id) else ()
    alcohol_mode = alcohol.policy_mode()
    source_products = tuple(facts.products)
    if alcohol_mode in (alcohol.MODE_SOFT, alcohol.MODE_BLOCK):
        kept_source = tuple(
            row for row in source_products if not alcohol.product_is_alcohol(row)
        )
        if len(kept_source) < len(source_products):
            warnings.append(
                "Исключены алкогольные товары: "
                f"{len(source_products) - len(kept_source)}."
            )
        source_products = kept_source
    products = (
        select_products(
            plan_row, source_products, only_matches=promo_intent
        )
        if location_id in ZH_LOCATIONS
        else ()
    )
    promotions = _actual_promotions(facts, post_date, warnings)
    if alcohol_mode in (alcohol.MODE_SOFT, alcohol.MODE_BLOCK):
        kept_promotions = tuple(
            row for row in promotions if not alcohol.promotion_is_alcohol(row)
        )
        if len(kept_promotions) < len(promotions):
            warnings.append(
                "Исключены акции про алкоголь: "
                f"{len(promotions) - len(kept_promotions)}."
            )
        promotions = kept_promotions
    promo_post = promo_intent and bool(promotions)
    if not services and not products and not promo_post:
        warnings.append(
            "Нет активных услуг/товаров для поста: факты не подтверждены."
        )
    idea_norm = str(plan_row.get("idea", "")).lower().replace("ё", "е")
    for row in facts.services:
        name = str(row.get("entity_name", "")).strip()
        if (
            name
            and name.lower().replace("ё", "е") in idea_norm
            and row.get("is_active") is not True
        ):
            warnings.append(
                f"Услуга «{name}» из идеи недоступна (Скоро/неактивна): "
                "не включена, нужен ближайший подтверждённый вариант."
            )
    hashtags = tuple(
        tag
        for tag, geo in facts.hashtags
        if hashtag_allowed_for(geo, location_id)
        and (
            not is_promotional_hashtag(tag)
            or (promo_intent and bool(promotions))
        )
    )
    if not hashtags:
        warnings.append("Нет разрешённых хештегов для платформы/локации.")
    if not templates:
        warnings.append(TEMPLATES_WARNING)
    if catalog_miss and not promo_post:
        warnings.append(
            "В каталоге не найдено позиции из идеи: пост без утверждения "
            "наличия и цены."
        )
    if require_supply_note:
        warnings.append(
            "Тема требует подтверждения поставки: используйте "
            "«Наличие уточняйте перед поездкой»."
        )
    profile = {
        key: str(facts.profile.get(key, "")).strip()
        for key in ("address", "hours", "phone", "telegram", "booking_url")
        if str(facts.profile.get(key, "")).strip()
    }
    if "phone" in profile:
        # В таблице телефон может быть числом без «+7» — в промпт отдаём формат.
        profile["phone"] = display_phone(profile["phone"])
    topics = tuple(facts.topics[:TOPICS_LIMIT])
    if alcohol_mode in (alcohol.MODE_SOFT, alcohol.MODE_BLOCK):
        kept_topics = tuple(
            row for row in topics if not alcohol.topic_is_alcohol(row)
        )
        if len(kept_topics) < len(topics):
            warnings.append(
                f"Исключены темы про алкоголь: {len(topics) - len(kept_topics)}."
            )
        topics = kept_topics
    return PromptFacts(
        profile=profile,
        services=services,
        products=products,
        promotions=promotions,
        promo_intent=promo_intent,
        cta=tuple(facts.all_cta()),
        hashtags=hashtags,
        season_note=facts.season_note,
        topics=topics,
        templates=templates,
        warnings=tuple(dict.fromkeys(warnings)),
    )


def _profile_block(profile: dict[str, str]) -> list[str]:
    lines: list[str] = []
    labels = {
        "address": "адрес",
        "hours": "часы",
        "phone": "телефон",
        "telegram": "Telegram",
        "booking_url": "онлайн-запись",
    }
    for key, label in labels.items():
        if profile.get(key):
            lines.append(f"- {label}: {profile[key]}")
    return lines


def _services_block(services: tuple[dict, ...]) -> list[str]:
    lines: list[str] = []
    for row in services:
        name = str(row.get("entity_name", "")).strip()
        price = row.get("price_value")
        price_text = f" — {price} ₽" if price is not None else ""
        lines.append(f"- {name}{price_text}")
    return lines


def _products_block(products: tuple[dict, ...]) -> list[str]:
    lines: list[str] = []
    for row in products:
        name = str(row.get("entity_name", "")).strip()
        price = row.get("price_value")
        unit = str(row.get("unit", "")).strip().rstrip(".")
        price_text = (
            f" — {price} ₽" + (f"/{unit}" if unit else "")
            if price is not None
            else ""
        )
        lines.append(f"- {name}{price_text}")
    return lines


def _promotions_block(
    promotions: tuple[dict, ...],
    post_date: date,
) -> list[str]:
    """Акции целиком: название, условия, ограничения и срок действия."""
    lines: list[str] = []
    for row in promotions:
        name = str(row.get("entity_name", "")).strip()
        lines.append(f"- {name}")
        conditions = str(row.get("conditions", "")).strip()
        if conditions:
            lines.append(f"  Условия: {conditions}")
        restrictions = str(row.get("restrictions", "")).strip()
        if restrictions:
            lines.append(f"  Ограничения: {restrictions}")
        until = format_valid_until(row.get("valid_until", ""), post_date=post_date)
        if until:
            lines.append(f"  Действует до: {until}")
    return lines


def promotions_block(
    promotions: tuple[dict, ...],
    post_date: date,
) -> str:
    """Текстовый блок действующих акций для промптов (дословно)."""
    return "\n".join(_promotions_block(promotions, post_date))


def _topics_block(topics: tuple[dict, ...]) -> list[str]:
    lines: list[str] = []
    for row in topics:
        name = str(row.get("entity_name", "")).strip()
        notes = " ".join(str(note) for note in (row.get("notes") or ()))
        if not name and not notes:
            continue
        lines.append(f"- {name}" + (f": {notes}" if notes else ""))
    return lines


def build_post_prompt(
    plan_row: dict[str, str],
    facts: Facts,
    *,
    platform: str,
    today: date,
    templates: str = "",
    min_chars: int = 200,
    required_disclaimers: tuple[str, ...] = (),
    recent_publications: tuple[dict[str, str], ...] = (),
    catalog_miss: bool = False,
    require_supply_note: bool = False,
    supply_markers: tuple[str, ...] = (),
) -> tuple[str, str]:
    """Возвращает system и user промпта; только подтверждённые факты."""
    post_date = _post_date(plan_row, today)
    prepared = collect_prompt_facts(
        plan_row,
        facts,
        platform=platform,
        today=today,
        templates=templates,
        catalog_miss=catalog_miss,
        require_supply_note=require_supply_note,
    )
    alcohol_mode = alcohol.policy_mode()
    supply_rule_text = SUPPLY_CONFIRMATION_RULE
    if supply_markers:
        supply_rule_text += " Маркеры наличия: " + ", ".join(
            f"«{marker}»" for marker in supply_markers
        ) + "."
    promo_post = prepared.promo_intent and bool(prepared.promotions)
    catalog_rule_active = catalog_miss and not promo_post
    system = (
        "Ты — редактор контента для соцсетей.\n"
        "Используй только факты из блока «Подтверждённые факты».\n"
        "Верни строго JSON без markdown:\n"
        '{"title": "...", "text": "...", "hashtags": "...", '
        '"cta": "...", "visual_description": "...", "notes": "..."}\n\n'
        "Запрещено:\n"
        "- придумывать цены, акции, услуги, товары, сроки, адреса, часы;\n"
        "- придумывать дату и время публикации;\n"
        "- не упоминать «сайт» (есть только онлайн-запись по ссылке из профиля);\n"
        "- агрессивный CTA («успей», «только сегодня», «последний шанс»);\n"
        "- медицинские обещания и гарантии результата;\n"
        "- переносить факты другой локации;\n"
        "- услуги «Скоро» и услуги вне прайса;\n"
        "- утверждать наличие товара без формулировки "
        "«Наличие уточняйте перед поездкой».\n"
        "Все цены указаны в рублях. Пиши цену в формате '700 ₽'. "
        "Не переводи и не пересчитывай, не округляй, не придумывай "
        "цены, скидки и комплекты.\n"
        + (ALCOHOL_RULE + "\n" if alcohol_mode else "")
        + (
            PROMO_VERBATIM_RULE + "\n" + PROMO_NO_PRODUCTS_RULE + "\n"
            if promo_post
            else "Назови минимум один активный товар или услугу, связанные с темой, "
            "с точным названием и ценой, если они есть в подтверждённых фактах.\n"
        )
        + "CTA — только один, только из разрешённого списка; не используй "
        "«ссылка в профиле», «по ссылке в профиле», "
        "«делитесь в комментариях», «пишите в комментариях».\n"
        "Хештеги — ровно 3–4, только из разрешённого списка; "
        "не используй адресные теги (улица, дом).\n"
        "Не повторяй тему, заголовок, CTA или набор хештегов "
        "из недавних публикаций.\n"
        f"Текст не короче {min_chars} символов.\n"
        + (
            "Обязательный дисклеймер: "
            + ", ".join(required_disclaimers)
            + ".\n"
            if required_disclaimers
            else ""
        )
        + (CATALOG_MISS_RULE + "\n" if catalog_rule_active else "")
        + (supply_rule_text + "\n" if require_supply_note else "")
        + PUBLICATION_TIME_RULE + "\n"
        + DISCLAIMER_LAYOUT_RULE + "\n"
        + f"{VISUAL_RULE}\n"
        "visual_description — один конкретный кадр, не серия и не «примеры работ», "
        "если фото нет.\n"
        "Тон: спокойный, экспертный, без канцелярита."
    )
    theme = str(plan_row.get("topic", "")).strip()
    idea = str(plan_row.get("idea", "")).strip()
    blocks = [
        f"Локация: {facts.label} ({plan_row.get('location_id', '')})",
        f"Дата поста: {post_date.isoformat()}",
        f"Формат: {plan_row.get('format', '')}; платформа: {platform}",
        f"Тема: {theme}",
        f"Идея: {idea}",
        "",
        "Подтверждённые факты:",
    ]
    profile_lines = _profile_block(prepared.profile)
    if profile_lines:
        blocks.append("Профиль:")
        blocks.extend(profile_lines)
    if prepared.services:
        blocks.append("Активные услуги:")
        blocks.extend(_services_block(prepared.services))
    if prepared.products:
        blocks.append("Товары:")
        blocks.extend(_products_block(prepared.products))
    if prepared.promotions:
        blocks.append("Действующие акции:")
        blocks.extend(_promotions_block(prepared.promotions, post_date))
    if prepared.topics:
        blocks.append("Темы и подсказки из базы знаний:")
        blocks.extend(_topics_block(prepared.topics))
    if prepared.cta:
        blocks.append("Разрешённые CTA:")
        blocks.extend(f"- {item}" for item in prepared.cta)
    if prepared.hashtags:
        blocks.append("Разрешённые хештеги:")
        blocks.extend(f"- {tag}" for tag in prepared.hashtags)
    if prepared.season_note:
        blocks.append(prepared.season_note)
    if prepared.templates:
        blocks.append("Шаблоны/примеры:\n" + prepared.templates)
    else:
        blocks.append(
            "Шаблоны/примеры: нет данных, используй нейтральную структуру."
        )
    if recent_publications:
        blocks.append("Недавние публикации (не повторять):")
        for publication in recent_publications:
            parts = [
                str(publication.get("date", "")).strip(),
                str(publication.get("topic", "")).strip(),
                str(publication.get("title", "")).strip(),
            ]
            cta = str(publication.get("cta", "")).strip()
            tags = str(publication.get("hashtags", "")).strip()
            line = " · ".join(part for part in parts if part)
            if cta:
                line += f" · CTA: {cta}"
            if tags:
                line += f" · {tags}"
            if line:
                blocks.append(f"- {line}")
    else:
        blocks.append("Недавних публикаций нет.")
    blocks.extend(
        [
            "",
            "Ограничения:",
            f"- Текст не короче {min_chars} символов.",
            (
                "- Обязательный дисклеймер: "
                + ", ".join(required_disclaimers)
                + "."
                if required_disclaimers
                else "- Обязательных дисклеймеров нет."
            ),
            "- Если услуга из идеи отсутствует в активном прайсе или «Скоро» — "
            "не включай её и укажи это в notes.",
            "- Телефон указывай только в формате профиля; не придумывай контакты.",
            "- Один CTA только из списка выше; не используй "
            "«ссылка в профиле» и «делитесь в комментариях».",
            "- Хештеги — 3–4 только из разрешённого списка; без адресных тегов.",
            "- Не добавляй факты, которых нет выше.",
            "- Если данных не хватает — не придумывай, укажи в notes.",
            DISCLAIMER_LAYOUT_RULE,
            *([PROMO_VERBATIM_RULE, PROMO_NO_PRODUCTS_RULE] if promo_post else []),
            PUBLICATION_TIME_RULE,
            *([CATALOG_MISS_RULE] if catalog_rule_active else []),
            *([supply_rule_text] if require_supply_note else []),
            *([ALCOHOL_RULE] if alcohol_mode else []),
            VISUAL_RULE,
        ]
    )
    return system, "\n".join(blocks)

"""Подготовка подтверждённых фактов и structured-промпта для поста."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from ..knowledge.locations import LOCATION_TK, ZH_LOCATIONS, hashtag_allowed_for
from .entities import contains_name
from .facts import Facts

_DATE_IN_TEXT = re.compile(r"\d{2}\.\d{2}(?:\.\d{4})?")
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
TOPICS_LIMIT = 10


@dataclass(frozen=True)
class PromptFacts:
    """Только подтверждённые и актуальные на дату поста факты."""

    profile: dict[str, str] = field(default_factory=dict)
    services: tuple[dict, ...] = ()
    products: tuple[dict, ...] = ()
    promotions: tuple[dict, ...] = ()
    cta: tuple[str, ...] = ()
    hashtags: tuple[str, ...] = ()
    season_note: str = ""
    templates: str = ""
    topics: tuple[dict, ...] = ()
    warnings: tuple[str, ...] = ()


def parse_valid_until(value: object, *, post_date: date) -> date | None:
    """Парсит «Действует до»: dd.mm.yyyy или dd.mm; иначе None."""
    text = " ".join(str(value or "").split())
    match = _DATE_IN_TEXT.search(text)
    if match is None:
        return None
    raw = match.group(0)
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%d.%m"):
        try:
            parsed = datetime.strptime(raw, fmt)
        except ValueError:
            continue
        if fmt == "%d.%m":
            parsed = parsed.replace(year=post_date.year)
        return parsed.date()
    return None


def _post_date(plan_row: dict[str, str], fallback: date) -> date:
    try:
        return date.fromisoformat(str(plan_row.get("date", "")).strip())
    except ValueError:
        return fallback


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
                + "» исключена: не удалось разобрать «Действует до»."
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
    if any(contains_name(fields, trigger) for trigger in values):
        return True
    idea_words = [
        word
        for word in _norm(
            f"{plan_row.get('topic', '')} {plan_row.get('idea', '')}"
        ).split()
        if len(word) >= 4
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
            word in name_word or name_word in word
            for word in idea_words
            for name_word in name_words
        )
        if not related:
            continue
        notes = _norm(
            " ".join(str(note) for note in (row.get("notes") or ()))
        )
        if any(contains_name(notes, trigger) for trigger in values):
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
    services = _active_services(facts) if location_id == LOCATION_TK else ()
    products = tuple(facts.products) if location_id in ZH_LOCATIONS else ()
    if not services and not products:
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
    promotions = _actual_promotions(facts, post_date, warnings)
    hashtags = tuple(
        tag
        for tag, geo in facts.hashtags
        if hashtag_allowed_for(geo, location_id)
    )
    if not hashtags:
        warnings.append("Нет разрешённых хештегов для платформы/локации.")
    if not templates:
        warnings.append(TEMPLATES_WARNING)
    if catalog_miss:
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
    return PromptFacts(
        profile=profile,
        services=services,
        products=products,
        promotions=promotions,
        cta=tuple(facts.all_cta()),
        hashtags=hashtags,
        season_note=facts.season_note,
        topics=tuple(facts.topics[:TOPICS_LIMIT]),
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
        unit = str(row.get("unit", "")).strip()
        price_text = (
            f" — {price} ₽" + (f"/{unit}" if unit else "")
            if price is not None
            else ""
        )
        lines.append(f"- {name}{price_text}")
    return lines


def _promotions_block(promotions: tuple[dict, ...]) -> list[str]:
    lines: list[str] = []
    for row in promotions:
        name = str(row.get("entity_name", "")).strip()
        until = str(row.get("valid_until", "")).strip()
        lines.append(f"- {name}" + (f" (до {until})" if until else ""))
    return lines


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
    supply_rule_text = SUPPLY_CONFIRMATION_RULE
    if supply_markers:
        supply_rule_text += " Маркеры наличия: " + ", ".join(
            f"«{marker}»" for marker in supply_markers
        ) + "."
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
        "Назови минимум один активный товар или услугу, связанные с темой, "
        "с точным названием и ценой, если они есть в подтверждённых фактах.\n"
        "CTA — только один, только из разрешённого списка; не используй "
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
        + (CATALOG_MISS_RULE + "\n" if catalog_miss else "")
        + (supply_rule_text + "\n" if require_supply_note else "")
        + PUBLICATION_TIME_RULE + "\n"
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
        blocks.extend(_promotions_block(prepared.promotions))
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
            PUBLICATION_TIME_RULE,
            *([CATALOG_MISS_RULE] if catalog_miss else []),
            *([supply_rule_text] if require_supply_note else []),
            VISUAL_RULE,
        ]
    )
    return system, "\n".join(blocks)

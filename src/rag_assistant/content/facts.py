"""Детерминированная выборка фактов из базы знаний."""

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from ..knowledge.locations import (
    LOCATION_TK_SHARED,
    ZH_LOCATIONS,
    hashtag_allowed_for,
    is_salon_location,
    location_label,
    profile_locations,
    salon_branch,
)
from ..knowledge.normalize import format_display_date, parse_valid_until
from ..knowledge.search import KnowledgeHit, find_by_metadata, search_knowledge
from .calendar import season_context
from .dates import project_today
from .policies import (
    DEFAULT_POLICY_DIR,
    content_generic_words_for_location,
    hashtag_niche_for_location,
    location_names_for_location,
)
from .safety import AVAILABILITY_PHRASE

MAX_ROWS_PER_SHEET = 400

# Идея про акции: проверяем лист 07, а не каталог товаров.
PROMOTION_INTENT_KEYS = ("акци", "скидк", "предзаказ", "спецпредложение")
_PROMO_NEGATION = re.compile(
    r"\bбез\s+(?:\w+\s+){0,2}(?:акци\w*|скидк\w*|распродаж\w*|спецпредложен\w*)"
    r"|\bне\s+(?:про\s+)?(?:акци\w*|скидк\w*)"
)
# Хештеги про акции: не подставляются, если у поста нет действующей акции.
PROMO_HASHTAG_MARKERS = ("акци", "скидк", "распродаж")


def has_promotion_intent(text: object) -> bool:
    """True, если тема или идея просит акции, скидки или спецпредложение."""
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if _PROMO_NEGATION.search(normalized):
        return False
    return any(key in normalized for key in PROMOTION_INTENT_KEYS)


def is_promotional_hashtag(tag: object) -> bool:
    """Хештег относится к акциям/скидкам (например, #АкцииМосковскаяОбласть)."""
    normalized = str(tag or "").lower().replace("ё", "е")
    return any(marker in normalized for marker in PROMO_HASHTAG_MARKERS)


def _promo_valid_until_date(row: dict) -> date | None:
    """Срок акции из ``valid_until`` (ISO, ДД.ММ.ГГГГ, «до 14.01.2027»)."""
    raw = " ".join(str(row.get("valid_until", "")).split())
    if not raw:
        return None
    iso = parse_valid_until(raw)
    if iso is None:
        match = re.search(
            r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})(?!\d)", raw
        )
        if match is not None:
            day, month, year = match.groups()
            if len(year) == 2:
                year = "20" + year
            iso = f"{year}-{int(month):02d}-{int(day):02d}"
    if iso is None:
        return None
    try:
        return date.fromisoformat(iso[:10])
    except ValueError:
        return None


def actual_promotions_on(facts: "Facts", target_date: date) -> tuple[dict, ...]:
    """Подтверждённые акции, действующие на дату публикации."""
    actual: list[dict] = []
    for row in facts.promotions:
        if row.get("promo_available") is not True:
            continue
        until = _promo_valid_until_date(row)
        if until is None or until < target_date:
            continue
        actual.append(row)
    return tuple(actual)


def hashtag_geos_for_post(
    facts: "Facts",
    *,
    request_text: object = "",
    post_date: date | None = None,
) -> dict[str, str]:
    """Разрешённые гео-хештеги поста без акционных, если акции нет."""
    target = post_date or project_today()
    promo_allowed = has_promotion_intent(request_text) and bool(
        actual_promotions_on(facts, target)
    )
    result: dict[str, str] = {}
    for tag, geo in facts.hashtags:
        if is_promotional_hashtag(tag) and not promo_allowed:
            continue
        result[tag] = geo
    return result


@dataclass(frozen=True)
class Facts:
    """Подтверждённые данные локации для генерации контента."""

    location_id: str
    profile: dict = field(default_factory=dict)
    services: tuple[dict, ...] = ()
    products: tuple[dict, ...] = ()
    promotions: tuple[dict, ...] = ()
    topics: tuple[dict, ...] = ()
    cta: tuple[str, ...] = ()
    hashtags: tuple[tuple[str, str], ...] = ()
    season_note: str = ""
    warnings: tuple[str, ...] = ()
    policy_dir: Path | None = None

    @property
    def label(self) -> str:
        return location_label(self.location_id)

    @property
    def promotions_available(self) -> tuple[dict, ...]:
        return tuple(
            promo for promo in self.promotions if promo.get("promo_available") is True
        )

    @property
    def has_no_promotions(self) -> bool:
        return bool(self.promotions) and not self.promotions_available

    def prices(self) -> set[str]:
        """Все подтверждённые цены (для проверки выдуманных чисел)."""
        values: set[str] = set()
        for row in (*self.services, *self.products, *self.promotions):
            for key in ("price_value", "price_senior"):
                value = row.get(key)
                if value is None:
                    continue
                values.add(str(value).split(".")[0])
        return values

    def entity_names(self) -> list[str]:
        names: list[str] = []
        for row in (*self.services, *self.products, *self.promotions, *self.topics):
            name = str(row.get("entity_name", "")).strip()
            if name:
                names.append(name)
        return names

    def hashtag_geo(self) -> dict[str, str]:
        return {tag: geo for tag, geo in self.hashtags}

    def categories(self) -> list[str]:
        """Подтверждённые категории и подкатегории для безопасных замен."""
        values: list[str] = []
        for row in (*self.services, *self.products):
            for key in ("category", "subcategory"):
                value = str(row.get(key, "")).strip()
                if value and value not in values:
                    values.append(value)
        return values

    def price_map(self) -> dict[str, set[str]]:
        """Цены по конкретным позициям: название → допустимые значения."""
        mapping: dict[str, set[str]] = {}
        for row in (*self.services, *self.products, *self.promotions):
            name = str(row.get("entity_name", "")).strip()
            if not name:
                continue
            allowed = mapping.setdefault(name, set())
            for key in ("price_value", "price_senior"):
                value = row.get(key)
                if value is None:
                    continue
                allowed.add(str(value).split(".")[0])
        return mapping

    def soon_services(self) -> list[str]:
        """Услуги со статусом «Скоро» — их нельзя рекламировать как доступные."""
        return [
            str(row.get("entity_name", ""))
            for row in self.services
            if row.get("is_active") is False
        ]

    def promotion_names(self) -> list[str]:
        """Подтверждённые названия акций (для проверки акционных формулировок)."""
        return [
            str(row.get("entity_name", ""))
            for row in self.promotions_available
            if row.get("entity_name")
        ]

    @property
    def neutral_cta(self) -> str:
        """Безопасный CTA, если в листе 05 нет подходящего."""
        if is_salon_location(self.location_id):
            return "Свободные окна уточняйте у администратора."
        return "Наличие уточняйте перед поездкой."

    def all_cta(self) -> list[str]:
        """Разрешённые CTA: из листа 05 плюс нейтральный вариант."""
        values = [cta for cta in self.cta if cta]
        if self.neutral_cta not in values:
            values.append(self.neutral_cta)
        return values

    def protected_names(self):
        """Названия локаций, бренда, контактов и CTA: не товары и услуги."""
        resolved = self.policy_dir or DEFAULT_POLICY_DIR
        names = []

        def add(value):
            text = " ".join(str(value or "").split())
            if text and text not in names:
                names.append(text)

        for name in location_names_for_location(
            self.location_id, policy_dir=resolved
        ):
            add(name)
        for name in content_generic_words_for_location(
            self.location_id, policy_dir=resolved
        ):
            add(name)
        add(self.label)
        add(self.profile.get("entity_name", ""))
        address = str(self.profile.get("address", ""))
        for token in re.findall(r"[0-9A-Za-zА-Яа-яЁё][\w\-]{2,}", address):
            add(token)
        for cta in self.all_cta():
            add(cta)
        return names


    def is_empty(self) -> bool:
        return not (self.profile or self.services or self.products)


    def context(self, max_chars: int = 7000, *, include_promotions: bool = True) -> str:
        """Собирает текстовый контекст только из подтверждённых полей."""
        blocks: list[str] = []
        if self.season_note:
            blocks.append(self.season_note)
        profile = self.profile
        if profile:
            lines = [f"Профиль локации «{self.label}»:"]
            for key, label in (
                ("address", "адрес"),
                ("hours", "часы"),
                ("phone", "телефон"),
                ("telegram", "Telegram"),
                ("booking_url", "онлайн-запись"),
            ):
                if profile.get(key):
                    value = profile[key]
                    if key == "phone":
                        # В таблице телефон может быть числом без «+7».
                        from .contacts import display_phone

                        value = display_phone(value)
                    lines.append(f"— {label}: {value}")
            blocks.append("\n".join(lines))

        if self.services:
            lines = ["Услуги и цены (только подтверждённые позиции):"]
            for row in self.services:
                parts = []
                if row.get("price_value") is not None:
                    parts.append(f"мастер {row['price_value']} ₽")
                if row.get("price_senior") is not None:
                    parts.append(f"старший мастер {row['price_senior']} ₽")
                price_text = ", ".join(parts) if parts else "цена не указана"
                status = row.get("service_status", "")
                status_text = f", статус: {status}" if status else ""
                lines.append(
                    f"— {row.get('entity_name', '')}: {price_text}{status_text}"
                )
            blocks.append("\n".join(lines))

        if self.products:
            lines = [
                "Товары локации (наличие не подтверждено, используйте "
                f"формулировку «{AVAILABILITY_PHRASE}»):"
            ]
            for row in self.products:
                price = row.get("price_value")
                unit = str(row.get("unit", "")).strip().rstrip(".")
                if price is not None:
                    price_text = f"{price} ₽" + (f"/{unit}" if unit else "")
                else:
                    price_text = "цена не указана"
                lines.append(
                    f"— [{row.get('category', '')}] "
                    f"{row.get('entity_name', '')}: {price_text}"
                )
            blocks.append("\n".join(lines))

        if include_promotions and self.promotions_available:
            lines = ["Действующие акции (подтверждены в базе):"]
            for row in self.promotions_available:
                until = format_display_date(row.get("valid_until", ""))
                lines.append(
                    f"— {row.get('entity_name', '')}"
                    + (f" (до {until})" if until else "")
                )
            blocks.append("\n".join(lines))
        elif include_promotions and self.has_no_promotions:
            blocks.append(
                "Акции: в базе знаний указано «Акции отсутствуют». "
                "Акционные посты создавать нельзя."
            )

        if self.topics:
            lines = ["Темы и рубрики из базы знаний:"]
            for row in self.topics:
                line = (
                    f"— {row.get('entity_id', '')} / {row.get('category', '')}: "
                    f"{row.get('entity_name', '')}"
                )
                notes = row.get("notes") or ()
                if notes:
                    line += " — " + "; ".join(str(note) for note in notes)
                lines.append(line)
            blocks.append("\n".join(lines))

        if self.cta or self.neutral_cta:
            blocks.append(
                "Разрешённые CTA (только из этого списка):\n"
                + "\n".join(f"— {item}" for item in self.all_cta())
            )

        if self.hashtags:
            tags = ", ".join(tag for tag, _geo in self.hashtags)
            blocks.append(f"Разрешённые хештеги (только из этого списка): {tags}")

        return "\n\n".join(blocks)[:max_chars]


def _metadata_rows(hits: list[KnowledgeHit]) -> tuple[dict, ...]:
    return tuple(hit.metadata for hit in hits)


_STRUCTURAL_ROW_KEYS = {
    "Лист",
    "ID",
    "Ниша",
    "location_id",
    "Рубрика",
    "Тема",
    "Формат",
    "Статус",
}

# Поля акции, которые хранятся только в тексте чанка, а не в метаданных.
_PROMOTION_TEXT_KEYS = {"Условия": "conditions", "Ограничения": "restrictions"}


def _row_notes(text: str) -> tuple[str, ...]:
    """Дополнительные поля строки чанка как есть: «Что подготовить…» и др."""
    notes: list[str] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        if key.strip() in _STRUCTURAL_ROW_KEYS or not value.strip():
            continue
        if line not in notes:
            notes.append(line)
    return tuple(notes)


def _promotion_rows(hits: list[KnowledgeHit]) -> tuple[dict, ...]:
    """Метаданные акции плюс условия и ограничения из текста чанка."""
    rows: list[dict] = []
    for hit in hits:
        row = dict(hit.metadata)
        for raw_line in str(hit.text or "").splitlines():
            line = raw_line.strip()
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            label = _PROMOTION_TEXT_KEYS.get(key.strip())
            if label and value.strip() and not row.get(label):
                row[label] = value.strip()
        rows.append(row)
    return tuple(rows)


def _topic_rows(hits: list[KnowledgeHit]) -> tuple[dict, ...]:
    """Метаданные темы плюс заметки из текста чанка (без переиндексации)."""
    rows: list[dict] = []
    for hit in hits:
        row = dict(hit.metadata)
        notes = _row_notes(hit.text)
        if notes:
            row["notes"] = notes
        rows.append(row)
    return tuple(rows)


def _brand_bound_hashtag(tag: str, location_id: str) -> bool:
    """Хештег содержит слово из названия локации (брендовый тег)."""
    label = location_label(location_id).lower().replace("ё", "е")
    tokens = [token for token in re.findall(r"[0-9a-zа-я]+", label) if len(token) > 3]
    normalized = re.sub(r"[^0-9a-zа-я]+", "", tag.lower().replace("ё", "е"))
    return any(token in normalized for token in tokens)


@dataclass(frozen=True)
class Coverage:
    """Оценка того, есть ли в базе данные по свободному запросу."""

    covered: bool
    best_entity: str = ""
    distance: float = 1.0


def assess_request_coverage(
    request: str,
    location_id: str,
    *,
    collection=None,
    threshold: float = 0.66,
) -> Coverage:
    """Проверяет, подтверждён ли запрос данными базы знаний.

    Если ближайшая позиция далеко по эмбеддингам, ассистент обязан
    запросить уточнение, а не придумывать товар или услугу.
    Для идей про акции проверяется лист 07, а не каталог товаров.
    """
    if has_promotion_intent(request):
        return _promotion_coverage(location_id, collection)
    salon = is_salon_location(location_id) or location_id == LOCATION_TK_SHARED
    sheet_key = "price" if salon else "products"
    hits = search_knowledge(
        request,
        top_k=1,
        collection=collection,
        location_id=location_id,
        sheet_key=sheet_key,
        chunk_kind="row",
    )
    if not hits:
        return Coverage(covered=False)
    best = hits[0]
    return Coverage(
        covered=best.distance <= threshold,
        best_entity=str(best.metadata.get("entity_name", "")),
        distance=best.distance,
    )


def _promotion_coverage(location_id: str, collection) -> Coverage:
    """Покрытие акционной идеи: есть ли актуальные акции листа 07."""
    hits = find_by_metadata(
        sheet_key="promotions",
        location_id=location_id,
        chunk_kind="row",
        collection=collection,
        top_k=MAX_ROWS_PER_SHEET,
    )
    today_iso = project_today().isoformat()
    for hit in hits:
        metadata = hit.metadata
        if metadata.get("promo_available") is not True:
            continue
        until = parse_valid_until(str(metadata.get("valid_until", "")))
        if until is not None and until < today_iso:
            continue
        return Coverage(
            covered=True,
            best_entity=str(metadata.get("entity_name", "")),
            distance=0.0,
        )
    return Coverage(covered=False)



def _select_profile(hits: list[KnowledgeHit], location_id: str) -> dict:
    """Выбирает профиль нужной точки из выдачи по набору кодов.

    У салона два кода на один филиал (``TK`` и ``TK_BB``), поэтому профиль
    ищется по обоим; при равенстве кодов приоритет у точного совпадения.
    """
    if not hits:
        return {}
    target = str(location_id or "").strip()
    for hit in hits:
        if str(hit.metadata.get("location_id", "")).strip() == target:
            return dict(hit.metadata)
    branch = salon_branch(target)
    if branch:
        for hit in hits:
            code = str(hit.metadata.get("location_id", "")).strip()
            if salon_branch(code) == branch:
                return dict(hit.metadata)
    return dict(hits[0].metadata)


def collect_profile(
    location_id: str,
    *,
    collection=None,
    limit: int = MAX_ROWS_PER_SHEET,
) -> dict:
    """Профиль локации из листа «01_Профиль бизнеса» (метаданные строки).

    Переиспользует тот же поиск и выбор строки, что и :func:`collect_facts`:
    адрес, часы, телефон, Telegram и ссылка онлайн-записи приходят из таблицы.
    """
    profile_codes = profile_locations(location_id) or [location_id]
    profile_hits: list[KnowledgeHit] = []
    for code in profile_codes:
        for hit in find_by_metadata(
            sheet_key="profile",
            location_id=code,
            chunk_kind="row",
            collection=collection,
            top_k=limit,
        ):
            if hit not in profile_hits:
                profile_hits.append(hit)
    return _select_profile(profile_hits, location_id)


def collect_facts(
    location_id: str,
    *,
    platform: str = "Telegram",
    collection=None,
    limit: int = MAX_ROWS_PER_SHEET,
    today: date | None = None,
    policy_dir: Path | None = None,
) -> Facts:
    """Собирает факты локации из коллекции ``knowledge`` без выдумывания."""
    warnings: list[str] = []
    resolved_policy_dir = policy_dir or DEFAULT_POLICY_DIR
    hashtag_niche = hashtag_niche_for_location(
        location_id, policy_dir=resolved_policy_dir
    )

    profile_codes = profile_locations(location_id) or [location_id]
    profile_hits: list[KnowledgeHit] = []
    for code in profile_codes:
        for hit in find_by_metadata(
            sheet_key="profile",
            location_id=code,
            chunk_kind="row",
            collection=collection,
            top_k=limit,
        ):
            if hit not in profile_hits:
                profile_hits.append(hit)
    profile = _select_profile(profile_hits, location_id)
    if not profile:
        warnings.append("Профиль локации не найден в базе знаний")

    salon = is_salon_location(location_id) or location_id == LOCATION_TK_SHARED
    service_hits = (
        find_by_metadata(
            sheet_key="price",
            location_id=location_id,
            chunk_kind="row",
            collection=collection,
            top_k=limit,
        )
        if salon
        else []
    )
    product_hits = (
        find_by_metadata(
            sheet_key="products",
            location_id=location_id,
            chunk_kind="row",
            collection=collection,
            top_k=limit,
        )
        if location_id in ZH_LOCATIONS
        else []
    )
    promotion_hits = find_by_metadata(
        sheet_key="promotions",
        location_id=location_id,
        chunk_kind="row",
        collection=collection,
        top_k=limit,
    )
    topic_hits = find_by_metadata(
        sheet_key="topics",
        location_id=location_id,
        chunk_kind="row",
        collection=collection,
        top_k=limit,
    )
    cta_hits = find_by_metadata(
        sheet_key="cta",
        location_id=location_id,
        chunk_kind="row",
        collection=collection,
        top_k=limit,
    )
    hashtag_hits = find_by_metadata(
        sheet_key="hashtags",
        platform=platform,
        chunk_kind="row",
        collection=collection,
        top_k=limit,
    )
    hashtags: list[tuple[str, str]] = []
    dropped_other_niche = 0
    dropped_without_niche = 0
    for hit in hashtag_hits:
        tag = str(hit.metadata.get("entity_name", ""))
        if not tag:
            continue
        geo = str(hit.metadata.get("geo_hint", ""))
        if not hashtag_allowed_for(geo, location_id):
            continue
        niche = " ".join(str(hit.metadata.get("niche", "")).split())
        if hashtag_niche:
            if niche and niche != hashtag_niche:
                dropped_other_niche += 1
                continue
        elif not geo and not _brand_bound_hashtag(tag, location_id):
            dropped_without_niche += 1
            continue
        entry = (tag, geo)
        if entry not in hashtags:
            hashtags.append(entry)
    if dropped_other_niche:
        warnings.append(
            f"Отфильтрованы хештеги другой ниши: {dropped_other_niche}."
        )
    if not hashtag_niche:
        warnings.append(
            "Ниша банка хештегов для локации не задана: используются только "
            "гео- и брендовые теги"
            + (f" (отброшено {dropped_without_niche})." if dropped_without_niche else ".")
        )
    if not hashtags:
        warnings.append(f"В банке хештегов нет подходящих тегов для {platform}")
    if location_id in ZH_LOCATIONS and not product_hits:
        warnings.append("Ассортимент магазина не найден в базе знаний")

    return Facts(
        location_id=location_id,
        profile=dict(profile),
        services=_metadata_rows(service_hits),
        products=_metadata_rows(product_hits),
        promotions=_promotion_rows(promotion_hits),
        topics=_topic_rows(topic_hits),
        cta=tuple(str(hit.metadata.get("entity_name", "")) for hit in cta_hits),
        hashtags=tuple(hashtags),
        season_note=season_context(today or project_today()),
        warnings=tuple(warnings),
        policy_dir=resolved_policy_dir,
    )


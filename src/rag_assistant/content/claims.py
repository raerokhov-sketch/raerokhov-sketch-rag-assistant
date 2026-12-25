"""Извлечение утверждений поста и их подтверждение в facts."""

import re
from datetime import date

from ..knowledge.normalize import parse_valid_until
from .entities import words_match
from .facts import Facts
from .quality_models import ClaimCheck, ContentPolicy

_PRICE_PATTERN = re.compile(
    r"(?<![\w+])(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d+)?)\s*"
    r"(?:₽|руб(?:лей|ля)?\.?|р\.)",
    re.IGNORECASE,
)
_PERCENT_PATTERN = re.compile(r"(\d{1,3})\s*%")
_DMY_DATE_PATTERN = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)")
_DEADLINE_PATTERN = re.compile(
    r"(?:до|не позднее|действует до|срок до)\s+(\d{1,2}\.\d{1,2}\.\d{4})"
)
_PROMO_FIELDS = ("entity_name", "conditions", "restrictions")
_WORD = re.compile(r"[0-9a-zа-яё]+", re.IGNORECASE)
MAX_FACT_REFERENCES = 50
MAX_CTAS = 10
MAX_HASHTAGS = 10


def _norm(text: object) -> str:
    value = str(text or "").lower().replace("ё", "е").replace("\u00a0", " ")
    value = value.replace("«", " ").replace("»", " ").replace('"', " ")
    return " ".join(value.split())


def _digits(value: str) -> str:
    return re.sub(r"[^\d]", "", value)


def _snippet(text: str, start: int, end: int, radius: int = 60) -> str:
    left = max(0, start - radius)
    right = min(len(text), end + radius)
    return " ".join(text[left:right].split())


def _entity_name(row: dict) -> str:
    return str(row.get("entity_name", "")).strip()


def _marker_words(value: str) -> list[str]:
    return [word for word in _WORD.findall(_norm(value)) if len(word) >= 3]


def _words_cover(marker_words: list[str], row_words: list[str]) -> bool:
    if not marker_words or not row_words:
        return False
    return all(
        any(words_match(marker_word, row_word) for row_word in row_words)
        for marker_word in marker_words
    )


def _entity_for_marker(
    rows,
    marker_norm: str,
    *,
    use_category: bool = False,
) -> str:
    """Подтверждённая позиция по названию/основе слова и категории."""
    if not marker_norm:
        return ""
    marker_words = _marker_words(marker_norm)
    for row in rows:
        name = _entity_name(row)
        if not name:
            continue
        name_norm = _norm(name)
        if marker_norm in name_norm:
            return name
        if _words_cover(marker_words, _marker_words(name)):
            return name
        if not use_category:
            continue
        category = str(row.get("category", "")).strip()
        if not category:
            continue
        category_norm = _norm(category)
        if (
            marker_norm == category_norm
            or marker_norm in category_norm
            or category_norm in marker_norm
        ):
            return name
        if _words_cover(marker_words, _marker_words(category)):
            return name
    return ""


# Название должности из таблицы расписания («Мастер маникюра и педикюра»)
# не является утверждением об услуге: маркер услуги внутри должности не
# считается фактом, который нужно подтверждать прайсом.
_POSITION_PREFIX = re.compile(
    r"(?<![а-яa-z])(?:мастер|специалист|технолог|стилист|врач|администратор)"
    r"[а-яa-z]*\s+(?:по\s+)?(?:[а-яa-z0-9-]+\s+){0,2}$"
)


def _only_in_position_context(normalized: str, marker_norm: str) -> bool:
    """True: каждое вхождение маркера стоит внутри названия должности."""
    found = False
    cursor = 0
    while True:
        index = normalized.find(marker_norm, cursor)
        if index < 0:
            return found
        found = True
        prefix = normalized[max(0, index - 60) : index]
        if not _POSITION_PREFIX.search(prefix):
            return False
        cursor = index + len(marker_norm)


def _service_claims(
    text: str,
    normalized: str,
    facts: Facts,
    markers: tuple[str, ...],
) -> list[ClaimCheck]:
    claims: list[ClaimCheck] = []
    used: set[str] = set()
    candidates = [
        (marker, marker_norm, _entity_for_marker(facts.services, marker_norm))
        for marker in markers
        for marker_norm in (_norm(marker),)
        if marker_norm
        and marker_norm in normalized
        and not _only_in_position_context(normalized, marker_norm)
    ]
    has_entity = any(entity for _marker, _norm_, entity in candidates)
    for marker, marker_norm, entity in candidates:
        if not entity and has_entity:
            continue
        key = entity or marker_norm
        if key in used:
            continue
        used.add(key)
        start = normalized.find(marker_norm)
        claims.append(
            ClaimCheck(
                claim_type="service",
                value=entity or marker,
                source_text=_snippet(normalized, start, start + len(marker_norm)),
                confirmed=bool(entity),
                evidence=(
                    f"price:{facts.location_id}:{entity}" if entity else None
                ),
                fact_source="price",
            )
        )
    return claims


def _product_claims(
    text: str,
    normalized: str,
    facts: Facts,
    markers: tuple[str, ...],
    specific: tuple[str, ...] = (),
) -> list[ClaimCheck]:
    claims: list[ClaimCheck] = []
    used: set[str] = set()
    specific_norm = {_norm(marker) for marker in specific if _norm(marker)}
    candidates = [
        (
            marker,
            marker_norm,
            _entity_for_marker(
                facts.products, marker_norm, use_category=True
            ),
        )
        for marker in (*markers, *specific)
        for marker_norm in (_norm(marker),)
        if marker_norm and marker_norm in normalized
    ]
    has_entity = any(
        entity
        for _marker, marker_norm, entity in candidates
        if marker_norm not in specific_norm
    )
    for marker, marker_norm, entity in candidates:
        if not entity and has_entity and marker_norm not in specific_norm:
            continue
        key = entity or marker_norm
        if key in used:
            continue
        used.add(key)
        start = normalized.find(marker_norm)
        claims.append(
            ClaimCheck(
                claim_type="product",
                value=entity or marker,
                source_text=_snippet(normalized, start, start + len(marker_norm)),
                confirmed=bool(entity),
                evidence=(
                    f"products:{facts.location_id}:{entity}" if entity else None
                ),
                fact_source="products",
            )
        )
    return claims


def _price_claims(text: str, facts: Facts) -> list[ClaimCheck]:
    claims: list[ClaimCheck] = []
    price_map = facts.price_map()
    allowed_any = {str(value).split(".")[0] for value in facts.prices()}
    used: set[str] = set()
    for match in _PRICE_PATTERN.finditer(text):
        value = _digits(match.group(1))
        if not value or value in used:
            continue
        used.add(value)
        source = _snippet(text, match.start(), match.end())
        normalized_source = _norm(source)
        evidence: str | None = None
        for name, allowed in price_map.items():
            if _norm(name) and _norm(name) in normalized_source:
                if value in allowed:
                    evidence = f"price:{facts.location_id}:{name}={value}"
                break
        confirmed = evidence is not None or value in allowed_any
        if confirmed and evidence is None:
            evidence = f"facts:prices:{value}"
        claims.append(
            ClaimCheck(
                claim_type="price",
                value=value,
                source_text=source,
                confirmed=confirmed,
                evidence=evidence,
                fact_source="price",
            )
        )
    return claims


def _promo_until(row: dict) -> date | None:
    """Срок акции из ``valid_until``: ISO или ДД.ММ.ГГГГ."""
    raw = " ".join(str(row.get("valid_until", "")).split())
    if not raw:
        return None
    iso = parse_valid_until(raw)
    if iso is None:
        match = _DMY_DATE_PATTERN.search(raw)
        if match is not None:
            day, month, year = match.groups()
            iso = f"{year}-{int(month):02d}-{int(day):02d}"
    if iso is None:
        return None
    try:
        return date.fromisoformat(iso)
    except ValueError:
        return None


def _actual_promotions(facts: Facts, post_date: date) -> list[dict]:
    """Акции, действующие на дату поста: те же, что попадают в промпт."""
    actual: list[dict] = []
    for row in facts.promotions:
        if row.get("promo_available") is not True:
            continue
        until = _promo_until(row)
        if until is None or until < post_date:
            continue
        actual.append(row)
    return actual


def _promotion_fields(row: dict) -> str:
    """Название, условия и ограничения акции в нормализованном виде."""
    return _norm(" ".join(str(row.get(key, "")) for key in _PROMO_FIELDS))


def _promotion_percents(row: dict) -> set[str]:
    return {
        match.group(1) for match in _PERCENT_PATTERN.finditer(_promotion_fields(row))
    }


def _snippet_dates(source: str) -> list[date]:
    dates: list[date] = []
    for match in _DMY_DATE_PATTERN.finditer(source):
        day, month, year = (int(value) for value in match.groups())
        try:
            dates.append(date(year, month, day))
        except ValueError:
            continue
    return dates


def _matching_promotion(
    actual: list[dict],
    source: str,
    percents: set[str],
    dates: list[date],
) -> dict | None:
    """Акция, к которой относится утверждение из сниппета."""
    for row in actual:
        name = _norm(_entity_name(row))
        if name and name in source:
            return row
    for row in actual:
        if percents and not percents <= _promotion_percents(row):
            continue
        if dates:
            until = _promo_until(row)
            if until is None or any(moment > until for moment in dates):
                continue
        return row
    return None


def _promotion_confirmed(
    promo: dict | None,
    percents: set[str],
    dates: list[date],
) -> bool:
    """Подтверждена ли акция: проценты и сроки есть в строке листа 07."""
    if promo is None:
        return False
    if percents and not percents <= _promotion_percents(promo):
        return False
    if dates:
        until = _promo_until(promo)
        if until is None or any(moment > until for moment in dates):
            return False
    return True


def _promotion_claims(
    normalized: str,
    facts: Facts,
    markers: tuple[str, ...],
    actual: list[dict],
) -> list[ClaimCheck]:
    """Акционные утверждения подтверждаются действующими акциями локации."""
    claims: list[ClaimCheck] = []
    used: set[str] = set()
    for marker in markers:
        marker_norm = _norm(marker)
        if not marker_norm or marker_norm == "%":
            continue
        if marker_norm not in normalized or marker_norm in used:
            continue
        used.add(marker_norm)
        start = normalized.find(marker_norm)
        source = _snippet(normalized, start, start + len(marker_norm))
        percents = {
            match.group(1) for match in _PERCENT_PATTERN.finditer(source)
        }
        dates = _snippet_dates(source)
        promo = _matching_promotion(actual, source, percents, dates)
        confirmed = _promotion_confirmed(promo, percents, dates)
        name = _entity_name(promo) if promo is not None else ""
        claims.append(
            ClaimCheck(
                claim_type="promotion",
                value=name or marker,
                source_text=source,
                confirmed=confirmed,
                evidence=(
                    f"promotions:{facts.location_id}:{name}" if confirmed else None
                ),
                fact_source="promotions",
            )
        )
    return claims


def _promotion_evidence(facts: Facts, promo: dict | None) -> str | None:
    if promo is None:
        return None
    return f"promotions:{facts.location_id}:{_entity_name(promo)}"


def _percent_claims(
    normalized: str,
    facts: Facts,
    actual: list[dict],
) -> list[ClaimCheck]:
    """Каждый процент подтверждается Названием, Условиями или Ограничениями."""
    claims: list[ClaimCheck] = []
    seen: set[str] = set()
    for match in _PERCENT_PATTERN.finditer(normalized):
        value = match.group(1)
        if value in seen:
            continue
        seen.add(value)
        source = _snippet(normalized, match.start(), match.end())
        promo = next(
            (row for row in actual if value in _promotion_percents(row)),
            None,
        )
        claims.append(
            ClaimCheck(
                claim_type="promotion",
                value=_entity_name(promo) if promo is not None else f"{value}%",
                source_text=source,
                confirmed=promo is not None,
                evidence=_promotion_evidence(facts, promo),
                fact_source="promotions",
            )
        )
    return claims


def _deadline_claims(
    normalized: str,
    facts: Facts,
    actual: list[dict],
) -> list[ClaimCheck]:
    """Срок «до ДД.ММ.ГГГГ» не может быть позже valid_until акции."""
    claims: list[ClaimCheck] = []
    seen: set[str] = set()
    for match in _DEADLINE_PATTERN.finditer(normalized):
        raw = match.group(1)
        if raw in seen:
            continue
        seen.add(raw)
        try:
            moment = date(
                int(raw[6:10]), int(raw[3:5]), int(raw[0:2])
            )
        except ValueError:
            continue
        source = _snippet(normalized, match.start(), match.end())
        percents = {
            item.group(1) for item in _PERCENT_PATTERN.finditer(source)
        }
        promo = _matching_promotion(actual, source, percents, [moment])
        confirmed = promo is not None and _promotion_confirmed(promo, percents, [moment])
        if promo is None:
            promo = next(
                (
                    row
                    for row in actual
                    if (_promo_until(row) or date.min) >= moment
                ),
                None,
            )
            confirmed = promo is not None
        claims.append(
            ClaimCheck(
                claim_type="promotion",
                value=raw,
                source_text=source,
                confirmed=confirmed,
                evidence=_promotion_evidence(facts, promo) if confirmed else None,
                fact_source="promotions",
            )
        )
    return claims


def _address_claim(
    normalized: str,
    facts: Facts,
    patterns: tuple[str, ...],
) -> ClaimCheck | None:
    match = None
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if match is not None:
            break
    if match is None:
        return None
    marker = match.group(0)
    address = str(facts.profile.get("address", "")).strip()
    normalized_address = _norm(address)
    tokens = [
        token for token in _WORD.findall(normalized_address) if len(token) > 2
    ]
    digits = [token for token in tokens if token.isdigit()]
    matched = sum(1 for token in tokens if token in normalized)
    confirmed = bool(tokens) and all(token in normalized for token in digits) and (
        matched * 2 >= len(tokens)
    )
    return ClaimCheck(
        claim_type="address",
        value=address or marker,
        source_text=_snippet(normalized, match.start(), match.end()),
        confirmed=confirmed,
        evidence=(
            f"profile:{facts.location_id}:address" if confirmed else None
        ),
        fact_source="profile",
    )


def _normalize_time(value: str) -> str:
    return value.replace(".", ":")


def _time_present(value: str, hours: str) -> bool:
    if ":" in value:
        return value in hours
    return (
        re.search(rf"(?<!\d){re.escape(value)}(?!\d)", hours) is not None
    )


def _hours_claims(
    text: str,
    facts: Facts,
    patterns: tuple[str, ...],
) -> list[ClaimCheck]:
    hours = _norm(facts.profile.get("hours", "")).replace(".", ":")
    claims: list[ClaimCheck] = []
    seen: set[str] = set()
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            if match.lastindex is None or match.lastindex < 2:
                continue
            start = _normalize_time(match.group(1))
            end = _normalize_time(match.group(2))
            key = f"{start}-{end}"
            if key in seen:
                continue
            seen.add(key)
            confirmed = _time_present(start, hours) and _time_present(end, hours)
            claims.append(
                ClaimCheck(
                    claim_type="hours",
                    value=key,
                    source_text=_snippet(text, match.start(), match.end()),
                    confirmed=confirmed,
                    evidence=(
                        f"profile:{facts.location_id}:hours" if confirmed else None
                    ),
                    fact_source="profile",
                )
            )
    return claims


def _availability_claims(
    normalized: str,
    policy: ContentPolicy,
) -> list[ClaimCheck]:
    claims: list[ClaimCheck] = []
    used: set[str] = set()
    for marker in policy.claim_markers.get("availability", ()):
        marker_norm = _norm(marker)
        if not marker_norm or marker_norm not in normalized or marker_norm in used:
            continue
        used.add(marker_norm)
        start = normalized.find(marker_norm)
        claims.append(
            ClaimCheck(
                claim_type="availability",
                value=marker,
                source_text=_snippet(normalized, start, start + len(marker_norm)),
                confirmed=False,
                evidence=None,
                fact_source="products",
            )
        )
    return claims


def extract_claims(
    text: str,
    facts: Facts,
    policy: ContentPolicy,
    *,
    post_date: date | None = None,
) -> list[ClaimCheck]:
    """Извлекает проверяемые утверждения из текста поста."""
    normalized = _norm(text)
    claims: list[ClaimCheck] = []
    claims.extend(_price_claims(text, facts))
    actual = _actual_promotions(facts, post_date or date.today())
    claims.extend(
        _promotion_claims(
            normalized,
            facts,
            policy.claim_markers.get("promotion", ()),
            actual,
        )
    )
    claims.extend(_percent_claims(normalized, facts, actual))
    claims.extend(_deadline_claims(normalized, facts, actual))
    claims.extend(_service_claims(text, normalized, facts, policy.service_markers))
    claims.extend(
        _product_claims(
            text,
            normalized,
            facts,
            policy.product_markers,
            policy.specific_product_markers,
        )
    )
    address = _address_claim(
        normalized,
        facts,
        policy.claim_regex.get("address", ()),
    )
    if address is not None:
        claims.append(address)
    claims.extend(
        _hours_claims(text, facts, policy.claim_regex.get("hours", ()))
    )
    claims.extend(_availability_claims(normalized, policy))
    return claims


def collect_fact_references(
    facts: Facts,
    platform: str = "Telegram",
) -> list[str]:
    """Собирает ссылки на использованные факты для аудита отчёта."""
    references: list[str] = []
    location = facts.location_id

    def add(value: str) -> None:
        if value and value not in references and len(references) < MAX_FACT_REFERENCES:
            references.append(value)

    for key in ("entity_name", "address", "hours", "phone", "telegram", "booking_url"):
        if facts.profile.get(key):
            add(f"profile:{location}:{key}")
    for row in facts.services:
        name = _entity_name(row)
        price = row.get("price_value")
        add(f"price:{location}:{name}" + (f"={price}" if price is not None else ""))
    for row in facts.products:
        name = _entity_name(row)
        price = row.get("price_value")
        add(
            f"products:{location}:{name}"
            + (f"={price}" if price is not None else "")
        )
    for row in facts.promotions:
        add(f"promotions:{location}:{_entity_name(row)}")
    for row in facts.topics:
        identifier = str(row.get("entity_id", "")).strip()
        name = _entity_name(row)
        add(f"topics:{location}:{identifier or name}")
    for cta in list(facts.cta)[:MAX_CTAS]:
        add(f"cta:{location}:{cta}")
    for tag, _geo in list(facts.hashtags)[:MAX_HASHTAGS]:
        add(f"hashtags:{platform}:{tag}")
    return references

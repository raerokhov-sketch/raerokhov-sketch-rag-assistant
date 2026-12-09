"""Извлечение утверждений поста и их подтверждение в facts."""

import re

from .facts import Facts
from .quality_models import ClaimCheck, ContentPolicy

_PRICE_PATTERN = re.compile(
    r"(?<![\w+])(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d+)?)\s*"
    r"(?:₽|руб(?:лей|ля)?\.?|р\.)",
    re.IGNORECASE,
)
_PERCENT_PATTERN = re.compile(r"(\d{1,3})\s*%")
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


def _entity_for_marker(rows, marker_norm: str) -> str:
    return next(
        (
            _entity_name(row)
            for row in rows
            if marker_norm in _norm(_entity_name(row))
        ),
        "",
    )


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
        if marker_norm and marker_norm in normalized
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
        (marker, marker_norm, _entity_for_marker(facts.products, marker_norm))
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


def _known_promotion_percents(facts: Facts) -> set[str]:
    percents: set[str] = set()
    for row in facts.promotions:
        for value in row.values():
            for match in _PERCENT_PATTERN.finditer(str(value)):
                percents.add(match.group(1))
    return percents


def _promotion_claims(
    normalized: str,
    facts: Facts,
    markers: tuple[str, ...],
) -> list[ClaimCheck]:
    claims: list[ClaimCheck] = []
    promo_names = facts.promotion_names()
    known_percents = _known_promotion_percents(facts)
    used: set[str] = set()
    for marker in markers:
        marker_norm = _norm(marker)
        if not marker_norm or marker_norm not in normalized or marker_norm in used:
            continue
        used.add(marker_norm)
        start = normalized.find(marker_norm)
        source = _snippet(normalized, start, start + len(marker_norm))
        matched_name = next(
            (name for name in promo_names if _norm(name) in source),
            "",
        )
        percents = {
            match.group(1) for match in _PERCENT_PATTERN.finditer(source)
        }
        percent_confirmed = not percents or percents <= known_percents
        confirmed = bool(matched_name) and percent_confirmed
        claims.append(
            ClaimCheck(
                claim_type="promotion",
                value=matched_name or marker,
                source_text=source,
                confirmed=confirmed,
                evidence=(
                    f"promotions:{facts.location_id}:{matched_name}"
                    if confirmed
                    else None
                ),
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
) -> list[ClaimCheck]:
    """Извлекает проверяемые утверждения из текста поста."""
    normalized = _norm(text)
    claims: list[ClaimCheck] = []
    claims.extend(_price_claims(text, facts))
    claims.extend(
        _promotion_claims(
            normalized,
            facts,
            policy.claim_markers.get("promotion", ()),
        )
    )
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

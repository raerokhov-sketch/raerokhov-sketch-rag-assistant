"""Content Quality Gate: слои проверки, решение и отчёт."""

import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

from ..knowledge.locations import parse_locations, salon_branch, same_location
from . import alcohol
from .claims import collect_fact_references, extract_claims
from .contacts import contacts_from_profile, contacts_present, find_foreign_contacts
from .dates import project_today
from .drafts import PostDraft
from .entities import contains_name
from .safety import (
    AVAILABILITY_CONFIRMATION_PHRASE,
    AVAILABILITY_PHRASE,
    FREE_SLOTS_FORMAT,
    FREE_SLOTS_SAFE_PHRASE,
)
from .facts import Facts, collect_facts
from .policies import (
    DEFAULT_POLICY_DIR,
    load_content_policy,
    load_platform_rule,
    niche_for_location,
)
from .quality_judge import ChatCallable, evaluate_post_quality
from .quality_models import (
    ClaimCheck,
    ContentPolicy,
    JudgeResult,
    PlatformRule,
    PolicyError,
    ValidationIssue,
    ValidationReport,
)
from .validators import validate_entities, validate_free_slots

_HASHTAG = re.compile(r"#[^\s#]+")
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_CAPS_WORD = re.compile(r"\b[А-ЯЁA-Z]{4,}\b")
# Названия из базы знаний могут содержать короткие аббревиатуры («ИПА», «ГОСТ»),
# поэтому защищённые слова собираются токенами от двух символов.
_CAPS_TOKEN = re.compile(r"\b[А-ЯЁA-Z]{2,}\b")
# Минимальная длина очищенного текста для сравнения на повтор: короткие
# остатки после вырезания CTA и обязательных фраз сравнивать бессмысленно.
_DUPLICATE_TITLE_MIN_CHARS = 12
_DUPLICATE_TEXT_MIN_CHARS = 40
_DEDICATED_FIELDS = frozenset(
    {"title", "text", "cta", "hashtags", "date", "platform", "format"}
)


def _normalize(text: object) -> str:
    value = str(text or "").lower().replace("ё", "е").replace("\u00a0", " ")
    value = value.replace("«", " ").replace("»", " ").replace('"', " ")
    return " ".join(value.split())


def _severity(mapping: dict[str, str], code: str, default: str = "warning") -> str:
    return mapping.get(code, default)


def _issue(
    mapping: dict[str, str],
    layer: str,
    code: str,
    message: str,
    evidence: str | None = None,
    *,
    default: str = "warning",
) -> ValidationIssue:
    return ValidationIssue(
        layer=layer,
        severity=_severity(mapping, code, default),
        code=code,
        message=message,
        evidence=evidence,
    )


def _parse_date(value: str) -> date | None:
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None


def _hashtags(draft: PostDraft) -> list[str]:
    tags = [
        tag.lower() for tag in _HASHTAG.findall(f"{draft.hashtags}\n{draft.text}")
    ]
    return list(dict.fromkeys(tags))


def check_structure(
    draft: PostDraft,
    rule: PlatformRule,
    policy: ContentPolicy,
    today: date,
) -> list[ValidationIssue]:
    """Структурные требования: поля, длина, CTA, хештеги, платформа, дата."""
    severities = policy.structural_severities
    issues: list[ValidationIssue] = []

    for field_name in policy.required_fields:
        if field_name in _DEDICATED_FIELDS:
            continue
        value = getattr(draft, field_name, "")
        if not str(value or "").strip():
            issues.append(
                _issue(
                    severities,
                    "structural",
                    "required_field_missing",
                    f"Не заполнено обязательное поле «{field_name}»",
                    evidence=field_name,
                    default="error",
                )
            )

    text_length = len((draft.text or "").strip())
    if text_length < rule.min_chars:
        issues.append(
            _issue(
                severities,
                "structural",
                "text_too_short",
                f"Текст короче минимума: {text_length} из {rule.min_chars} символов",
                evidence=str(text_length),
                default="error",
            )
        )
    if text_length > rule.max_chars:
        issues.append(
            _issue(
                severities,
                "structural",
                "text_too_long",
                f"Текст длиннее максимума: {text_length} из {rule.max_chars} символов",
                evidence=str(text_length),
                default="error",
            )
        )

    if rule.require_cta and not (draft.cta or "").strip():
        issues.append(
            _issue(
                severities,
                "structural",
                "cta_missing",
                "Не заполнен CTA",
                default="error",
            )
        )

    tags = _hashtags(draft)
    if not tags:
        issues.append(
            _issue(
                severities,
                "structural",
                "hashtags_empty",
                "В посте нет хештегов",
                default="warning",
            )
        )
    elif len(tags) < rule.min_hashtags:
        issues.append(
            _issue(
                severities,
                "structural",
                "hashtags_too_few",
                f"Хештегов {len(tags)}, нужно не меньше {rule.min_hashtags}",
                evidence=str(len(tags)),
                default="warning",
            )
        )
    elif len(tags) > rule.max_hashtags:
        issues.append(
            _issue(
                severities,
                "structural",
                "hashtags_too_many",
                f"Хештегов {len(tags)}, допустимо не больше {rule.max_hashtags}",
                evidence=str(len(tags)),
                default="warning",
            )
        )

    platform = " ".join((draft.platform or "").split()).lower()
    if platform not in policy.platforms:
        issues.append(
            _issue(
                severities,
                "structural",
                "platform_unknown",
                f"Платформа «{draft.platform}» не описана в политике",
                evidence=draft.platform,
                default="error",
            )
        )
    if rule.allowed_formats and draft.format not in rule.allowed_formats:
        issues.append(
            _issue(
                severities,
                "structural",
                "format_not_allowed",
                f"Формат «{draft.format}» не разрешён для {rule.name}",
                evidence=draft.format,
                default="warning",
            )
        )

    post_date = _parse_date(draft.date)
    if post_date is None:
        issues.append(
            _issue(
                severities,
                "structural",
                "date_invalid",
                f"Дата поста не распознана: {draft.date!r}",
                evidence=draft.date,
                default="error",
            )
        )
    elif post_date < today:
        issues.append(
            _issue(
                severities,
                "structural",
                "date_in_past",
                f"Дата поста {draft.date} в прошлом",
                evidence=draft.date,
                default="warning",
            )
        )

    if rule.require_title and not (draft.title or "").strip():
        issues.append(
            _issue(
                severities,
                "structural",
                "title_missing",
                "Не заполнен заголовок",
                default="error",
            )
        )

    normalized_text = _normalize(f"{draft.title}\n{draft.text}")
    for placeholder in policy.unresolved_placeholders:
        if _normalize(placeholder) in normalized_text:
            issues.append(
                _issue(
                    severities,
                    "structural",
                    "unresolved_placeholder",
                    f"В тексте осталась заглушка «{placeholder}»",
                    evidence=placeholder,
                    default="error",
                )
            )
            break
    return issues


def _similarity(first: str, second: str) -> float:
    return SequenceMatcher(None, _normalize(first), _normalize(second)).ratio()


_SLOTS_TIME = re.compile(r"(?<!\d)(\d{1,2})[:.](\d{2})(?!\d)")
_SLOTS_DIGITS = re.compile(r"\d")
# Служебные подписи с двоеточием, которые не являются именами мастеров.
_SLOTS_NOT_NAMES = frozenset(
    {"часы работы", "свободные окна", "запись", "телефон", "сайт", "адрес"}
)


def _slots_signature(text: object) -> tuple[frozenset[str], frozenset[str]]:
    """Имена и времена из текста «Свободных окошек»: набор для сверки повтора.

    Учитываются только строки вида «Имя: 10:00, 13:00»: дата, должности и
    служебные строки («Часы работы», «По данным на …») в подпись не входят,
    поэтому заголовок на повтор не влияет.
    """
    names: set[str] = set()
    times: set[str] = set()
    for line in str(text or "").splitlines():
        head, separator, _tail = line.partition(":")
        if not separator:
            continue
        head = head.strip()
        if not head or _SLOTS_DIGITS.search(head):
            continue
        if _normalize(head) in _SLOTS_NOT_NAMES:
            continue
        found = [
            (hour, minute)
            for hour, minute in _SLOTS_TIME.findall(line)
            if int(hour) <= 23 and int(minute) <= 59
        ]
        if not found:
            continue
        names.add(_normalize(head))
        times.update(f"{int(hour):02d}:{minute}" for hour, minute in found)
    return frozenset(names), frozenset(times)


def _date_prefix(value: object) -> str:
    """Дата публикации без времени: первые 10 символов ISO-строки."""
    return str(value or "").strip()[:10]


def _slots_duplicate_issue(
    draft: PostDraft,
    publication: dict[str, str],
    policy: ContentPolicy,
) -> ValidationIssue | None:
    """Повтор «Свободных окошек»: та же дата и тот же набор окон.

    Заголовок, дата-строка и CTA не сравниваются: у ежедневного формата они
    совпадают всегда, поэтому повтором считается только та же дата и те же
    имена с временами.
    """
    draft_date = _date_prefix(draft.date)
    publication_date = _date_prefix(
        publication.get("date") or publication.get("published_at")
    )
    if not draft_date or draft_date != publication_date:
        return None
    names, times = _slots_signature(draft.text)
    previous_names, previous_times = _slots_signature(publication.get("text", ""))
    if not times or not previous_times:
        return None
    if names != previous_names or times != previous_times:
        return None
    return ValidationIssue(
        layer="duplicate",
        severity=_severity(
            policy.fact_severities,
            "duplicate_recent",
            "warning",
        ),
        code="duplicate_recent",
        message=(
            f"Похожая публикация уже есть: «{FREE_SLOTS_FORMAT}» на "
            f"{draft_date} с тем же набором окон"
        ),
        evidence=f"{publication_date} · «{FREE_SLOTS_FORMAT}»",
    )


def _strip_boilerplate(value: str, markers: Sequence[str]) -> str:
    """Убирает хештеги и служебные фразы, чтобы сравнивать только содержание."""
    cleaned = _HASHTAG.sub(" ", str(value or ""))
    for marker in markers:
        token = str(marker or "").strip()
        if token:
            cleaned = re.sub(re.escape(token), " ", cleaned, flags=re.IGNORECASE)
    return _normalize(cleaned)


def _duplicate_markers(policy: ContentPolicy, *extra: str) -> list[str]:
    """Служебные фразы политики и переданные CTA, исключаемые из сравнения."""
    return [
        policy.age_marker,
        *policy.required_disclaimers,
        AVAILABILITY_PHRASE,
        AVAILABILITY_CONFIRMATION_PHRASE,
        *extra,
    ]


def check_duplicate_recent(
    draft: PostDraft,
    recent_publications: list[dict[str, str]] | None,
    policy: ContentPolicy,
) -> list[ValidationIssue]:
    """Ищет близкие повторы заголовка и текста среди недавних публикаций.

    CTA и тема не сравниваются: CTA выдаётся из листа 05 общим для постов
    локации, а тема плана может повторяться у разных публикаций. Перед
    сравнением из обоих текстов вырезаются CTA, обязательные дисклеймеры,
    пометка 18+ и стандартная фраза о наличии, поэтому шаблонные совпадения
    повтором не считаются.
    """
    if not recent_publications:
        return []
    threshold = policy.decision.duplicate_threshold
    fields = (
        ("title", "заголовок", _DUPLICATE_TITLE_MIN_CHARS),
        ("text", "текст", _DUPLICATE_TEXT_MIN_CHARS),
    )
    issues: list[ValidationIssue] = []
    for publication in recent_publications:
        if str(publication.get("location_id", "")).strip() != str(
            draft.location_id
        ).strip():
            continue
        if (
            draft.publication_id
            and publication.get("publication_id") == draft.publication_id
        ):
            continue
        if (draft.format or "").strip() == FREE_SLOTS_FORMAT:
            # Ежедневный формат: повтор — только та же дата и тот же набор окон,
            # а не совпадение заголовка (он у всех постов одинаковый).
            slots_issue = _slots_duplicate_issue(draft, publication, policy)
            if slots_issue is not None:
                issues.append(slots_issue)
                break
            continue
        markers = _duplicate_markers(
            policy,
            draft.cta,
            str(publication.get("cta", "")),
        )
        for field_name, label, minimum in fields:
            current = _strip_boilerplate(getattr(draft, field_name, ""), markers)
            previous = _strip_boilerplate(publication.get(field_name, ""), markers)
            if len(current) < minimum or len(previous) < minimum:
                continue
            score = _similarity(current, previous)
            if score < threshold:
                continue
            issues.append(
                ValidationIssue(
                    layer="duplicate",
                    severity=_severity(
                        policy.fact_severities,
                        "duplicate_recent",
                        "warning",
                    ),
                    code="duplicate_recent",
                    message=(
                        f"Похожая публикация уже есть: {label} "
                        f"«{previous}» (сходство {score:.2f})"
                    ),
                    evidence=(
                        f"{publication.get('date', '')} · "
                        f"{publication.get('title') or publication.get('topic', '')}"
                    ),
                )
            )
            break
    return issues


def check_facts(
    claims: list[ClaimCheck],
    facts: Facts,
    policy: ContentPolicy,
) -> list[ValidationIssue]:
    """Проверяет утверждения только по правилам из policy, без глобальных констант."""
    issues: list[ValidationIssue] = []
    if not claims:
        required = policy.require_claims
        code = "no_claims_required" if required else "no_claims"
        severity = _severity(
            policy.fact_severities,
            code,
            "error" if required else "info",
        )
        if required:
            message = (
                "В посте нет проверяемых утверждений, "
                "а политика требует фактчекинг."
            )
        else:
            message = (
                "Фактчекинг не применялся: в тексте нет проверяемых утверждений."
            )
        issues.append(ValidationIssue("factual", severity, code, message))
        return issues

    unconfirmed = [claim for claim in claims if not claim.confirmed]
    for claim in unconfirmed:
        severity = policy.claim_severity.get(
            claim.claim_type,
            _severity(policy.fact_severities, "unconfirmed_claim", "error"),
        )
        issues.append(
            ValidationIssue(
                layer="factual",
                severity=severity,
                code="unconfirmed_claim",
                message=(
                    f"Неподтверждённое утверждение ({claim.claim_type}): "
                    f"«{claim.value}»"
                ),
                evidence=claim.source_text,
            )
        )

    if (
        policy.max_claims_without_source > 0
        and len(unconfirmed) > policy.max_claims_without_source
    ):
        issues.append(
            _issue(
                policy.fact_severities,
                "factual",
                "too_many_unconfirmed_claims",
                (
                    f"Неподтверждённых утверждений {len(unconfirmed)} "
                    f"при допустимом лимите {policy.max_claims_without_source}"
                ),
                evidence=", ".join(claim.claim_type for claim in unconfirmed),
                default="error",
            )
        )
    if not unconfirmed:
        issues.append(
            ValidationIssue(
                layer="factual",
                severity=_severity(policy.fact_severities, "claims_confirmed", "info"),
                code="claims_confirmed",
                message=f"Все утверждения подтверждены ({len(claims)}).",
            )
        )
    return issues


def _canonical_ids(codes: list[str]) -> list[str]:
    """Приводит коды к точкам: TK и TK_BB — один филиал."""
    result: list[str] = []
    for code in codes:
        value = salon_branch(code) or code
        if value not in result:
            result.append(value)
    return result


def _allowed_location_codes(policy, draft_ids):
    """Коды драфта плюс общий бренд той же группы (``*_SHARED``)."""
    allowed = set(draft_ids)
    for code in draft_ids:
        if code.endswith("_SHARED"):
            continue
        prefix = code.split("_")[0]
        for other in policy.location_names:
            if other.endswith("_SHARED") and other.split("_")[0] == prefix:
                allowed.add(other)
    return allowed


def check_location(
    draft: PostDraft,
    plan_row: dict[str, str] | None,
    facts: Facts,
    policy: ContentPolicy,
) -> list[ValidationIssue]:
    """Сверяет локацию драфта, плана, facts и упоминания в тексте."""
    severities = policy.fact_severities
    issues: list[ValidationIssue] = []
    planned = str((plan_row or {}).get("location_id", "")).strip()
    draft_location = str(draft.location_id or "").strip()
    planned_ids = _canonical_ids(parse_locations(planned)) if planned else []
    draft_ids = _canonical_ids(parse_locations(draft_location)) if draft_location else []

    if draft.plan_id and plan_row is None:
        issues.append(
            _issue(
                severities,
                "location",
                "plan_row_missing",
                f"Строка плана {draft.plan_id} не найдена в листе 12",
                evidence=draft.plan_id,
                default="error",
            )
        )
    if not policy.allow_multi_location and (
        len(planned_ids) > 1 or len(draft_ids) > 1
    ):
        issues.append(
            _issue(
                severities,
                "location",
                "multi_location_unsupported",
                "Пост должен относиться ровно к одной локации",
                evidence=draft_location or planned,
                default="error",
            )
        )
    if planned_ids and draft_ids and planned_ids[0] != draft_ids[0]:
        issues.append(
            _issue(
                severities,
                "location",
                "location_mismatch",
                (
                    f"Локация драфта «{draft_location}» не совпадает "
                    f"с локацией плана «{planned}»"
                ),
                evidence=f"{draft_location} != {planned}",
                default="error",
            )
        )

    profile = facts.profile or {}
    facts_location = str(profile.get("location_id", "")).strip()
    if not profile or not facts_location:
        issues.append(
            _issue(
                severities,
                "location",
                "location_facts_missing",
                "В facts нет подтверждённого профиля локации",
                evidence=draft_location,
                default="error",
            )
        )
    elif draft_ids and not same_location(facts_location, draft_ids[0]):
        issues.append(
            _issue(
                severities,
                "location",
                "location_facts_missing",
                (
                    f"Facts содержат локацию «{facts_location}», "
                    f"а драфт — «{draft_location}»"
                ),
                evidence=facts_location,
                default="error",
            )
        )
    if profile and not str(profile.get("entity_name", "")).strip():
        issues.append(
            _issue(
                severities,
                "location",
                "location_name_missing",
                "В facts нет названия локации",
                default="error",
            )
        )

    text_raw = f"{draft.title}\n{draft.text}\n{draft.cta}"
    allowed_codes = _allowed_location_codes(policy, draft_ids)
    allowed_aliases = [
        _normalize(alias)
        for code in allowed_codes
        for alias in policy.location_names.get(code, ())
    ]
    for code, aliases in policy.location_names.items():
        if code in allowed_codes:
            continue
        for alias in aliases:
            alias_norm = _normalize(alias)
            if len(alias_norm) < 4:
                continue
            if any(alias_norm in allowed for allowed in allowed_aliases):
                continue
            if not contains_name(text_raw, alias):
                continue
            issues.append(
                _issue(
                    severities,
                    "location",
                    "foreign_location_mention",
                    f"В тексте упомянута другая локация: «{alias}»",
                    evidence=alias,
                    default="error",
                )
            )
            break
    return issues


def check_entity_names(
    draft: PostDraft,
    facts: Facts,
    policy: ContentPolicy,
) -> list[ValidationIssue]:
    """Названия в кавычках должны быть подтверждены базой знаний."""
    text = "\n".join([draft.title or "", draft.text or "", draft.cta or ""])
    known = [*facts.entity_names(), *facts.protected_names()]
    return [
        _issue(
            policy.fact_severities,
            "factual",
            issue.code,
            issue.message,
            evidence=issue.fragment,
        )
        for issue in validate_entities(text, known, facts.categories())
    ]


def check_supply(
    draft: PostDraft,
    policy: ContentPolicy,
    require: bool,
) -> list[ValidationIssue]:
    """Тема с подтверждением поставки: без наличия, с «уточняйте наличие»."""
    if not require:
        return []
    severities = policy.fact_severities
    issues: list[ValidationIssue] = []
    normalized = _normalize(
        f"{draft.title}\n{draft.text}\n{draft.cta}\n{draft.hashtags}"
    )
    for marker in policy.supply_confirmation_markers:
        marker_norm = _normalize(marker)
        if marker_norm and marker_norm in normalized:
            issues.append(
                _issue(
                    severities,
                    "policy",
                    "unverified_availability",
                    (
                        f"Наличие не подтверждено: «{marker}». Используйте "
                        f"«{AVAILABILITY_PHRASE}»"
                    ),
                    evidence=marker,
                    default="error",
                )
            )
            break
    phrase = _normalize(AVAILABILITY_CONFIRMATION_PHRASE)
    has_phrase = phrase in normalized or "наличие уточняйте" in normalized
    if phrase and not has_phrase:
        issues.append(
            _issue(
                severities,
                "policy",
                "missing_availability_disclaimer",
                (
                    "Нет формулировки "
                    f"«{AVAILABILITY_CONFIRMATION_PHRASE}» для темы "
                    "с подтверждением поставки"
                ),
                default="error",
            )
        )
    return issues


def check_policy_text(
    draft: PostDraft,
    policy: ContentPolicy,
) -> list[ValidationIssue]:
    """Проверяет запрещённые формулировки и обязательные дисклеймеры."""
    severities = policy.fact_severities
    issues: list[ValidationIssue] = []
    text = "\n".join(
        [draft.title or "", draft.text or "", draft.cta or "", draft.hashtags or ""]
    )
    normalized = _normalize(text)

    for claim in policy.forbidden_claims:
        claim_norm = _normalize(claim)
        if claim_norm and claim_norm in normalized:
            issues.append(
                _issue(
                    severities,
                    "policy",
                    "forbidden_claim",
                    f"Запрещённое утверждение: «{claim}»",
                    evidence=claim,
                    default="error",
                )
            )
    for phrase in policy.forbidden_phrases:
        phrase_norm = _normalize(phrase)
        if phrase_norm and phrase_norm in normalized:
            issues.append(
                _issue(
                    severities,
                    "policy",
                    "forbidden_phrase",
                    f"Запрещённая формулировка: «{phrase}»",
                    evidence=phrase,
                    default="error",
                )
            )
    for pattern in policy.forbidden_regex:
        try:
            match = re.search(pattern, text, re.IGNORECASE)
        except re.error as exc:
            raise PolicyError(
                f"Некорректный forbidden_regex «{pattern}»: {exc}"
            ) from exc
        if match:
            issues.append(
                _issue(
                    severities,
                    "policy",
                    "forbidden_pattern",
                    f"Текст совпал с запрещённым шаблоном «{pattern}»",
                    evidence=match.group(0),
                    default="error",
                )
            )
    for disclaimer in policy.required_disclaimers:
        if _normalize(disclaimer) not in normalized:
            issues.append(
                _issue(
                    severities,
                    "policy",
                    "missing_disclaimer",
                    f"Не найден обязательный дисклеймер «{disclaimer}»",
                    evidence=disclaimer,
                    default="error",
                )
            )
    age_marker = _normalize(policy.age_marker)
    required_norm = {_normalize(item) for item in policy.required_disclaimers}
    if (
        policy.alcohol_requires_age_marker
        and age_marker
        and age_marker not in required_norm
        and age_marker not in normalized
    ):
        issues.append(
            _issue(
                severities,
                "policy",
                "missing_age_marker",
                f"Для напитков обязательна пометка {policy.age_marker}",
                evidence=policy.age_marker,
                default="error",
            )
        )
    return issues


def check_alcohol(
    draft: PostDraft,
    plan_row: dict[str, str] | None,
    facts: Facts | None,
    policy: ContentPolicy,
) -> list[ValidationIssue]:
    """Политика «реклама алкоголя»: тема, текст, CTA и хештеги.

    Без ``ALCOHOL_POLICY`` проверка отключена (прежнее поведение).
    """
    mode = alcohol.policy_mode()
    if not mode:
        return []
    severities = policy.fact_severities
    known_names = (
        alcohol.known_alcohol_names(facts.products) if facts is not None else ()
    )
    theme_text = " ".join(
        str((plan_row or {}).get(key, "")) for key in ("topic", "idea")
    ).strip()
    theme_state = alcohol.classify(theme_text, known_names)

    text = "\n".join([draft.title or "", draft.text or "", draft.cta or ""])
    sentences = alcohol.alcohol_sentences(text, known_names)
    non_alcohol = [
        sentence for sentence, state in sentences if state == "non_alcoholic"
    ]
    alcohol_hits = [
        sentence for sentence, state in sentences if state == "alcohol"
    ]
    combined = f"{text}\n{draft.hashtags or ''}"
    hashtags = list(
        dict.fromkeys(_HASHTAG.findall(f"{draft.hashtags or ''}\n{draft.text or ''}"))
    )
    alcohol_tags = [
        tag for tag in hashtags if alcohol.is_alcohol_hashtag(tag)
    ]
    if alcohol_tags and not alcohol.non_alcoholic_strong(combined):
        alcohol_hits.extend(alcohol_tags)

    error_severity = (
        "warning"
        if mode == alcohol.MODE_WARN
        else _severity(severities, "alcohol_advertising", "error")
    )
    issues: list[ValidationIssue] = []

    def add(code: str, message: str, evidence: str, severity: str) -> None:
        if any(
            issue.code == code and issue.message == message for issue in issues
        ):
            return
        issues.append(
            ValidationIssue(
                layer="policy",
                severity=severity,
                code=code,
                message=message,
                evidence=evidence or None,
            )
        )

    if theme_state == "alcohol" or alcohol_hits:
        evidence = theme_text if theme_state == "alcohol" else alcohol_hits[0]
        add(
            "alcohol_advertising",
            alcohol.ALCOHOL_TOPIC_MESSAGE,
            evidence,
            error_severity,
        )
    if theme_state == "non_alcoholic" or non_alcohol:
        evidence = (
            theme_text if theme_state == "non_alcoholic" else non_alcohol[0]
        )
        if mode == alcohol.MODE_BLOCK:
            add(
                "alcohol_advertising",
                alcohol.ALCOHOL_TOPIC_MESSAGE,
                evidence,
                error_severity,
            )
        else:
            add(
                "non_alcoholic_beer",
                alcohol.NON_ALCOHOLIC_BEER_MESSAGE,
                evidence,
                "warning",
            )
    return issues


# Медицинские обещания: отдельный класс утверждений. Допустимы только при
# прямом наличии формулировки в подтверждённых фактах локации.
MEDICAL_CLAIM_MARKERS: tuple[str, ...] = (
    "антисептическ",
    "помогает при простуд",
    "лечит",
    "лечебн",
    "целебн",
    "улучшает кровообращ",
    "очищает дыхательные пути",
    "детокс",
    "противовирусн",
    "омолаж",
)
_MEDICAL_IMMUNITY = re.compile(
    r"укрепля\w*[^.!?]{0,40}?иммунитет|иммунитет[^.!?]{0,40}?укрепля",
    re.IGNORECASE,
)


def _facts_claim_text(facts: Facts) -> str:
    """Все подтверждённые строки фактов — для проверки прямого совпадения."""
    values: list[str] = [
        str(value)
        for key, value in (facts.profile or {}).items()
        if key != "location_id"
    ]
    for row in (*facts.services, *facts.products, *facts.promotions, *facts.topics):
        values.extend(
            str(row.get(key, ""))
            for key in (
                "entity_name",
                "category",
                "subcategory",
                "producer",
                "conditions",
                "restrictions",
                "idea",
            )
        )
    values.extend(str(item) for item in facts.cta)
    values.extend(str(tag) for tag, _geo in facts.hashtags)
    values.append(str(facts.season_note or ""))
    return _normalize("\n".join(values))


def _medical_claim_covered_by_policy(
    policy: ContentPolicy, text: str, trigger: str
) -> bool:
    """Триггер уже запрещён политикой — не дублируем замечание."""
    for claim in (*policy.forbidden_claims, *policy.forbidden_phrases):
        claim_norm = _normalize(claim)
        if not claim_norm or claim_norm not in text:
            continue
        if trigger in claim_norm or claim_norm in trigger:
            return True
    for pattern in policy.forbidden_regex:
        try:
            match = re.search(pattern, text, re.IGNORECASE)
        except re.error:
            continue
        if match and trigger in _normalize(match.group(0)):
            return True
    return False


def check_medical_claims(
    draft: PostDraft,
    facts: Facts,
    policy: ContentPolicy,
) -> list[ValidationIssue]:
    """Медицинские обещания без прямого подтверждения в базе фактов."""
    text = _normalize(
        f"{draft.title}\n{draft.text}\n{draft.cta}\n{draft.hashtags}"
    )
    if not text:
        return []
    facts_text = _facts_claim_text(facts)
    issues: list[ValidationIssue] = []
    seen: set[str] = set()

    def add(value: str, trigger: str) -> None:
        if value in seen:
            return
        seen.add(value)
        if _medical_claim_covered_by_policy(policy, text, trigger):
            return
        issues.append(
            ValidationIssue(
                layer="factual",
                severity="error",
                code="medical_claim",
                message=(
                    "Медицинское утверждение без подтверждения в базе фактов: "
                    f"«{value}». Уберите обещание или добавьте факт."
                ),
                evidence=value,
            )
        )

    for marker in MEDICAL_CLAIM_MARKERS:
        if marker in text and marker not in facts_text:
            add(marker, marker)
    for match in _MEDICAL_IMMUNITY.finditer(text):
        value = " ".join(match.group(0).split())
        if value not in facts_text:
            add(value, "иммунитет")
    return issues


SUPPLY_CLAIM_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bпояв\w*",
        r"\bпривез\w*",
        r"\bзавез\w*",
        r"\bзавтра\b[^.!?\n]{0,25}\bв\s+продаж\w*",
        r"\bвсегда\b[^.!?\n]{0,20}\bв\s+наличии\b",
        r"\bскоро\b[^.!?\n]{0,25}\b(?:буд\w*|появ\w*|привез\w*|прибуд\w*)",
        r"\bу\s+нас\b[^.!?\n]{0,30}\bвсегда\b",
        r"\bуже\b[^.!?\n]{0,15}\bв\s+продаж\w*",
    )
)
SUPPLY_FACT_MARKERS = ("поставк", "поступ", "привез", "завоз")


def _supply_fact_confirmed(facts: Facts, post_date: date) -> bool:
    """В базе есть подтверждённый факт поставки именно на дату поста."""
    iso = post_date.isoformat()
    display = post_date.strftime("%d.%m.%Y")
    values: list[str] = [str(value) for value in (facts.profile or {}).values()]
    for row in (*facts.topics, *facts.products, *facts.promotions):
        values.append(str(row.get("entity_name", "")))
        for note in row.get("notes") or ():
            values.append(str(note))
    for value in values:
        normalized = _normalize(value)
        if not normalized:
            continue
        if not any(marker in normalized for marker in SUPPLY_FACT_MARKERS):
            continue
        if iso in normalized or display in normalized:
            return True
    return False


def check_supply_claims(
    draft: PostDraft,
    facts: Facts,
    policy: ContentPolicy | None = None,
) -> list[ValidationIssue]:
    """Выдуманная поставка/наличие: допустимо только «Наличие уточняйте перед поездкой»."""
    post_date = _parse_date(draft.date) or project_today()
    if _supply_fact_confirmed(facts, post_date):
        return []
    text = _normalize(
        f"{draft.title}\n{draft.text}\n{draft.cta}\n{draft.hashtags}"
    )
    if not text:
        return []
    issues: list[ValidationIssue] = []
    seen: set[str] = set()
    for pattern in SUPPLY_CLAIM_PATTERNS:
        for match in pattern.finditer(text):
            fragment = " ".join(str(match.group(0)).split())
            key = fragment.lower()
            if not fragment or key in seen:
                continue
            seen.add(key)
            issues.append(
                ValidationIssue(
                    layer="factual",
                    severity="error",
                    code="supply_claim",
                    message=(
                        "Неподтверждённая поставка/наличие: "
                        f"«{fragment}». Допустимо только «Наличие уточняйте "
                        "перед поездкой»."
                    ),
                    evidence=fragment,
                )
            )
    return issues


def _protected_caps_words(facts: Facts | None) -> frozenset[str]:
    """Собирает слова названий из базы знаний, которые не считаются КАПСом.

    Источник — только подтверждённые данные локации: названия позиций,
    категории, производители, CTA и хештеги. Бизнес-списков в коде нет.
    """
    if facts is None:
        return frozenset()
    values: list[str] = []
    rows = (*facts.services, *facts.products, *facts.promotions, *facts.topics)
    for row in rows:
        for key in ("entity_name", "category", "subcategory", "producer"):
            values.append(str(row.get(key, "")))
    values.extend(str(item) for item in facts.cta)
    values.extend(str(tag) for tag, _geo in facts.hashtags)
    values.append(str(facts.profile.get("entity_name", "")))
    words: set[str] = set()
    for value in values:
        words.update(_CAPS_TOKEN.findall(value))
    return frozenset(words)


def check_brand_voice(
    draft: PostDraft,
    policy: ContentPolicy,
    judge: JudgeResult | None,
    *,
    protected_caps: Sequence[str] = (),
) -> list[ValidationIssue]:
    """Проверяет тон, канцелярит, агрессивные CTA и сигналы judge."""
    severities = policy.fact_severities
    issues: list[ValidationIssue] = []
    normalized = _normalize(f"{draft.title}\n{draft.text}\n{draft.cta}")

    for word in policy.bureaucratic_words:
        if _normalize(word) and _normalize(word) in normalized:
            issues.append(
                _issue(
                    severities,
                    "brand",
                    "bureaucratic_word",
                    f"Канцелярит: «{word}»",
                    evidence=word,
                    default="warning",
                )
            )
    for marker in policy.aggressive_cta:
        if _normalize(marker) and _normalize(marker) in normalized:
            issues.append(
                _issue(
                    severities,
                    "brand",
                    "aggressive_cta",
                    f"Агрессивный CTA: «{marker}»",
                    evidence=marker,
                    default="error",
                )
            )

    rule = load_platform_rule(policy, draft.platform)
    text = draft.text or ""
    exclamations = text.count("!")
    emojis = len(_EMOJI.findall(text))
    protected = {str(word) for word in protected_caps if str(word).strip()}
    caps_source = _HASHTAG.sub(" ", text)
    caps_words = [
        word for word in _CAPS_WORD.findall(caps_source) if word not in protected
    ]
    details: list[str] = []
    if exclamations > rule.max_exclamations:
        details.append(f"«!» — {exclamations} при лимите {rule.max_exclamations}")
    if emojis > rule.max_emoji:
        details.append(f"эмодзи — {emojis} при лимите {rule.max_emoji}")
    if len(caps_words) > rule.max_caps_words:
        details.append(
            f"КАПС-слов — {len(caps_words)} при лимите {rule.max_caps_words}"
        )
    if details:
        issues.append(
            _issue(
                policy.structural_severities,
                "brand",
                "tone_excess",
                "Нарушены лимиты тона: " + "; ".join(details),
                evidence="; ".join(details),
                default="warning",
            )
        )

    if judge is not None:
        if judge.failed:
            issues.append(
                ValidationIssue(
                    layer="judge",
                    severity=policy.judge.failed_severity,
                    code="judge_failed",
                    message="LLM-judge недоступен, использован fallback score",
                    evidence="; ".join(judge.reasons),
                )
            )
        else:
            if judge.score < policy.judge.min_score:
                issues.append(
                    ValidationIssue(
                        layer="judge",
                        severity=policy.judge.low_score_severity,
                        code="judge_low_score",
                        message=(
                            f"Judge оценил пост в {judge.score:.0f} "
                            f"при минимуме {policy.judge.min_score:.0f}"
                        ),
                        evidence="; ".join(judge.reasons),
                    )
                )
            if judge.reasons:
                issues.append(
                    ValidationIssue(
                        layer="judge",
                        severity=policy.judge.brand_voice_severity,
                        code="judge_brand_voice",
                        message="Замечания judge по бренд-войсу",
                        evidence="; ".join(judge.reasons),
                    )
                )
    return issues


def compute_decision(
    issues: list[ValidationIssue],
    judge: JudgeResult | None,
    policy: ContentPolicy,
) -> tuple[str, float]:
    """Считает score и решение; judge может только понизить решение."""
    penalties = policy.scoring.penalties
    rule_issues = [
        issue
        for issue in issues
        if issue.layer != "judge" and issue.code != "score_low"
    ]
    rule_errors = [
        issue
        for issue in rule_issues
        if issue.severity == policy.decision.reject_on
    ]
    rule_score = policy.scoring.base - sum(
        penalties.get(issue.severity, 0.0) for issue in rule_issues
    )
    rule_score = max(0.0, min(100.0, rule_score))
    thresholds = policy.scoring.thresholds
    approve_threshold = thresholds.get("approve", 85.0)

    if rule_errors:
        base_decision = "rejected"
    elif any(
        issue.code in set(policy.decision.needs_revision_on)
        for issue in rule_issues
    ):
        base_decision = "needs_revision"
    elif rule_score >= approve_threshold:
        base_decision = "approve"
    else:
        base_decision = "needs_revision"

    final_score = rule_score
    if judge is not None and not judge.failed:
        weight = max(0.0, min(1.0, policy.scoring.judge_weight))
        final_score = (
            rule_score * (1 - weight)
            + max(0.0, min(100.0, judge.score)) * weight
        )

    if rule_errors:
        decision = "rejected"
    elif base_decision == "needs_revision":
        decision = "needs_revision"
    elif final_score >= approve_threshold:
        decision = "approve"
    else:
        decision = "needs_revision"
    return decision, round(final_score, 1)


def _facts_context(facts: Facts) -> str:
    references = collect_fact_references(facts)
    context = facts.context()
    if references:
        context = f"{context}\n\nСсылки на факты: " + "; ".join(references)
    return context[:8000]


def format_validation_summary(
    report: ValidationReport,
    *,
    max_chars: int = 400,
) -> str:
    """Краткая сводка для notes листа 11."""
    errors = len(report.errors())
    warnings = len(report.warnings())
    confirmed = sum(1 for claim in report.claim_checks if claim.confirmed)
    total_claims = len(report.claim_checks)
    claims_text = (
        f"claims {confirmed}/{total_claims}"
        if total_claims
        else "claims: not applicable (фактчекинг не применялся)"
    )
    if report.judge is None:
        judge_text = "judge n/a"
    elif report.judge.failed:
        judge_text = "judge failed"
    else:
        judge_text = f"judge {report.judge.score:.0f}"
    review_text = " · review required" if report.human_review_required else ""
    summary = (
        f"CQG: {report.decision} · score {report.score:.1f} · "
        f"policy {report.niche}@{report.policy_version} · "
        f"errors {errors} / warnings {warnings} · {claims_text} · "
        f"facts {len(report.facts_used)} · {judge_text}{review_text}"
    )
    if len(summary) > max_chars:
        summary = summary[: max_chars - 1].rstrip() + "…"
    return summary


def compose_notes(
    existing: str,
    summary: str,
    *,
    max_chars: int = 500,
) -> str:
    """Добавляет сводку гейта к существующим notes, не превышая лимит."""
    parts = [part.strip() for part in (existing, summary) if part and part.strip()]
    notes = "\n".join(parts)
    if len(notes) > max_chars:
        notes = notes[: max_chars - 1].rstrip() + "…"
    return notes


def _normalize_slot_times(value: object) -> str:
    """Нормализует время и тире для сверки окон с подтверждёнными."""
    text = _normalize(value)
    for dash in ("–", "—", "−"):
        text = text.replace(dash, "-")
    return text.replace(" ", "")


def confirm_free_slots_claims(
    claims: list[ClaimCheck],
    plan_row: dict | None,
) -> list[ClaimCheck]:
    """Для «Свободных окошек» время подтверждается блоком ``free_slots`` плана.

    Часы работы салона (профиль) не содержат вечерних и утренних окон, поэтому
    диапазоны из подтверждённого отчёта по занятости считаются фактом только
    при точном совпадении с ``free_slots`` / ``idea`` строки-основания.

    Времена из YClients подтверждаются так же, как из файла расписания:
    ``plan_row["slots_source"]`` (``yclients``/``file``) попадает в основание
    подтверждения, чтобы отчёт CQG показывал источник слотов.
    """
    if not plan_row:
        return claims
    confirmed = _normalize_slot_times(
        f"{plan_row.get('free_slots', '')} {plan_row.get('idea', '')}"
    )
    source = str(plan_row.get("slots_source", "") or "").strip()
    prefix = f"free_slots:{source}" if source else "free_slots"
    result: list[ClaimCheck] = []
    for claim in claims:
        if claim.claim_type == "hours":
            key = _normalize_slot_times(claim.value)
            if key and key in confirmed:
                claim = replace(
                    claim,
                    confirmed=True,
                    evidence=(
                        f"{prefix}:{plan_row.get('location_id', '')}:{claim.value}"
                    ),
                    fact_source="free_slots",
                )
        result.append(claim)
    return result


def check_free_slots(
    draft: PostDraft,
    plan_row: dict | None,
    policy: ContentPolicy,
) -> list[ValidationIssue]:
    """Формат «Свободные окошки»: validate_free_slots и безопасная формулировка."""
    if (draft.format or "").strip() != FREE_SLOTS_FORMAT:
        return []
    issues: list[ValidationIssue] = []
    confirmed_text = ""
    if plan_row:
        confirmed_text = (
            f"{plan_row.get('free_slots', '')}\n{plan_row.get('idea', '')}"
        )
    for item in validate_free_slots(draft.text or "", confirmed_text):
        issues.append(
            ValidationIssue(
                layer="policy",
                severity="error" if item.critical else "warning",
                code=item.code,
                message=item.message,
                evidence=item.fragment or None,
            )
        )
    combined = _normalize(f"{draft.text or ''}\n{draft.cta or ''}")
    if _normalize(FREE_SLOTS_SAFE_PHRASE) not in combined:
        issues.append(
            _issue(
                policy.fact_severities,
                "policy",
                "free_slots_safe_phrase_missing",
                (
                    f"Для формата «{FREE_SLOTS_FORMAT}» нужна безопасная "
                    f"формулировка «{FREE_SLOTS_SAFE_PHRASE}»"
                ),
                evidence=FREE_SLOTS_SAFE_PHRASE,
                default="warning",
            )
        )
    return issues


def check_contact_details(
    draft: PostDraft, facts: Facts, policy: ContentPolicy
) -> list[ValidationIssue]:
    """Контакты из профиля: ``missing_contacts`` и ``foreign_contact``.

    Проверка включается в рабочем пайплайне (после добавления контактного
    блока), поэтому по умолчанию :func:`validate_post_draft` её не запускает:
    иначе старые черновики без блока ломают golden-кейсы CQG.
    """
    contacts = contacts_from_profile(draft.location_id, facts.profile)
    severities = policy.fact_severities
    issues: list[ValidationIssue] = []
    seen: set[str] = set()
    for value in find_foreign_contacts(draft.text, contacts):
        if value in seen:
            continue
        seen.add(value)
        issues.append(
            _issue(
                severities,
                "factual",
                "foreign_contact",
                "В тексте контакт, которого нет в таблице профиля локации.",
                evidence=value,
                default="error",
            )
        )
    if (contacts.phone or contacts.telegram) and not contacts_present(
        draft.text, contacts
    ):
        issues.append(
            _issue(
                severities,
                "factual",
                "missing_contacts",
                "В тексте поста нет телефона или Telegram из профиля локации.",
                default="warning",
            )
        )
    return issues


def validate_post_draft(
    draft: PostDraft,
    *,
    plan_row: dict[str, str] | None = None,
    facts: Facts | None = None,
    collection=None,
    policy: ContentPolicy | None = None,
    judge: ChatCallable | None = None,
    today: date | None = None,
    policy_dir: Path | None = None,
    with_judge: bool = True,
    require_supply_note: bool = False,
    no_claims_as_warning: bool = False,
    recent_publications: list[dict[str, str]] | None = None,
    check_contacts: bool = False,
) -> ValidationReport:
    """Прогоняет пост через все слои и возвращает отчёт с доказательствами."""
    validation_today = today or project_today()
    resolved_policy_dir = (
        Path(policy_dir) if policy_dir is not None else DEFAULT_POLICY_DIR
    )
    draft_ids = parse_locations(draft.location_id)
    primary_location = draft_ids[0] if draft_ids else str(draft.location_id or "").strip()

    if policy is None:
        niche = niche_for_location(primary_location, policy_dir=resolved_policy_dir)
        policy = load_content_policy(niche, policy_dir=resolved_policy_dir)
    if facts is None:
        facts = collect_facts(
            primary_location, platform=draft.platform, collection=collection
        )

    rule = load_platform_rule(policy, draft.platform)
    issues: list[ValidationIssue] = []
    issues.extend(check_structure(draft, rule, policy, validation_today))

    claims = extract_claims(
        f"{draft.title}\n{draft.text}\n{draft.cta}",
        facts,
        policy,
        post_date=_parse_date(draft.date) or validation_today,
    )
    if (draft.format or "").strip() == FREE_SLOTS_FORMAT:
        claims = confirm_free_slots_claims(claims, plan_row)
    fact_issues = check_facts(claims, facts, policy)
    if no_claims_as_warning:
        fact_issues = [
            replace(issue, severity="warning")
            if issue.code == "no_claims_required"
            else issue
            for issue in fact_issues
        ]
    issues.extend(fact_issues)
    issues.extend(check_entity_names(draft, facts, policy))
    issues.extend(check_location(draft, plan_row, facts, policy))
    issues.extend(check_policy_text(draft, policy))
    issues.extend(check_alcohol(draft, plan_row, facts, policy))
    issues.extend(check_medical_claims(draft, facts, policy))
    issues.extend(check_supply_claims(draft, facts, policy))
    issues.extend(check_supply(draft, policy, require_supply_note))
    issues.extend(check_free_slots(draft, plan_row, policy))
    issues.extend(
        check_duplicate_recent(draft, recent_publications, policy)
    )
    if check_contacts:
        issues.extend(check_contact_details(draft, facts, policy))

    judge_result: JudgeResult | None = None
    if with_judge and policy.judge.enabled:
        judge_result = evaluate_post_quality(
            draft,
            policy,
            facts_context=_facts_context(facts),
            chat=judge,
        )
    issues.extend(
        check_brand_voice(
            draft,
            policy,
            judge_result,
            protected_caps=_protected_caps_words(facts),
        )
    )

    decision, score = compute_decision(issues, judge_result, policy)
    needs_revision_threshold = policy.scoring.thresholds.get("needs_revision", 60.0)
    if score < needs_revision_threshold:
        # score_low добавляется после решения: это маркер для человека,
        # он не участвует в Σ penalties и не меняет decision.
        issues.append(
            ValidationIssue(
                layer="scoring",
                severity="warning",
                code="score_low",
                message=(
                    f"Итоговый score {score:.1f} ниже порога "
                    f"{needs_revision_threshold:.1f}"
                ),
            )
        )

    return ValidationReport(
        is_valid=decision == "approve",
        decision=decision,
        score=score,
        issues=issues,
        checked_at=datetime.now(timezone.utc).replace(microsecond=0),
        facts_used=collect_fact_references(facts, draft.platform),
        policy_version=policy.version,
        niche=policy.niche,
        claim_checks=claims,
        judge=judge_result,
        draft_publication_id=draft.publication_id,
        human_review_required=policy.decision.human_review_always,
    )

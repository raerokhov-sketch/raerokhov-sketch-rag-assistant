"""Загрузка и валидация YAML-политик Content Quality Gate."""

import hashlib
import json
import os
import re
from pathlib import Path

import yaml

from ..config import PROJECT_ROOT
from ..knowledge.locations import parse_locations
from .quality_models import (
    ContentPolicy,
    DecisionConfig,
    JudgeConfig,
    PlatformRule,
    PolicyError,
    ScoringConfig,
)

DEFAULT_POLICY_DIR = Path(
    os.getenv("POLICIES_DIR", str(PROJECT_ROOT / "policies"))
)
COMMON_POLICY_FILE = "quality_gate.yaml"
SEVERITIES = frozenset({"info", "warning", "error"})
CLAIM_TYPES = (
    "price",
    "promotion",
    "service",
    "product",
    "address",
    "hours",
    "availability",
)
DEFAULT_REQUIRED_FIELDS = (
    "location_id",
    "date",
    "platform",
    "format",
    "topic",
    "title",
    "text",
    "cta",
    "hashtags",
)
DEFAULT_CLAIM_MARKERS = {
    "promotion": ("акция", "скидка", "%", "подарок", "бесплатно", "спецпредложение"),
    "availability": ("в наличии", "есть в наличии", "осталось", "есть сегодня"),
}
DEFAULT_CLAIM_REGEX = {
    "address": (
        r"(?i)\b(?:ул|улица|проспект|пр-т|переулок|пер|шоссе|наб|площадь|пл)\.?\s+[А-ЯЁA-Z][\w\-]+",
        r"(?i)\b(?:д|дом)\.?\s*\d+[А-ЯЁA-Zа-яёa-z]?\b",
        r"(?i)\bадрес\b",
        r"(?i)\bметро\s+[А-ЯЁA-Z][\w\-]+",
        r"(?i)\bг\.\s*[А-ЯЁA-Z][\w\-]+",
    ),
    "hours": (
        r"(?<!\d)(\d{1,2}:\d{2})\s*[-–—]\s*(\d{1,2}:\d{2})(?!\d)",
        r"(?i)\bс\s*(\d{1,2}:\d{2})\s*до\s*(\d{1,2}:\d{2})\b",
        r"(?i)\b(?:работаем|часы|график|открыт[оы]?)\b[^\n.!?]{0,40}?\bс\s*(\d{1,2}(?:[:.]\d{2})?)\s*до\s*(\d{1,2}(?:[:.]\d{2})?)\b",
    ),
}

_CACHE: dict[tuple, ContentPolicy] = {}


def _read_yaml(path: Path) -> dict[str, object]:
    path = Path(path)
    if not path.is_file():
        raise PolicyError(f"Файл политики не найден: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise PolicyError(f"Не удалось прочитать политику {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise PolicyError(f"Политика {path} должна содержать YAML-объект.")
    return data


def _string_list(data: dict[str, object], key: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    value = data.get(key, list(default))
    if value is None:
        return default
    if not isinstance(value, (list, tuple)):
        raise PolicyError(f"Ключ {key} должен быть списком строк.")
    result: list[str] = []
    for item in value:
        if not isinstance(item, (str, int, float)):
            raise PolicyError(f"Ключ {key}: элемент списка должен быть строкой.")
        text = str(item).strip()
        if text:
            result.append(text)
    return tuple(result)


def _severity_map(
    data: dict[str, object],
    key: str,
    default: dict[str, str] | None = None,
) -> dict[str, str]:
    value = data.get(key, default or {})
    if not isinstance(value, dict):
        raise PolicyError(f"Ключ {key} должен быть объектом «код: severity».")
    result: dict[str, str] = {}
    for code, severity in value.items():
        if severity not in SEVERITIES:
            raise PolicyError(
                f"Ключ {key}: severity «{severity}» для «{code}» "
                f"должен быть одним из {sorted(SEVERITIES)}."
            )
        result[str(code)] = str(severity)
    return result


def _number(data: dict[str, object], key: str, default: float) -> float:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PolicyError(f"Ключ {key} должен быть числом.")
    return float(value)


def _boolean(data: dict[str, object], key: str, default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise PolicyError(f"Ключ {key} должен быть true/false.")
    return value


def _deep_merge(base: dict[str, object], override: dict[str, object]) -> dict[str, object]:
    result = dict(base)
    for key, value in override.items():
        current = result.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            result[key] = _deep_merge(current, value)
        else:
            result[key] = value
    return result


def _markers(config: dict[str, object]) -> dict[str, tuple[str, ...]]:
    raw = config.get("claim_markers", {})
    if not isinstance(raw, dict):
        raise PolicyError("Ключ claim_markers должен быть объектом.")
    markers: dict[str, tuple[str, ...]] = {}
    for name in DEFAULT_CLAIM_MARKERS:
        markers[name] = _string_list(raw, name, DEFAULT_CLAIM_MARKERS[name])
    return markers


def _claim_regex(config: dict[str, object]) -> dict[str, tuple[str, ...]]:
    raw = config.get("claim_regex", {})
    if not isinstance(raw, dict):
        raise PolicyError("Ключ claim_regex должен быть объектом.")
    patterns: dict[str, tuple[str, ...]] = {}
    for name in DEFAULT_CLAIM_REGEX:
        values = _string_list(raw, name, DEFAULT_CLAIM_REGEX[name])
        for pattern in values:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise PolicyError(
                    f"claim_regex.{name}: некорректный regex «{pattern}»: {exc}"
                ) from exc
        patterns[name] = values
    return patterns


def _platform_rule(name: str, raw: object) -> PlatformRule:
    if not isinstance(raw, dict):
        raise PolicyError(f"Платформа «{name}» должна быть объектом.")
    min_chars = int(_number(raw, "min_chars", 0))
    max_chars = int(_number(raw, "max_chars", 4000))
    if min_chars < 0 or max_chars < 1 or min_chars > max_chars:
        raise PolicyError(
            f"Платформа «{name}»: проверьте min_chars/max_chars."
        )
    return PlatformRule(
        name=name,
        min_chars=min_chars,
        max_chars=max_chars,
        require_title=_boolean(raw, "require_title", True),
        require_cta=_boolean(raw, "require_cta", True),
        min_hashtags=int(_number(raw, "min_hashtags", 0)),
        max_hashtags=int(_number(raw, "max_hashtags", 30)),
        allowed_formats=_string_list(raw, "allowed_formats"),
        max_exclamations=int(_number(raw, "max_exclamations", 3)),
        max_emoji=int(_number(raw, "max_emoji", 5)),
        max_caps_words=int(_number(raw, "max_caps_words", 0)),
    )


def _scoring(raw: object) -> ScoringConfig:
    if not isinstance(raw, dict):
        raise PolicyError("Ключ scoring должен быть объектом.")
    penalties_raw = raw.get("penalties", {})
    if not isinstance(penalties_raw, dict):
        raise PolicyError("scoring.penalties должен быть объектом.")
    penalties = {
        str(severity): float(_number(penalties_raw, str(severity), 0))
        for severity in SEVERITIES
    }
    layer_weights_raw = raw.get("layer_weights", {})
    if not isinstance(layer_weights_raw, dict):
        raise PolicyError("scoring.layer_weights должен быть объектом.")
    thresholds_raw = raw.get("thresholds", {})
    if not isinstance(thresholds_raw, dict):
        raise PolicyError("scoring.thresholds должен быть объектом.")
    return ScoringConfig(
        base=_number(raw, "base", 100),
        penalties=penalties,
        layer_weights={
            str(key): float(value)
            for key, value in layer_weights_raw.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        },
        judge_weight=_number(raw, "judge_weight", 0.2),
        thresholds={
            "approve": _number(thresholds_raw, "approve", 85),
            "needs_revision": _number(thresholds_raw, "needs_revision", 60),
        },
    )


def _decision(raw: object) -> DecisionConfig:
    if not isinstance(raw, dict):
        raise PolicyError("Ключ decision должен быть объектом.")
    reject_on = str(raw.get("reject_on", "error"))
    if reject_on not in SEVERITIES:
        raise PolicyError("decision.reject_on должен быть info/warning/error.")
    return DecisionConfig(
        reject_on=reject_on,
        human_review_always=_boolean(raw, "human_review_always", True),
        needs_revision_on=_string_list(raw, "needs_revision_on"),
        duplicate_threshold=_number(raw, "duplicate_threshold", 0.9),
    )


def _judge(raw: object) -> JudgeConfig:
    if not isinstance(raw, dict):
        raise PolicyError("Ключ judge должен быть объектом.")
    model_env = str(raw.get("model_env", "JUDGE_MODEL")).strip() or "JUDGE_MODEL"
    default_model = str(raw.get("default_model", "gpt-4o-mini")).strip()
    model = os.getenv(model_env, "").strip() or default_model
    fallback = _number(raw, "fallback_score", 70)
    min_score = _number(raw, "min_score", 70)
    judge_weight = _number(raw, "weight", 0.2)
    if not 0 <= fallback <= 100 or not 0 <= min_score <= 100:
        raise PolicyError("judge.fallback_score/min_score должны быть в диапазоне 0..100.")
    if not 0 <= judge_weight <= 1:
        raise PolicyError("judge.weight должен быть в диапазоне 0..1.")
    return JudgeConfig(
        enabled=_boolean(raw, "enabled", True),
        model_env=model_env,
        default_model=default_model,
        model=model,
        temperature=_number(raw, "temperature", 0),
        fallback_score=fallback,
        weight=judge_weight,
        min_score=min_score,
        timeout_seconds=int(_number(raw, "timeout_seconds", 30)),
        max_reasons=int(_number(raw, "max_reasons", 5)),
        failed_severity=str(raw.get("failed_severity", "warning")),
        low_score_severity=str(raw.get("low_score_severity", "warning")),
        brand_voice_severity=str(raw.get("brand_voice_severity", "warning")),
        system_prompt=str(raw.get("system_prompt", "")),
        user_template=str(raw.get("user_template", "")),
    )


def _locations(
    config: dict[str, object],
) -> tuple[dict[str, str], dict[str, tuple[str, ...]], dict[str, str]]:
    raw = config.get("locations", {})
    if not isinstance(raw, dict) or not raw:
        raise PolicyError("Ключ locations должен быть непустым объектом.")
    niches: dict[str, str] = {}
    names: dict[str, tuple[str, ...]] = {}
    hashtag_niches: dict[str, str] = {}
    for code, entry in raw.items():
        if not isinstance(entry, dict):
            raise PolicyError(f"Локация «{code}» должна быть объектом.")
        niche = str(entry.get("niche", "")).strip()
        if not niche:
            raise PolicyError(f"Локация «{code}»: не указана ниша.")
        niches[str(code)] = niche
        names[str(code)] = _string_list(entry, "names")
        hashtag_niche = " ".join(
            str(entry.get("hashtag_niche", "")).split()
        )
        if hashtag_niche:
            hashtag_niches[str(code)] = hashtag_niche
    return niches, names, hashtag_niches


def _build_policy(
    niche: str,
    config: dict[str, object],
    version: str,
    source_paths: tuple[str, ...],
) -> ContentPolicy:
    location_niches, location_names, location_hashtag_niches = _locations(config)

    platforms_raw = config.get("platforms", {})
    if not isinstance(platforms_raw, dict) or not platforms_raw:
        raise PolicyError("Ключ platforms должен быть непустым объектом.")
    platforms = {
        str(name).strip().lower(): _platform_rule(str(name).strip().lower(), raw)
        for name, raw in platforms_raw.items()
    }
    default_platform = str(config.get("default_platform", "telegram")).strip().lower()
    if default_platform not in platforms:
        raise PolicyError(
            f"default_platform «{default_platform}» отсутствует в platforms."
        )

    require_raw = config.get("require_claims", {})
    if isinstance(require_raw, bool):
        require_claims = require_raw
    elif isinstance(require_raw, dict):
        require_claims = bool(require_raw.get(niche, False))
    else:
        raise PolicyError("require_claims должен быть true/false или объектом по нишам.")

    claim_severity = _severity_map(config, "claim_severity")
    unknown_types = set(claim_severity) - set(CLAIM_TYPES)
    if unknown_types:
        raise PolicyError(
            "claim_severity: неизвестные типы утверждений "
            + ", ".join(sorted(unknown_types))
        )

    max_claims = int(_number(config, "max_claims_without_source", 0))
    if max_claims < 0:
        raise PolicyError("max_claims_without_source не может быть отрицательным.")

    reporting = config.get("reporting", {})
    if not isinstance(reporting, dict):
        raise PolicyError("Ключ reporting должен быть объектом.")
    notes_max_chars = int(_number(reporting, "notes_summary_max_chars", 500))
    if notes_max_chars < 50:
        raise PolicyError("notes_summary_max_chars должен быть не меньше 50.")

    brand_voice = config.get("brand_voice", {})
    if not isinstance(brand_voice, dict):
        raise PolicyError("Ключ brand_voice должен быть объектом.")

    return ContentPolicy(
        niche=niche,
        version=version,
        location_niches=location_niches,
        location_names=location_names,
        location_hashtag_niches=location_hashtag_niches,
        allow_multi_location=_boolean(config, "allow_multi_location", False),
        forbidden_claims=_string_list(config, "forbidden_claims"),
        forbidden_phrases=_string_list(config, "forbidden_phrases"),
        forbidden_regex=_string_list(config, "forbidden_regex"),
        required_disclaimers=_string_list(config, "required_disclaimers"),
        alcohol_requires_age_marker=_boolean(
            config, "alcohol_requires_age_marker", False
        ),
        age_marker=str(config.get("age_marker", "18+")).strip(),
        max_claims_without_source=max_claims,
        require_claims=require_claims,
        claim_severity=claim_severity,
        service_markers=_string_list(config, "service_markers"),
        product_markers=_string_list(config, "product_markers"),
        specific_product_markers=_string_list(
            config, "specific_product_markers"
        ),
        supply_confirmation_markers=_string_list(
            config, "supply_confirmation_markers"
        ),
        niche_markers=_string_list(config, "niche_markers"),
        content_generic_words=_string_list(config, "content_generic_words"),
        supply_note_triggers=_string_list(config, "supply_note_triggers"),
        bureaucratic_words=_string_list(config, "bureaucratic_words"),
        aggressive_cta=_string_list(config, "aggressive_cta"),
        required_fields=_string_list(
            config, "required_fields", DEFAULT_REQUIRED_FIELDS
        ),
        unresolved_placeholders=_string_list(
            config,
            "unresolved_placeholders",
            ("требуется уточнение", "todo", "xxxx"),
        ),
        structural_severities=_severity_map(config, "structural_severities"),
        fact_severities=_severity_map(config, "fact_severities"),
        claim_markers=_markers(config),
        claim_regex=_claim_regex(config),
        platforms=platforms,
        default_platform=default_platform,
        scoring=_scoring(config.get("scoring", {})),
        decision=_decision(config.get("decision", {})),
        judge=_judge(config.get("judge", {})),
        notes_summary_max_chars=notes_max_chars,
        rubric=_string_list(brand_voice, "rubric"),
        source_paths=source_paths,
        raw=config,
    )


def _version(config: dict[str, object], files: tuple[Path, ...]) -> str:
    payload = {
        "schema_version": config.get("schema_version", 1),
        "files": [path.name for path in files],
        "config": config,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:12]


def _cache_key(policy_dir: Path, niche: str) -> tuple[object, ...]:
    parts: list[object] = [str(policy_dir.resolve()), niche]
    for path in (
        policy_dir / COMMON_POLICY_FILE,
        policy_dir / f"{niche}.yaml",
    ):
        if path.is_file():
            stat = path.stat()
            parts.extend((path.name, stat.st_mtime_ns, stat.st_size))
        else:
            parts.extend((path.name, -1, -1))
    return tuple(parts)


def load_content_policy(
    niche: str,
    *,
    policy_dir: Path = DEFAULT_POLICY_DIR,
) -> ContentPolicy:
    """Загружает общую и нишевую политику, проверяет структуру и типы."""
    niche = str(niche or "").strip()
    if not niche:
        raise PolicyError("Не указана ниша для загрузки политики.")
    policy_dir = Path(policy_dir)
    key = _cache_key(policy_dir, niche)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached

    files = (policy_dir / COMMON_POLICY_FILE, policy_dir / f"{niche}.yaml")
    common = _read_yaml(files[0])
    niche_config = _read_yaml(files[1])
    declared_niche = str(niche_config.get("niche", "")).strip()
    if declared_niche != niche:
        raise PolicyError(
            f"Файл {files[1].name} описывает нишу «{declared_niche}», "
            f"а запрошена «{niche}»."
        )

    merged = _deep_merge(common, niche_config)
    version = _version(merged, files)
    policy = _build_policy(
        niche,
        merged,
        version,
        tuple(path.name for path in files),
    )
    _CACHE[key] = policy
    return policy


def niche_for_location(
    location_id: str,
    *,
    policy_dir: Path = DEFAULT_POLICY_DIR,
) -> str:
    """Определяет нишу локации по конфигурации quality_gate.yaml."""
    key = " ".join(str(location_id or "").split())
    if not key:
        raise PolicyError("Не указана локация для выбора ниши.")
    common = _read_yaml(Path(policy_dir) / COMMON_POLICY_FILE)
    location_niches, _names, _hashtag_niches = _locations(common)

    direct = location_niches.get(key)
    if direct:
        return direct

    parsed = parse_locations(key)
    niches = {location_niches[code] for code in parsed if code in location_niches}
    if len(parsed) > 1 and len(niches) == 1:
        raise PolicyError(
            f"Локация «{key}» содержит несколько точек; гейт требует одну."
        )
    if len(niches) == 1:
        return niches.pop()
    raise PolicyError(
        f"Локация «{key}» не описана в {COMMON_POLICY_FILE} (locations)."
    )


def load_platform_rule(policy: ContentPolicy, platform: str) -> PlatformRule:
    """Возвращает правило платформы или правило по умолчанию."""
    name = " ".join(str(platform or "").split()).lower()
    rule = policy.platforms.get(name)
    if rule is not None:
        return rule
    return policy.platforms[policy.default_platform]


def hashtag_niche_for_location(
    location_id: str,
    *,
    policy_dir: Path = DEFAULT_POLICY_DIR,
) -> str:
    """Возвращает ярлык ниши банка хештегов для локации.

    Ярлык задаётся в ``quality_gate.yaml`` (``hashtag_niche``) и должен
    совпадать со значением колонки «Ниша» в листе 04_Банк хештегов.
    Если значение не задано — возвращает пустую строку.
    """
    key = " ".join(str(location_id or "").split())
    if not key:
        return ""
    try:
        common = _read_yaml(Path(policy_dir) / COMMON_POLICY_FILE)
    except PolicyError:
        return ""
    _niches, _names, hashtag_niches = _locations(common)
    direct = hashtag_niches.get(key)
    if direct:
        return direct
    parsed = parse_locations(key)
    found = {
        hashtag_niches[code]
        for code in parsed
        if hashtag_niches.get(code)
    }
    if len(found) == 1:
        return found.pop()
    return ""


def supply_confirmation_markers_for_location(
    location_id: str,
    *,
    policy_dir: Path = DEFAULT_POLICY_DIR,
) -> tuple[str, ...]:
    """Маркеры неподтверждённого наличия для ниши локации из её YAML."""
    try:
        niche = niche_for_location(location_id, policy_dir=policy_dir)
        policy = load_content_policy(niche, policy_dir=policy_dir)
    except PolicyError:
        return ()
    return policy.supply_confirmation_markers


def _brand_codes(codes, known_codes):
    """Коды локации плюс общий бренд той же группы (``*_SHARED``)."""
    allowed = set(codes)
    for code in codes:
        if code.endswith("_SHARED"):
            continue
        prefix = code.split("_")[0]
        for other in known_codes:
            if other.endswith("_SHARED") and other.split("_")[0] == prefix:
                allowed.add(other)
    return allowed


def location_brand_codes(location_id, *, policy_dir=DEFAULT_POLICY_DIR):
    """Коды локации и общего бренда для проверки названий из YAML."""
    key = " ".join(str(location_id or "").split())
    if not key:
        return ()
    try:
        common = _read_yaml(Path(policy_dir) / COMMON_POLICY_FILE)
    except PolicyError:
        return ()
    _niches, names, _hashtag_niches = _locations(common)
    parsed = parse_locations(key)
    if not parsed and key in names:
        parsed = [key]
    return tuple(sorted(_brand_codes(parsed, names)))


def location_names_for_location(location_id, *, policy_dir=DEFAULT_POLICY_DIR):
    """Названия локации и её бренда из ``quality_gate.yaml``."""
    codes = location_brand_codes(location_id, policy_dir=policy_dir)
    if not codes:
        return ()
    try:
        common = _read_yaml(Path(policy_dir) / COMMON_POLICY_FILE)
    except PolicyError:
        return ()
    _niches, names, _hashtag_niches = _locations(common)
    result = []
    for code in codes:
        for name in names.get(code, ()):
            if name and name not in result:
                result.append(name)
    return tuple(result)


def content_generic_words_for_location(location_id, *, policy_dir=DEFAULT_POLICY_DIR):
    """Общие слова ниши (например, «салон», «магазин») из её YAML."""
    try:
        niche = niche_for_location(location_id, policy_dir=policy_dir)
        policy = load_content_policy(niche, policy_dir=policy_dir)
    except PolicyError:
        return ()
    return policy.content_generic_words


def supply_note_triggers_for_location(location_id, *, policy_dir=DEFAULT_POLICY_DIR):
    """Признаки «публикуй после подтверждения поставки» из YAML ниши."""
    try:
        niche = niche_for_location(location_id, policy_dir=policy_dir)
        policy = load_content_policy(niche, policy_dir=policy_dir)
    except PolicyError:
        return ()
    return policy.supply_note_triggers


def _marker_words(policy):
    markers = policy.niche_markers or (
        *policy.service_markers,
        *policy.product_markers,
        *policy.specific_product_markers,
    )
    return tuple(
        " ".join(str(marker).lower().replace("ё", "е").split())
        for marker in markers
        if str(marker).strip()
    )


def foreign_niche_markers(text, location_id, *, policy_dir=DEFAULT_POLICY_DIR):
    """Маркеры чужих ниш, найденные в идее; пусто, если тема своя."""
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not normalized:
        return ()
    try:
        own_niche = niche_for_location(location_id, policy_dir=policy_dir)
        own_policy = load_content_policy(own_niche, policy_dir=policy_dir)
    except PolicyError:
        return ()
    if any(marker in normalized for marker in _marker_words(own_policy)):
        return ()
    found = []
    for path in sorted(Path(policy_dir).glob("*.yaml")):
        if path.name == COMMON_POLICY_FILE:
            continue
        try:
            data = _read_yaml(path)
        except PolicyError:
            continue
        niche = str(data.get("niche", "")).strip()
        if not niche or niche == own_niche:
            continue
        markers = _string_list(data, "niche_markers")
        if not markers:
            markers = (
                *_string_list(data, "service_markers"),
                *_string_list(data, "product_markers"),
                *_string_list(data, "specific_product_markers"),
            )
        for marker in markers:
            value = " ".join(str(marker).lower().replace("ё", "е").split())
            if value and value in normalized and marker not in found:
                found.append(marker)
    return tuple(found)


def clear_policy_cache() -> None:
    """Сбрасывает кеш политик (нужно в тестах при правке YAML)."""
    _CACHE.clear()

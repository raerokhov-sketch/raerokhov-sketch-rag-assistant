"""Модели Content Quality Gate: проблемы, утверждения, политики, отчёты."""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True)
class ValidationIssue:
    """Одна проблема, найденная правилом или judge."""

    layer: str  # structural | factual | location | policy | brand | judge | scoring
    severity: str  # info | warning | error
    code: str
    message: str
    evidence: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "layer": self.layer,
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class ClaimCheck:
    """Проверенное утверждение поста и его подтверждение в facts."""

    claim_type: str  # price | promotion | service | product | address | hours | availability
    value: str
    source_text: str
    confirmed: bool
    evidence: str | None = None
    fact_source: str = ""

    def to_dict(self) -> dict[str, str | bool | None]:
        return {
            "claim_type": self.claim_type,
            "value": self.value,
            "source_text": self.source_text,
            "confirmed": self.confirmed,
            "evidence": self.evidence,
            "fact_source": self.fact_source,
        }


@dataclass(frozen=True)
class JudgeResult:
    """Результат LLM-as-judge: совещательный сигнал, не решение."""

    score: float
    reasons: tuple[str, ...] = ()
    failed: bool = False
    raw: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "score": round(float(self.score), 1),
            "reasons": list(self.reasons),
            "failed": self.failed,
            "raw": self.raw,
        }


@dataclass(frozen=True)
class PlatformRule:
    """Требования к посту на конкретной платформе."""

    name: str
    min_chars: int
    max_chars: int
    require_title: bool = True
    require_cta: bool = True
    min_hashtags: int = 0
    max_hashtags: int = 30
    allowed_formats: tuple[str, ...] = ()
    max_exclamations: int = 3
    max_emoji: int = 5
    max_caps_words: int = 0


@dataclass(frozen=True)
class ScoringConfig:
    base: float = 100
    penalties: dict[str, float] = field(
        default_factory=lambda: {"info": 0.0, "warning": 4.0, "error": 25.0}
    )
    layer_weights: dict[str, float] = field(default_factory=dict)
    judge_weight: float = 0.2
    thresholds: dict[str, float] = field(
        default_factory=lambda: {"approve": 85.0, "needs_revision": 60.0}
    )


@dataclass(frozen=True)
class DecisionConfig:
    reject_on: str = "error"
    human_review_always: bool = True
    needs_revision_on: tuple[str, ...] = ()
    duplicate_threshold: float = 0.9


@dataclass(frozen=True)
class JudgeConfig:
    enabled: bool = True
    model_env: str = "JUDGE_MODEL"
    default_model: str = "gpt-4o-mini"
    model: str = ""
    temperature: float = 0.0
    fallback_score: float = 70.0
    weight: float = 0.2
    min_score: float = 70.0
    timeout_seconds: int = 30
    max_reasons: int = 5
    failed_severity: str = "warning"
    low_score_severity: str = "warning"
    brand_voice_severity: str = "warning"
    system_prompt: str = ""
    user_template: str = ""


@dataclass(frozen=True)
class ContentPolicy:
    """Политика ниши, собранная из YAML."""

    niche: str
    version: str
    location_niches: dict[str, str]
    location_names: dict[str, tuple[str, ...]]
    location_hashtag_niches: dict[str, str]
    allow_multi_location: bool
    forbidden_claims: tuple[str, ...]
    forbidden_phrases: tuple[str, ...]
    forbidden_regex: tuple[str, ...]
    required_disclaimers: tuple[str, ...]
    alcohol_requires_age_marker: bool
    age_marker: str
    max_claims_without_source: int
    require_claims: bool
    claim_severity: dict[str, str]
    service_markers: tuple[str, ...]
    product_markers: tuple[str, ...]
    bureaucratic_words: tuple[str, ...]
    aggressive_cta: tuple[str, ...]
    required_fields: tuple[str, ...]
    unresolved_placeholders: tuple[str, ...]
    structural_severities: dict[str, str]
    fact_severities: dict[str, str]
    claim_markers: dict[str, tuple[str, ...]]
    claim_regex: dict[str, tuple[str, ...]]
    platforms: dict[str, PlatformRule]
    default_platform: str
    scoring: ScoringConfig
    decision: DecisionConfig
    judge: JudgeConfig
    notes_summary_max_chars: int = 500
    rubric: tuple[str, ...] = ()
    source_paths: tuple[str, ...] = ()
    raw: dict[str, object] = field(default_factory=dict, repr=False)
    specific_product_markers: tuple[str, ...] = ()
    supply_confirmation_markers: tuple[str, ...] = ()
    niche_markers: tuple[str, ...] = ()
    content_generic_words: tuple[str, ...] = ()
    supply_note_triggers: tuple[str, ...] = ()


@dataclass
class ValidationReport:
    """Полный отчёт гейта: доказательства, score и решение."""

    is_valid: bool
    decision: str  # approve | needs_revision | rejected
    score: float
    issues: list[ValidationIssue]
    checked_at: datetime
    facts_used: list[str]
    policy_version: str
    niche: str
    claim_checks: list[ClaimCheck]
    judge: JudgeResult | None
    draft_publication_id: str
    human_review_required: bool
    contacts_added: bool = False
    brand_applied: str = ""

    def errors(self) -> list[ValidationIssue]:
        return [issue for issue in self.issues if issue.severity == "error"]

    def warnings(self) -> list[ValidationIssue]:
        return [issue for issue in self.issues if issue.severity == "warning"]

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "is_valid": self.is_valid,
            "decision": self.decision,
            "score": round(float(self.score), 1),
            "checked_at": self.checked_at.isoformat(),
            "niche": self.niche,
            "policy_version": self.policy_version,
            "draft_publication_id": self.draft_publication_id,
            "human_review_required": self.human_review_required,
            "facts_used": list(self.facts_used),
            "issues": [issue.to_dict() for issue in self.issues],
            "claim_checks": [claim.to_dict() for claim in self.claim_checks],
            "judge": self.judge.to_dict() if self.judge is not None else None,
            "contacts_added": self.contacts_added,
            "brand_applied": self.brand_applied,
        }


class PolicyError(RuntimeError):
    """Политика отсутствует или невалидна: гейт не может принять решение."""


class QualityGateError(RuntimeError):
    """Пост не допущен к записи в лист 11."""

    def __init__(
        self,
        report: ValidationReport,
        report_path: Path | None = None,
    ) -> None:
        self.report = report
        self.report_path = report_path
        super().__init__(
            f"Content Quality Gate: {report.decision} (score {report.score:.1f})"
        )

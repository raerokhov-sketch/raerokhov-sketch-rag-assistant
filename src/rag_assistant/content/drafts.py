"""Черновики контент-плана и поста: живут вне Excel до утверждения.

Черновик плана хранится в ``output/content_plan_draft.json``, черновик поста —
в ``output/post_drafts/<publication_id>.json``. В листы 11 и 12 они попадают
только после подтверждения пользователя.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path

from ..config import PROJECT_ROOT

OUTPUT_DIR = PROJECT_ROOT / "output"
POST_DRAFTS_DIR = OUTPUT_DIR / "post_drafts"
PLAN_DRAFT_PATH = OUTPUT_DIR / "content_plan_draft.json"

SCHEMA_VERSION = 1
PLAN_STATUS_DRAFT = "draft"
PLAN_STATUS_APPROVED = "approved"
POST_STATUS_DRAFT = "draft"
POST_STATUS_APPROVED = "approved"
POST_SOURCE_MODE_PLAN = "plan"
POST_SOURCE_MODE_IDEA = "idea"


def utc_now() -> str:
    """Текущее время в ISO-формате (UTC)."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _normalize(text: str) -> str:
    return " ".join(str(text or "").split())


def _digest(*parts: str) -> str:
    payload = "\u001f".join(parts).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _require_iso_date(value: str, field_name: str) -> None:
    try:
        date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Поле {field_name} должно быть датой вида YYYY-MM-DD: {value!r}"
        ) from exc


def content_hash_for(text: str) -> str:
    """SHA-256 итогового текста поста."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ContentPlanDraft:
    """Строка черновика контент-плана (лист 12 до утверждения)."""

    location_id: str
    period_start: str
    period_end: str
    date: str
    day_of_week: str
    format: str
    topic: str
    idea: str = ""
    free_slots: str = ""
    notes: str = ""
    status: str = PLAN_STATUS_DRAFT
    plan_id_override: str = ""

    @property
    def plan_id(self) -> str:
        """Идентификатор уникален внутри периода: зависит от темы и идеи."""
        if self.plan_id_override:
            return self.plan_id_override
        return self._computed_plan_id()

    def _computed_plan_id(self) -> str:
        digest = _digest(_normalize(self.topic), _normalize(self.idea))[:8]
        return f"plan-{self.location_id}-{self.date}-{digest}"

    def validate(self) -> None:
        """Проверяет поля, без которых строка листа 12 бессмысленна."""
        for name in ("location_id", "period_start", "period_end", "date", "topic"):
            if not _normalize(getattr(self, name)):
                raise ValueError(f"В черновике плана не заполнено поле {name}")
        _require_iso_date(self.period_start, "period_start")
        _require_iso_date(self.period_end, "period_end")
        _require_iso_date(self.date, "date")

    def to_dict(self) -> dict[str, str]:
        return {
            "plan_id": self.plan_id,
            "location_id": self.location_id,
            "period_start": self.period_start,
            "period_end": self.period_end,
            "date": self.date,
            "day_of_week": self.day_of_week,
            "format": self.format,
            "topic": self.topic,
            "idea": self.idea,
            "free_slots": self.free_slots,
            "status": self.status,
            "notes": self.notes,
        }

    def to_sheet_row(self) -> dict[str, str]:
        """Готовая строка листа 12: новый план ещё не связан с публикацией."""
        row = self.to_dict()
        row["publication_id"] = ""
        return row

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "ContentPlanDraft":
        draft = cls(
            location_id=str(data.get("location_id", "")),
            period_start=str(data.get("period_start", "")),
            period_end=str(data.get("period_end", "")),
            date=str(data.get("date", "")),
            day_of_week=str(data.get("day_of_week", "")),
            format=str(data.get("format", "")),
            topic=str(data.get("topic", "")),
            idea=str(data.get("idea", "")),
            free_slots=str(data.get("free_slots", "")),
            notes=str(data.get("notes", "")),
            status=str(data.get("status", "")) or PLAN_STATUS_DRAFT,
        )
        saved_plan_id = str(data.get("plan_id", "")).strip()
        if saved_plan_id and saved_plan_id != draft._computed_plan_id():
            draft = replace(draft, plan_id_override=saved_plan_id)
        return draft


@dataclass(frozen=True)
class PostDraft:
    """Черновик поста: создаётся по строке листа 12, живёт вне Excel."""

    plan_id: str
    date: str
    location_id: str
    platform: str
    format: str
    topic: str
    title: str
    text: str
    hashtags: str = ""
    cta: str = ""
    visual_description: str = ""
    notes: str = ""
    source_mode: str = POST_SOURCE_MODE_PLAN
    status: str = POST_STATUS_DRAFT
    visual_source: str = ""
    visual_paths: tuple[str, ...] = ()
    # Пожелание по стилю картинки свободным запросом («новогоднее настроение»,
    # «в синих тонах»): идёт в промпт только как оформление и никогда не меняет
    # текст карточки со слотами (запуск 12В).
    visual_wish: str = ""
    post_format: str = "post"
    # Сторис карточки «Свободные окошки» (запуск 14): активные области строк
    # телефона, Telegram и онлайн-записи (доли 0..1 от размера картинки) и
    # аккаунт, на который выкладываются сторис локации. Картинка не кликается:
    # области нужны для стикеров «Ссылка» и будущей автопубликации.
    story_link_areas: tuple[dict, ...] = ()
    story_account: str = ""

    @property
    def content_hash(self) -> str:
        """Хеш итогового текста: попадает в лист 11 при одобрении."""
        return content_hash_for(self.text)

    @property
    def publication_id(self) -> str:
        digest = _digest(
            self.date,
            self.location_id,
            _normalize(self.topic),
            self.content_hash,
        )[:12]
        return f"pub-{digest}"

    def validate(self) -> None:
        """Проверяет поля, обязательные для строки листа 11."""
        for name in ("date", "location_id", "platform", "topic", "title", "text"):
            if not _normalize(getattr(self, name)):
                raise ValueError(f"В черновике поста не заполнено поле {name}")
        _require_iso_date(self.date, "date")

    def to_dict(self) -> dict[str, object]:
        return {
            "plan_id": self.plan_id,
            "publication_id": self.publication_id,
            "date": self.date,
            "location_id": self.location_id,
            "platform": self.platform,
            "format": self.format,
            "topic": self.topic,
            "title": self.title,
            "text": self.text,
            "hashtags": self.hashtags,
            "cta": self.cta,
            "visual_description": self.visual_description,
            "status": self.status,
            "source_mode": self.source_mode,
            "content_hash": self.content_hash,
            "notes": self.notes,
            "visual_source": self.visual_source,
            "visual_paths": list(self.visual_paths),
            "visual_wish": self.visual_wish,
            "post_format": self.post_format,
            "story_link_areas": [dict(item) for item in self.story_link_areas],
            "story_account": self.story_account,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "PostDraft":
        return cls(
            plan_id=str(data.get("plan_id", "")),
            date=str(data.get("date", "")),
            location_id=str(data.get("location_id", "")),
            platform=str(data.get("platform", "")),
            format=str(data.get("format", "")),
            topic=str(data.get("topic", "")),
            title=str(data.get("title", "")),
            text=str(data.get("text", "")),
            hashtags=str(data.get("hashtags", "")),
            cta=str(data.get("cta", "")),
            visual_description=str(data.get("visual_description", "")),
            notes=str(data.get("notes", "")),
            source_mode=str(data.get("source_mode", "")) or POST_SOURCE_MODE_PLAN,
            status=str(data.get("status", "")) or POST_STATUS_DRAFT,
            visual_source=str(data.get("visual_source", "") or ""),
            visual_paths=tuple(
                str(item) for item in (data.get("visual_paths") or ())
            ),
            visual_wish=str(data.get("visual_wish", "") or ""),
            post_format=str(data.get("post_format", "") or "post"),
            story_link_areas=tuple(
                dict(item)
                for item in (data.get("story_link_areas") or ())
                if isinstance(item, dict)
            ),
            story_account=str(data.get("story_account", "") or ""),
        )


def save_plan_drafts(
    drafts: Sequence[ContentPlanDraft],
    path: Path = PLAN_DRAFT_PATH,
) -> Path:
    """Сохраняет черновики плана в JSON; в Excel ничего не пишет."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": utc_now(),
        "drafts": [draft.to_dict() for draft in drafts],
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def load_plan_drafts(path: Path = PLAN_DRAFT_PATH) -> list[ContentPlanDraft]:
    """Читает черновики плана из JSON."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Файл черновика плана не найден: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("drafts") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Файл черновика плана должен содержать список drafts.")
    return [
        ContentPlanDraft.from_dict(row) for row in rows if isinstance(row, dict)
    ]


def save_post_draft(
    draft: PostDraft,
    directory: Path = POST_DRAFTS_DIR,
) -> Path:
    """Сохраняет черновик поста в ``output/post_drafts``; Excel не трогает."""
    draft.validate()
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{draft.publication_id}.json"
    payload = {
        "schema_version": SCHEMA_VERSION,
        "saved_at": utc_now(),
        **draft.to_dict(),
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def load_post_draft(path: Path) -> PostDraft:
    """Читает черновик поста из JSON."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Файл черновика поста не найден: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Файл черновика поста должен содержать JSON-объект.")
    return PostDraft.from_dict(data)

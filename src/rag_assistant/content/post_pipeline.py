"""Подготовка черновика поста по строке листа 12 без записи в Excel."""

from dataclasses import dataclass, field
from pathlib import Path

from ..knowledge.search import KnowledgeHit, search_knowledge
from .drafts import POST_SOURCE_MODE_PLAN, PostDraft
from .facts import Facts, collect_facts
from .registry_import import read_sheet_records

MAX_CONTEXT_HITS = 8


@dataclass(frozen=True)
class PostContext:
    """Факты базы знаний по теме и локации будущего поста."""

    location_id: str
    topic: str
    facts: Facts
    hits: tuple[KnowledgeHit, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def context_text(self) -> str:
        """Текст контекста для будущей генерации поста."""
        blocks = [self.facts.context()]
        if self.hits:
            blocks.append(
                "Фрагменты базы знаний по теме:\n"
                + "\n\n".join(hit.text for hit in self.hits)
            )
        return "\n\n".join(block for block in blocks if block)


def find_plan_row(
    path: Path,
    *,
    plan_id: str,
    date: str = "",
    topic: str = "",
) -> dict[str, str] | None:
    """Находит строку листа 12, из которой создаётся черновик поста."""
    for record in read_sheet_records(Path(path), "plans"):
        if record.get("plan_id") != plan_id:
            continue
        if date and record.get("date") != date:
            continue
        if topic and record.get("topic") != topic:
            continue
        return dict(record)
    return None


def collect_post_context(
    topic: str,
    location_id: str,
    *,
    platform: str = "Telegram",
    collection=None,
    top_k: int = MAX_CONTEXT_HITS,
) -> PostContext:
    """Собирает факты локации и фрагменты базы знаний по теме (RAG)."""
    topic = " ".join(topic.split())
    if not topic:
        raise ValueError("Тема поста не должна быть пустой.")
    facts = collect_facts(location_id, platform=platform, collection=collection)
    hits = tuple(
        search_knowledge(
            topic,
            top_k=top_k,
            collection=collection,
            location_id=location_id,
        )
    )
    warnings = list(facts.warnings)
    if not hits:
        warnings.append("В базе знаний нет фрагментов по теме: нужен ручной фактчек.")
    return PostContext(
        location_id=location_id,
        topic=topic,
        facts=facts,
        hits=hits,
        warnings=tuple(warnings),
    )


def build_post_draft(
    plan_row: dict[str, str],
    *,
    platform: str,
    title: str,
    text: str,
    hashtags: str = "",
    cta: str = "",
    visual_description: str = "",
    notes: str = "",
    source_mode: str = POST_SOURCE_MODE_PLAN,
) -> PostDraft:
    """Собирает черновик поста из строки плана и готовых полей генерации."""
    return PostDraft(
        plan_id=str(plan_row.get("plan_id", "")),
        date=str(plan_row.get("date", "")),
        location_id=str(plan_row.get("location_id", "")),
        platform=platform,
        format=str(plan_row.get("format", "")),
        topic=str(plan_row.get("topic", "")),
        title=title,
        text=text,
        hashtags=hashtags,
        cta=cta,
        visual_description=visual_description,
        notes=notes,
        source_mode=source_mode,
    )

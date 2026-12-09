"""Правка черновика контент-плана: детерминированно или через LLM."""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date

from .drafts import ContentPlanDraft
from .facts import Facts
from .safety import Issue
from .validators import (
    FORMATION_STORIES,
    KIND_POST,
    KIND_STORIES,
    PlanSlot,
    PROMO_MARKERS,
    PROMO_PHRASES,
    validate_confirmed_promotions,
    validate_free_slots_plan,
    validate_locations,
    validate_no_invented_promotions,
    validate_plan,
)

LLMCallable = Callable[[str, str, float], str]
_EMPTY = re.compile(r"[0-9A-Za-zА-Яа-яЁё]")


class PlanEditError(RuntimeError):
    """Не удалось применить правку к плану."""


def has_meaningful_text(value: str) -> bool:
    """True, если после удаления эмодзи/пунктуации остались буквы или цифры."""
    return bool(_EMPTY.search(str(value or "")))


def _index(value: str, total: int) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise PlanEditError(f"Некорректный номер пункта: {value!r}") from exc
    if not 1 <= number <= total:
        raise PlanEditError(f"В плане нет пункта {number}: всего {total}.")
    return number - 1


def _remove_promo(text: str) -> str:
    """Удаляет только предложения с акционными маркерами."""
    sentences = re.split(r"(?<=[.!?])\s+", str(text or ""))
    kept: list[str] = []
    for sentence in sentences:
        lowered = sentence.lower()
        if any(marker in lowered for marker in (*PROMO_MARKERS, *PROMO_PHRASES)):
            continue
        kept.append(sentence)
    return " ".join(part.strip() for part in kept if part.strip())


def _apply_free_edit(
    drafts: Sequence[ContentPlanDraft],
    instruction: str,
    llm: LLMCallable,
) -> list[ContentPlanDraft]:
    system = (
        "Ты редактируешь контент-план. Верни строго JSON "
        '{"rows":[{"index":1,"topic":"...","idea":"...","format":"..."}]}. '
        "Не меняй даты, plan_id, period_start/end, location_id."
    )
    rows = [
        {
            "index": index,
            "date": draft.date,
            "topic": draft.topic,
            "idea": draft.idea,
            "format": draft.format,
        }
        for index, draft in enumerate(drafts, start=1)
    ]
    user = (
        "Текущий план:\n"
        + json.dumps(rows, ensure_ascii=False)
        + "\nПравка: "
        + instruction
    )
    try:
        raw = llm(system, user, 0.0)
        data = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
        edited_rows = data.get("rows")
    except Exception as exc:
        raise PlanEditError(f"LLM не вернула корректную правку: {exc}") from exc
    if not isinstance(edited_rows, list):
        raise PlanEditError("В ответе LLM нет rows.")
    result = list(drafts)
    for row in edited_rows:
        if not isinstance(row, dict):
            continue
        index = _index(str(row.get("index", "")), len(result))
        source = result[index]
        result[index] = replace(
            source,
            topic=str(row.get("topic", source.topic)).strip() or source.topic,
            idea=str(row.get("idea", source.idea)).strip(),
            format=str(row.get("format", source.format)).strip() or source.format,
            plan_id_override=source.plan_id,
        )
    return result


def apply_plan_edit(
    drafts: Sequence[ContentPlanDraft],
    instruction: str,
    *,
    llm: LLMCallable | None = None,
) -> list[ContentPlanDraft]:
    """Применяет правку, не меняя даты и вычисляемые plan_id."""
    drafts = list(drafts)
    text = " ".join((instruction or "").lower().replace("ё", "е").split())
    if not text:
        raise PlanEditError("Пустая инструкция правки.")

    swap = re.search(r"поменяй(?:те)?\s+местами\s+(\d+)\s+и\s+(\d+)", text)
    if swap:
        first = _index(swap.group(1), len(drafts))
        second = _index(swap.group(2), len(drafts))
        left, right = drafts[first], drafts[second]
        drafts[first] = replace(
            left,
            topic=right.topic,
            idea=right.idea,
            format=right.format,
            plan_id_override=left.plan_id,
        )
        drafts[second] = replace(
            right,
            topic=left.topic,
            idea=left.idea,
            format=left.format,
            plan_id_override=right.plan_id,
        )
        return drafts

    remove_promo = re.search(
        r"(?:убери(?:те)?|удали(?:те)?)\s+акци[юи]\s+в\s+пункте\s+(\d+)",
        text,
    )
    if remove_promo:
        index = _index(remove_promo.group(1), len(drafts))
        draft = drafts[index]
        idea = _remove_promo(draft.idea)
        topic = _remove_promo(draft.topic) or draft.topic
        notes = draft.notes
        if not has_meaningful_text(idea):
            notes = (notes + "\n! пункт требует перегенерации: идея пустая").strip()
        drafts[index] = replace(draft, topic=topic, idea=idea, notes=notes)
        return drafts

    remove_item = re.search(
        r"(?:убери(?:те)?|удали(?:те)?)\s+пункт\s+(\d+)",
        text,
    )
    if remove_item:
        index = _index(remove_item.group(1), len(drafts))
        del drafts[index]
        return drafts

    if llm is not None:
        return _apply_free_edit(drafts, instruction, llm)
    raise PlanEditError(
        "Правка не распознана. Используйте «Поменяй местами N и M», "
        "«Убери пункт N» или «Убери акцию в пункте N»."
    )


def validate_plan_drafts(
    drafts: Sequence[ContentPlanDraft],
    *,
    location_id: str,
    start: date,
    days: int,
    facts: Facts | None = None,
) -> list[Issue]:
    """Повторная валидация плана, включая акции и пустые идеи."""
    slots: list[PlanSlot] = []
    for draft in drafts:
        try:
            day = date.fromisoformat(draft.date)
        except ValueError:
            continue
        kind = (
            KIND_STORIES
            if FORMATION_STORIES.lower() in draft.format.lower()
            else KIND_POST
        )
        slots.append(
            PlanSlot(
                date=day,
                weekday=draft.day_of_week,
                formation=draft.format,
                kind=kind,
                location_id=location_id,
                topic=draft.topic,
            )
        )
    issues = validate_plan(slots, location_id, start, days)
    if not any(draft.free_slots.strip() for draft in drafts):
        issues.extend(validate_free_slots_plan(slots, location_id, days))
    promo_names = facts.promotion_names() if facts is not None else []
    promotions_absent = facts.has_no_promotions if facts is not None else False
    for draft in drafts:
        text = f"{draft.topic} {draft.idea}"
        issues.extend(validate_locations(text, location_id))
        if not has_meaningful_text(draft.idea):
            issues.append(
                Issue(
                    code="empty_plan_idea",
                    severity="critical",
                    message=f"Пункт {draft.date}: пустая идея, нужна перегенерация.",
                    fragment=draft.topic,
                )
            )
        issues.extend(validate_no_invented_promotions(text, promotions_absent))
        issues.extend(validate_confirmed_promotions(text, promo_names))
    return issues

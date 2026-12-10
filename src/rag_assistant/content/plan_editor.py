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
    WEEKDAY_FORMS,
    PlanSlot,
    PROMO_MARKERS,
    PROMO_PHRASES,
    has_meaningful_text,
    validate_confirmed_promotions,
    validate_free_slots_plan,
    validate_locations,
    validate_no_invented_promotions,
    validate_no_stock_claims,
    validate_plan,
    validate_plan_ideas,
)

LLMCallable = Callable[[str, str, float], str]
_EMPTY = re.compile(r"[0-9A-Za-zА-Яа-яЁё]")


class PlanEditError(RuntimeError):
    """Не удалось применить правку к плану."""


class PlanNoChangeError(PlanEditError):
    """Правка распознана, но план не изменился."""


def _index(value: str, total: int) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise PlanEditError(f"Некорректный номер пункта: {value!r}") from exc
    if not 1 <= number <= total:
        raise PlanEditError(f"В плане нет пункта {number}: всего {total}.")
    return number - 1


def _same_text(left: str, right: str) -> bool:
    return " ".join(str(left).split()) == " ".join(str(right).split())


def _draft_weekday(draft: ContentPlanDraft) -> int | None:
    """День недели строки: по дате, иначе по подписи day_of_week."""
    try:
        return date.fromisoformat(str(draft.date)).weekday()
    except ValueError:
        pass
    label = " ".join(str(draft.day_of_week).split()).lower().replace("ё", "е")
    for form, index in WEEKDAY_FORMS:
        if label.startswith(form):
            return index
    return None


def _mentioned_weekdays(text: str) -> set[int]:
    """Находит упомянутые в инструкции дни недели (0 — понедельник)."""
    found: set[int] = set()
    for token in re.findall(r"[а-яa-z]+", text):
        for form, index in WEEKDAY_FORMS:
            if (len(form) <= 2 and token == form) or (
                len(form) > 2 and token.startswith(form)
            ):
                found.add(index)
                break
    return found


def _weekday_targets(
    drafts: Sequence[ContentPlanDraft],
    text: str,
) -> set[int] | None:
    """Индексы строк, совпадающих с днём недели из инструкции.

    ``None`` — день недели в инструкции не упомянут.
    """
    mentioned = _mentioned_weekdays(text)
    if not mentioned:
        return None
    return {
        index
        for index, draft in enumerate(drafts)
        if _draft_weekday(draft) in mentioned
    }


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


_PROMO_WORD_PREFIXES = (
    "акци",
    "скидк",
    "распродаж",
    "спецпредлож",
    "специальн",
    "предложен",
    "подарок",
)
_WORD = re.compile(r"[0-9A-Za-zА-Яа-яЁё\-]+")


def _neutralize(value: str) -> str:
    """Убирает акционные слова из темы, оставляя нейтральную суть."""
    words = _WORD.findall(str(value or ""))
    kept = [
        word
        for word in words
        if not any(
            word.lower().startswith(prefix) for prefix in _PROMO_WORD_PREFIXES
        )
    ]
    while kept and kept[0].lower() in {"на", "для", "по"}:
        kept.pop(0)
    text = " ".join(kept).strip()
    return text[:1].upper() + text[1:] if text else ""


def _regenerate_slot(
    drafts: Sequence[ContentPlanDraft],
    index: int,
    *,
    llm: LLMCallable,
    facts=None,
    location_id: str = "",
) -> list[ContentPlanDraft]:
    """Перегенерирует один слот: дата и формат сохраняются."""
    draft = drafts[index]
    promo_names = facts.promotion_names() if facts is not None else []
    context = ""
    if facts is not None and hasattr(facts, "context"):
        try:
            context = facts.context(4000)
        except Exception:
            context = ""
    promotions_rule = (
        "Акции можно упоминать только такие: " + "; ".join(promo_names)
        if promo_names
        else "Акции использовать нельзя: подтверждённых акций нет."
    )
    system = (
        "Ты пишешь одну строку контент-плана для соцсетей. "
        "Верни строго JSON {\"topic\": \"...\", \"idea\": \"...\"}. "
        "Используй только подтверждённые факты. "
        "Не придумывай цены, услуги, товары, адреса и часы. "
        + promotions_rule
    )
    user = (
        f"Локация: {location_id}\n"
        f"Дата: {draft.date} ({draft.day_of_week})\n"
        f"Формат: {draft.format}\n"
        f"Подтверждённые факты:\n{context or 'нет данных'}\n"
        "Придумай новую тему и идею публикации без акционных формулировок."
    )
    try:
        raw = llm(system, user, 0.6)
        start, end = raw.find("{"), raw.rfind("}")
        data = json.loads(raw[start : end + 1])
    except Exception as exc:
        raise PlanEditError(f"LLM не вернула корректную тему: {exc}") from exc
    topic = str(data.get("topic", "")).strip() if isinstance(data, dict) else ""
    idea = str(data.get("idea", "")).strip() if isinstance(data, dict) else ""
    if not has_meaningful_text(topic):
        raise PlanEditError("LLM вернула пустую тему для пункта.")
    notes = (draft.notes + "\nслот перегенерирован").strip()
    result = list(drafts)
    result[index] = replace(
        draft,
        topic=topic,
        idea=idea,
        notes=notes,
        plan_id_override=draft.plan_id,
    )
    return result


def _apply_free_edit(
    drafts: Sequence[ContentPlanDraft],
    instruction: str,
    llm: LLMCallable,
    *,
    target_index: int | None = None,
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
            "day_of_week": draft.day_of_week,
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
    if target_index is not None:
        target = drafts[target_index]
        system += " Меняй только указанную строку, остальные не трогай."
        user += (
            f"\nМеняй только пункт index={target_index + 1} "
            f"({target.date}, {target.day_of_week}); остальные строки верни "
            "без изменений."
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
    applied_target = False
    for row in edited_rows:
        if not isinstance(row, dict):
            continue
        index = _index(str(row.get("index", "")), len(result))
        if target_index is not None and index != target_index:
            continue
        applied_target = True
        source = result[index]
        result[index] = replace(
            source,
            topic=str(row.get("topic", source.topic)).strip() or source.topic,
            idea=str(row.get("idea", source.idea)).strip(),
            format=str(row.get("format", source.format)).strip() or source.format,
            plan_id_override=source.plan_id,
        )
    if target_index is not None and not applied_target:
        target = drafts[target_index]
        raise PlanEditError(
            f"LLM не изменила пункт {target_index + 1} ({target.date}, "
            f"{target.day_of_week})."
        )
    return result


def apply_plan_edit(
    drafts: Sequence[ContentPlanDraft],
    instruction: str,
    *,
    llm: LLMCallable | None = None,
    facts=None,
    location_id: str = "",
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
        number = remove_promo.group(1)
        index = _index(number, len(drafts))
        draft = drafts[index]
        idea = _remove_promo(draft.idea)
        topic_removed = _remove_promo(draft.topic)
        topic = (
            topic_removed
            if has_meaningful_text(topic_removed)
            else _neutralize(draft.topic)
        )
        notes = draft.notes
        if not has_meaningful_text(idea):
            notes = (notes + "\n! пункт требует перегенерации: идея пустая").strip()
        if not has_meaningful_text(topic):
            topic = "Уточнить тему"
            notes = (notes + "\n! пункт требует перегенерации: тема пустая").strip()
        if _same_text(topic, draft.topic) and _same_text(idea, draft.idea):
            raise PlanNoChangeError(
                f"Акционная формулировка в пункте {number} не найдена. "
                "Нужна замена пункта."
            )
        drafts[index] = replace(draft, topic=topic, idea=idea, notes=notes)
        return drafts

    regenerate = re.search(
        r"(?:замени(?:те)?\s+пункт\s+(\d+))"
        r"|(?:придумай(?:те)?\s+(?:другую\s+)?тему\s+(?:для\s+)?пункта?\s+(\d+))",
        text,
    )
    if regenerate:
        number = regenerate.group(1) or regenerate.group(2)
        index = _index(number, len(drafts))
        if llm is None:
            raise PlanEditError(
                "Перегенерация пункта недоступна: LLM не подключена."
            )
        return _regenerate_slot(
            drafts, index, llm=llm, facts=facts, location_id=location_id
        )

    remove_item = re.search(
        r"(?:убери(?:те)?|удали(?:те)?)\s+пункт\s+(\d+)",
        text,
    )
    if remove_item:
        index = _index(remove_item.group(1), len(drafts))
        del drafts[index]
        return drafts

    weekday_targets = _weekday_targets(drafts, text)
    if weekday_targets is not None:
        if not weekday_targets:
            raise PlanEditError(
                "В плане нет строки на указанный день недели."
            )
        if len(weekday_targets) > 1:
            numbers = ", ".join(
                str(index + 1) for index in sorted(weekday_targets)
            )
            raise PlanEditError(
                "В периоде несколько строк на этот день недели "
                f"({numbers}): укажите номер пункта."
            )
        index = next(iter(weekday_targets))
        if llm is None:
            raise PlanEditError(
                "Правка по дню недели недоступна: LLM не подключена."
            )
        return _apply_free_edit(
            drafts, instruction, llm, target_index=index
        )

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
    stock_markers: Sequence[str] = (),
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
    issues.extend(
        validate_plan_ideas([(draft.date, draft.topic, draft.idea) for draft in drafts])
    )
    promo_names = facts.promotion_names() if facts is not None else []
    promotions_absent = facts.has_no_promotions if facts is not None else False
    for draft in drafts:
        text = f"{draft.topic} {draft.idea}"
        issues.extend(validate_locations(text, location_id))
        issues.extend(validate_no_invented_promotions(text, promotions_absent))
        issues.extend(validate_confirmed_promotions(text, promo_names))
        issues.extend(validate_no_stock_claims(text, stock_markers))
    return issues

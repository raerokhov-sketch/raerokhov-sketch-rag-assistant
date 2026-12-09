"""LLM-as-judge: совещательная оценка качества поста."""

import json
from collections.abc import Callable

from ..config import CHAT_MODEL, create_openai_client
from ..knowledge.locations import location_label
from .drafts import PostDraft
from .quality_models import ContentPolicy, JudgeResult

ChatCallable = Callable[[str, str, float], str]


def parse_judge_response(
    raw: str,
    *,
    fallback_score: float,
    max_reasons: int,
) -> JudgeResult:
    """Достаёт score и reasons из ответа judge, иначе включает fallback."""
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end <= start:
        return JudgeResult(
            score=fallback_score,
            reasons=("Judge вернул ответ без JSON",),
            failed=True,
            raw=raw[:2000],
        )
    try:
        data = json.loads(raw[start : end + 1])
        score = float(data["score"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return JudgeResult(
            score=fallback_score,
            reasons=("Не удалось разобрать score judge",),
            failed=True,
            raw=raw[:2000],
        )
    score = max(0.0, min(100.0, score))
    reasons_raw = data.get("reasons", [])
    reasons = (
        tuple(str(item).strip() for item in reasons_raw if str(item).strip())
        if isinstance(reasons_raw, list)
        else ()
    )
    return JudgeResult(
        score=score,
        reasons=reasons[: max(0, max_reasons)],
        failed=False,
        raw=raw[:2000],
    )


def _build_user_prompt(
    template: str,
    draft: PostDraft,
    policy: ContentPolicy,
    facts_context: str,
) -> str:
    values = {
        "location": location_label(draft.location_id),
        "topic": draft.topic,
        "title": draft.title,
        "text": draft.text,
        "rubric": "\n".join(f"- {item}" for item in policy.rubric),
        "facts_context": facts_context,
    }
    prompt = template or (
        "Локация: {location}\nТема: {topic}\nЗаголовок: {title}\n"
        "Текст: {text}\nRubric: {rubric}\nПодтверждённые факты:\n{facts_context}"
    )
    for key, value in values.items():
        prompt = prompt.replace("{" + key + "}", value)
    return prompt


def evaluate_post_quality(
    draft: PostDraft,
    policy: ContentPolicy,
    *,
    facts_context: str,
    chat: ChatCallable | None = None,
) -> JudgeResult:
    """Оценивает пост по rubric модели; не принимает финальное решение."""
    config = policy.judge
    if not config.enabled:
        return JudgeResult(score=100.0, reasons=(), failed=False, raw="judge_disabled")
    user_prompt = _build_user_prompt(
        config.user_template, draft, policy, facts_context
    )
    try:
        if chat is not None:
            raw = chat(config.system_prompt, user_prompt, config.temperature)
        else:
            response = create_openai_client().chat.completions.create(
                model=config.model or CHAT_MODEL,
                temperature=config.temperature,
                messages=[
                    {"role": "system", "content": config.system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                timeout=config.timeout_seconds,
            )
            if not response.choices:
                raise RuntimeError("Chat API вернул ответ без вариантов генерации.")
            raw = response.choices[0].message.content or ""
        if not str(raw).strip():
            raise RuntimeError("Chat API вернул пустой ответ.")
    except Exception as exc:  # сеть, API, таймаут
        return JudgeResult(
            score=config.fallback_score,
            reasons=(f"Judge недоступен: {exc}",),
            failed=True,
            raw="",
        )
    return parse_judge_response(
        raw,
        fallback_score=config.fallback_score,
        max_reasons=config.max_reasons,
    )

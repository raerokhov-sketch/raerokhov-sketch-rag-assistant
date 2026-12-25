"""Оркестратор контент-ассистента: факты, модель, проверки, статус."""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date

from ..cache import SQLiteAnswerCache
from ..config import CHAT_MODEL, create_openai_client
from ..knowledge.locations import ZH_LOCATIONS
from ..knowledge.manifest import load_manifest
from .calendar import sanitize_season
from .contacts import append_contact_block, contacts_from_profile
from .dates import project_today
from .drafts import PostDraft
from .duplicates import (
    EMPTY_REGISTRY_WARNING,
    PublicationCandidate,
    find_duplicates,
    recent_topics,
)
from .entities import (
    extract_declared_entities,
    replace_unknown_entities,
    sanitize_unknown_products,
)
from .facts import (
    Facts,
    assess_request_coverage,
    collect_facts,
    has_promotion_intent,
    hashtag_geos_for_post,
)
from .json_utils import loads_lenient
from .plan_parser import drafts_from_slots
from .modes import (
    check_request,
    draft_request,
    ideas_request,
    plan_request,
    post_request,
    quick_request,
)
from .post_prompt import collect_prompt_facts, promotions_block, supply_note_required
from .post_source import request_date_from_text
from .prompts import load_system_prompt, prompt_version
from .policies import (
    load_content_policy,
    niche_for_location,
    supply_confirmation_markers_for_location,
)
from .quality_gate import check_medical_claims, check_supply_claims
from .registry import ContentRegistry
from .safety import (
    FREE_SLOTS_SAFE_PHRASE,
    Issue,
    replace_serpukhov_place,
    sanitize_text,
)
from .validators import (
    KIND_FREE_SLOTS,
    PlanSlot,
    build_free_slots,
    build_schedule,
    replace_unknown_hashtags,
    validate_confirmed_promotions,
    validate_cta,
    validate_entities,
    validate_free_slots,
    validate_free_slots_plan,
    validate_locations,
    validate_no_free_services,
    validate_no_invented_promotions,
    validate_no_stock_claims,
    validate_plan,
    validate_plan_ideas,
    validate_prices,
    validate_prices_for_entities,
    validate_soon_services,
    validate_text_hashtags,
    validate_visuals,
    replace_unconfirmed_cta,
)

STATUS_READY = "Готов к проверке"
STATUS_FIX = "Требует правки"
CREATE_TEMPERATURE = 0.7
CHECK_TEMPERATURE = 0.0
MAX_DRAFT_VARIANTS = 5
MIN_DRAFT_VARIANTS = 3
UNAVAILABLE_NOTE = "Требуется уточнение"
GENERIC_CONTENT_WORDS = ("пост", "сторис", "reels")
CHECK_DRAFT_TOPIC = "Проверка текста"

_IDEAS_MARKER = "СИЛЬНЫЕ ИДЕИ:"
_CHECKLIST_MARKER = "ПРОВЕРИТЬ ПЕРЕД ПУБЛИКАЦИЕЙ:"
_NUMBERED_LINE = re.compile(r"^\s*\d+[.)]\s*")


@dataclass(frozen=True)
class Reply:
    """Ответ ассистента с результатами проверок."""

    mode: str
    location_id: str
    text: str
    status: str
    issues: tuple[Issue, ...] = ()
    fixes: tuple[str, ...] = ()
    cached: bool = False
    knowledge_version: str = ""
    prompt_version: str = ""
    plan_drafts: tuple = ()

    @property
    def blocked(self) -> bool:
        return any(issue.critical for issue in self.issues)

    def render(self) -> str:
        """Готовый текст для консоли."""
        parts = [self.text.strip(), "", f"Статус: {self.status}"]
        if self.fixes:
            parts.append("Автоматические исправления:")
            parts.extend(f"  - {fix}" for fix in self.fixes)
        if self.issues:
            parts.append("Замечания проверки:")
            parts.extend(
                f"  - [{issue.severity}] {issue.message}"
                + (f" ({issue.fragment})" if issue.fragment else "")
                for issue in self.issues
            )
        return "\n".join(parts)


def _split_marker(text: str, marker: str) -> tuple[str, str]:
    index = text.find(marker)
    if index == -1:
        return text, ""
    return text[:index], text[index + len(marker) :]


def _parse_plan_rows(block: str, slots: list[PlanSlot]) -> list[PlanSlot]:
    filled: list[PlanSlot] = []
    rows = [
        line.strip()
        for line in block.splitlines()
        if "|" in line and _NUMBERED_LINE.match(line)
    ]
    for index, slot in enumerate(slots):
        if index >= len(rows):
            filled.append(
                PlanSlot(
                    date=slot.date,
                    weekday=slot.weekday,
                    formation=slot.formation,
                    kind=slot.kind,
                    location_id=slot.location_id,
                    topic=UNAVAILABLE_NOTE,
                )
            )
            continue
        parts = [part.strip() for part in rows[index].split("|")]
        topic = parts[1] if len(parts) > 1 else UNAVAILABLE_NOTE
        idea = parts[2] if len(parts) > 2 else ""
        cta = parts[3] if len(parts) > 3 else ""
        filled.append(
            PlanSlot(
                date=slot.date,
                weekday=slot.weekday,
                formation=slot.formation,
                kind=slot.kind,
                location_id=slot.location_id,
                topic=" · ".join(part for part in (topic, idea, cta) if part),
            )
        )
    return filled


def _extract_json(raw: str) -> dict | None:
    """Достаёт первый JSON-объект из ответа модели."""
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = loads_lenient(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _fill_slots_from_json(
    data: dict | None,
    slots: list[PlanSlot],
) -> tuple[list[PlanSlot], list[str], list[str]]:
    """Заполняет каркас плана данными модели, сохраняя даты и форматы кода."""
    rows = data.get("rows") if isinstance(data, dict) else None
    rows = rows if isinstance(rows, list) else []
    ideas = data.get("ideas") if isinstance(data, dict) else None
    checklist = data.get("checklist") if isinstance(data, dict) else None
    ideas_list = [
        f"{index + 1}. {str(item).strip()}"
        for index, item in enumerate(ideas if isinstance(ideas, list) else [])
        if str(item).strip()
    ]
    checklist_list = [
        f"- {str(item).strip()}"
        for item in (checklist if isinstance(checklist, list) else [])
        if str(item).strip()
    ]

    filled: list[PlanSlot] = []
    for index, slot in enumerate(slots):
        row = rows[index] if index < len(rows) and isinstance(rows[index], dict) else {}
        parts = [
            str(row.get(key, "")).strip()
            for key in ("topic", "idea", "cta")
            if str(row.get(key, "")).strip()
        ]
        filled.append(
            PlanSlot(
                date=slot.date,
                weekday=slot.weekday,
                formation=slot.formation,
                kind=slot.kind,
                location_id=slot.location_id,
                topic=" · ".join(parts) if parts else UNAVAILABLE_NOTE,
            )
        )
    return filled, ideas_list, checklist_list


def _bullets(block: str) -> list[str]:
    return [
        line.strip()
        for line in block.splitlines()
        if _NUMBERED_LINE.match(line) or line.strip().startswith("-")
    ]


def render_plan(
    facts: Facts,
    slots: list[PlanSlot],
    ideas: list[str],
    checklist: list[str],
    free_slots: list[PlanSlot] | None = None,
) -> str:
    """Формирует markdown-таблицу контент-плана."""
    content_slots = [slot for slot in slots if slot.kind != KIND_FREE_SLOTS]
    header = (
        "| № | Дата | День | Формат | Тема и идея |\n"
        "| --- | --- | --- | --- | --- |"
    )
    rows = [
        f"| {index + 1} | {slot.date.strftime('%d.%m.%Y')} | {slot.weekday} | "
        f"{slot.formation} | {slot.topic or UNAVAILABLE_NOTE} |"
        for index, slot in enumerate(content_slots)
    ]
    lines = [f"Контент-план для «{facts.label}»", header, *rows]
    if free_slots:
        lines.extend(
            [
                "",
                "Свободные окошки (ежедневно, не заменяют обычные публикации):",
                "| Дата | День | Публикация |",
                "| --- | --- | --- |",
            ]
        )
        lines.extend(
            f"| {slot.date.strftime('%d.%m.%Y')} | {slot.weekday} | {slot.topic} |"
            for slot in free_slots
        )
    if ideas:
        lines.extend(["", "Сильные идеи:", *ideas])
    if checklist:
        lines.extend(["", "Проверить перед публикацией:", *checklist])
    if facts.warnings:
        lines.extend(["", "Предупреждения по данным:"])
        lines.extend(f"- {warning}" for warning in facts.warnings)
    return "\n".join(lines)


class ContentAssistant:
    """Контент-ассистент: работает только по данным базы знаний."""

    def __init__(
        self,
        *,
        cache: SQLiteAnswerCache | None = None,
        collection=None,
        chat=None,
        system_prompt: str | None = None,
        platform: str = "Telegram",
        registry: ContentRegistry | None = None,
    ) -> None:
        self._cache = cache if cache is not None else SQLiteAnswerCache()
        self._collection = collection
        self._chat = chat
        self._system_prompt = system_prompt
        self._platform = platform
        self._registry = registry if registry is not None else ContentRegistry()

    @property
    def registry(self) -> ContentRegistry:
        return self._registry

    # --- публичные режимы -------------------------------------------------

    def plan(
        self,
        location_id: str,
        start: date | None = None,
        days: int = 7,
        *,
        previous_topics: Sequence[str] = (),
        regen_nonce: int = 0,
        extra_instruction: str = "",
    ) -> Reply:
        start = start or project_today()
        slots = build_schedule(location_id, start, days)
        free_slots = build_free_slots(location_id, start, days)
        facts = self._facts(location_id)
        excluded = recent_topics(self._registry)
        request = plan_request(
            facts,
            slots,
            start,
            days,
            excluded,
            previous_topics=previous_topics,
            extra_instruction=extra_instruction,
        )
        cache_key = f"{start.isoformat()}|{days}|{'|'.join(excluded)}"
        if regen_nonce > 0:
            cache_key = f"{cache_key}|regen-{regen_nonce}"

        raw, cached = self._generate(
            "plan", request, location_id, CREATE_TEMPERATURE, cache_key
        )
        data = _extract_json(raw)
        filled, ideas, checklist = _fill_slots_from_json(data, slots)
        extra: list[Issue] = []
        if data is None:
            filled = _parse_plan_rows(raw, slots)
            extra.append(
                Issue(
                    code="plan_parse_failed",
                    severity="warning",
                    message=(
                        "Модель вернула план не в JSON. Темы заполнены частично, "
                        "проверьте план вручную."
                    ),
                )
            )
        text = render_plan(facts, filled, ideas, checklist, free_slots)

        issues = validate_plan(filled, location_id, start, days)
        issues.extend(validate_free_slots_plan(filled + free_slots, location_id, days))
        issues.extend(self._duplicate_issues(filled, location_id))
        issues.extend(self._registry_issues())
        if self._registry.is_empty():
            text = f"{text}\n\n{EMPTY_REGISTRY_WARNING}"
        drafts = drafts_from_slots(location_id, start, days, filled, free_slots)
        issues.extend(
            validate_plan_ideas(
                [(draft.date, draft.topic, draft.idea) for draft in drafts]
            )
        )
        reply = self._finalize(
            "plan", location_id, text, facts, cached, extra_issues=[*issues, *extra]
        )
        return replace(reply, plan_drafts=tuple(drafts))

    def ideas(
        self,
        location_id: str,
        source_plan: str | None = None,
        goal: str | None = None,
    ) -> Reply:
        facts = self._facts(location_id)
        request_text = " ".join(
            str(part or "") for part in (source_plan, goal)
        ).strip()
        post_date = self._post_date_for_text(request_text)
        promotions, promo_block = self._promotion_prompt(
            location_id, facts, request_text, post_date
        )
        promo_intent = has_promotion_intent(request_text)
        if promo_intent and not promotions:
            return self._no_active_promotions_reply(
                "ideas", location_id, post_date
            )
        prompt_facts = self._prompt_facts_for_request(
            facts, request_text, post_date
        )
        request = ideas_request(
            prompt_facts,
            source_plan,
            goal,
            promotions_block=promo_block,
            promo_intent=bool(promo_intent and promotions),
        )
        raw, cached = self._generate(
            "ideas",
            request,
            location_id,
            CREATE_TEMPERATURE,
            f"{source_plan or ''}|{goal or ''}",
        )
        return self._finalize(
            "ideas",
            location_id,
            raw,
            facts,
            cached,
            extra_issues=self._registry_issues(),
            user_request=request_text,
        )

    def quick(self, location_id: str, request: str) -> Reply:
        if not request.strip():
            raise ValueError("Запрос не должен быть пустым.")
        facts = self._facts(location_id)
        coverage = assess_request_coverage(
            request, location_id, collection=self._collection
        )
        if not coverage.covered:
            return self._clarification(location_id, facts, request, coverage)
        post_date = self._post_date_for_text(request)
        promotions, promo_block = self._promotion_prompt(
            location_id, facts, request, post_date
        )
        promo_intent = has_promotion_intent(request)
        if promo_intent and not promotions:
            return self._no_active_promotions_reply(
                "quick", location_id, post_date
            )
        prompt_facts = self._prompt_facts_for_request(
            facts, request, post_date
        )
        raw, cached = self._generate(
            "quick",
            quick_request(
                prompt_facts,
                request,
                promotions_block=promo_block,
                promo_intent=bool(promo_intent and promotions),
            ),
            location_id,
            CREATE_TEMPERATURE,
            request,
        )
        return self._finalize(
            "quick",
            location_id,
            raw,
            facts,
            cached,
            extra_issues=self._registry_issues(),
            user_request=request,
        )

    def draft(self, location_id: str, idea: str, count: int = 3) -> Reply:
        if not (MIN_DRAFT_VARIANTS <= count <= MAX_DRAFT_VARIANTS):
            raise ValueError(
                f"Количество вариантов должно быть от {MIN_DRAFT_VARIANTS} "
                f"до {MAX_DRAFT_VARIANTS}."
            )
        facts = self._facts(location_id)
        post_date = self._post_date_for_text(idea)
        promotions, promo_block = self._promotion_prompt(
            location_id, facts, idea, post_date
        )
        promo_intent = has_promotion_intent(idea)
        if promo_intent and not promotions:
            return self._no_active_promotions_reply(
                "draft", location_id, post_date
            )
        coverage = assess_request_coverage(
            idea, location_id, collection=self._collection
        )
        if not coverage.covered and not (promo_intent and promotions):
            return self._clarification(location_id, facts, idea, coverage)
        prompt_facts = self._prompt_facts_for_request(
            facts, idea, post_date
        )
        raw, cached = self._generate(
            "draft",
            draft_request(
                prompt_facts,
                idea,
                count,
                promotions_block=promo_block,
                promo_intent=bool(promo_intent and promotions),
            ),
            location_id,
            CREATE_TEMPERATURE,
            f"{idea}|{count}",
        )
        return self._finalize(
            "draft",
            location_id,
            raw,
            facts,
            cached,
            extra_issues=self._registry_issues(),
            user_request=idea,
        )

    def check(self, location_id: str, text: str) -> Reply:
        if not text.strip():
            raise ValueError("Текст для проверки не должен быть пустым.")
        facts = self._facts(location_id)
        request = check_request(facts, text, self._platform)
        raw, cached = self._generate(
            "check", request, location_id, CHECK_TEMPERATURE, text
        )
        # Названия сверяем только по блоку ИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ: цитаты из
        # столбца «Фрагмент» таблицы — не товары (пункт 25).
        issues = list(
            self._common_checks(
                text, facts, location_id, text, names_from_declared=True
            )
        )
        issues.extend(
            self._common_checks(
                raw, facts, location_id, text, names_from_declared=True
            )
        )
        issues.extend(self._medical_claim_issues(location_id, facts, text))
        issues.extend(self._supply_claim_issues(location_id, facts, text))
        issues.extend(self._registry_issues())
        status = STATUS_FIX if any(issue.critical for issue in issues) else STATUS_READY
        return Reply(
            mode="check",
            location_id=location_id,
            text=raw,
            status=status,
            issues=tuple(issues),
            cached=cached,
            knowledge_version=self._knowledge_version(),
            prompt_version=self._prompt_version(),
        )

    def _medical_claim_issues(
        self, location_id: str, facts: Facts, text: str
    ) -> list[Issue]:
        """Правило medical_claim для присланного на проверку текста (пункт 25)."""
        try:
            policy = load_content_policy(niche_for_location(location_id))
        except Exception:
            return []
        draft = PostDraft(
            plan_id="",
            date=project_today().isoformat(),
            location_id=location_id,
            platform=self._platform,
            format="",
            topic=CHECK_DRAFT_TOPIC,
            title="",
            text=text,
        )
        issues: list[Issue] = []
        for issue in check_medical_claims(draft, facts, policy):
            if issue.code != "medical_claim":
                continue
            issues.append(
                Issue(
                    code=issue.code,
                    severity="critical",
                    message=issue.message,
                    fragment=str(getattr(issue, "evidence", "") or ""),
                )
            )
        return issues

    def post(
        self,
        location_id: str,
        text: str,
        visual_description: str = "",
    ) -> Reply:
        if not text.strip():
            raise ValueError("Основа поста не должна быть пустой.")
        facts = self._facts(location_id)
        request_text = f"{text} {visual_description}".strip()
        post_date = self._post_date_for_text(request_text)
        prompt_facts = self._prompt_facts_for_request(
            facts, request_text, post_date
        )
        raw, cached = self._generate(
            "post",
            post_request(prompt_facts, text, self._platform, visual_description),
            location_id,
            CREATE_TEMPERATURE,
            f"{text}|{visual_description}",
        )
        reply = self._finalize(
            "post",
            location_id,
            raw,
            facts,
            cached,
            extra_issues=self._registry_issues(),
            user_request=request_text,
        )
        return reply





    # --- внутренняя логика ------------------------------------------------

    def _supply_claim_issues(
        self,
        location_id: str,
        facts: Facts,
        text: str,
        *,
        date_value=None,
    ) -> list[Issue]:
        """Правило supply_claim для текста режима/проверки (пункт 30)."""
        try:
            policy = load_content_policy(niche_for_location(location_id))
        except Exception:
            return []
        draft = PostDraft(
            plan_id="",
            date=(date_value or project_today()).isoformat(),
            location_id=location_id,
            platform=self._platform,
            format="",
            topic=CHECK_DRAFT_TOPIC,
            title="",
            text=text,
        )
        issues: list[Issue] = []
        for issue in check_supply_claims(draft, facts, policy):
            if issue.code != "supply_claim":
                continue
            issues.append(
                Issue(
                    code=issue.code,
                    severity="critical",
                    message=issue.message,
                    fragment=str(getattr(issue, "evidence", "") or ""),
                )
            )
        return issues

    def _post_date_for_text(self, text: str):
        return request_date_from_text(text, today=project_today())

    def _promotion_prompt(
        self,
        location_id: str,
        facts: Facts,
        request_text: str,
        post_date,
    ) -> tuple[tuple[dict, ...], str]:
        """Акции на дату публикации тем же путём, что у «Готового поста»."""
        plan_row = {
            "plan_id": "",
            "location_id": location_id,
            "date": post_date.isoformat(),
            "format": "",
            "topic": " ".join(str(request_text or "").split()),
            "idea": " ".join(str(request_text or "").split()),
            "notes": "",
        }
        try:
            prepared = collect_prompt_facts(
                plan_row,
                facts,
                platform=self._platform,
                today=post_date,
            )
        except Exception:
            return (), ""
        promotions = tuple(prepared.promotions)
        if not promotions:
            return (), ""
        return promotions, promotions_block(promotions, post_date)

    def _no_active_promotions_reply(
        self,
        mode: str,
        location_id: str,
        post_date,
    ) -> Reply:
        message = f"Действующих акций на {post_date.isoformat()} в базе нет."
        return Reply(
            mode=mode,
            location_id=location_id,
            text=message,
            status=STATUS_FIX,
            issues=(
                Issue(
                    code="no_active_promotions",
                    severity="critical",
                    message=message,
                ),
            ),
            knowledge_version=self._knowledge_version(),
            prompt_version=self._prompt_version(),
        )

    def _prompt_facts_for_request(
        self,
        facts: Facts,
        request_text: str,
        post_date,
    ) -> Facts:
        hashtags = hashtag_geos_for_post(
            facts, request_text=request_text, post_date=post_date
        )
        return replace(facts, hashtags=tuple(hashtags.items()))

    def _facts(self, location_id: str) -> Facts:
        return collect_facts(
            location_id,
            platform=self._platform,
            collection=self._collection,
        )

    def _knowledge_version(self) -> str:
        manifest = load_manifest()
        return manifest.knowledge_version if manifest else "unknown"

    def _system_text(self) -> str:
        if self._system_prompt is None:
            self._system_prompt = load_system_prompt()
        return self._system_prompt

    def _prompt_version(self) -> str:
        return prompt_version(self._system_text())

    def _namespace(self, mode: str, location_id: str, payload: str) -> str:
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
        return "|".join(
            (
                mode,
                location_id,
                self._knowledge_version(),
                self._prompt_version(),
                digest,
            )
        )

    def _generate(
        self,
        mode: str,
        request: str,
        location_id: str,
        temperature: float,
        payload: str,
    ) -> tuple[str, bool]:
        namespace = self._namespace(mode, location_id, payload)
        question = hashlib.sha256(request.encode("utf-8")).hexdigest()
        cached_answer = self._cache.get(question, namespace=namespace)
        if cached_answer is not None:
            return cached_answer, True
        answer = self._complete(request, temperature)
        self._cache.put(question, answer, namespace=namespace)
        return answer, False

    def _complete(self, request: str, temperature: float) -> str:
        if self._chat is not None:
            return self._chat(self._system_text(), request, temperature)
        response = create_openai_client().chat.completions.create(
            model=CHAT_MODEL,
            temperature=temperature,
            messages=[
                {"role": "system", "content": self._system_text()},
                {"role": "user", "content": request},
            ],
        )
        if not response.choices:
            raise RuntimeError("Chat API вернул ответ без вариантов генерации.")
        content = response.choices[0].message.content
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("Chat API вернул пустой ответ.")
        return content.strip()

    def _clarification(
        self,
        location_id: str,
        facts: Facts,
        request: str,
        coverage,
    ) -> Reply:
        nearest = coverage.best_entity or "подходящих позиций нет"
        text = (
            "Требуется уточнение: в базе знаний нет подтверждённых данных по запросу "
            f"«{request.strip()[:120]}».\n"
            f"Ближайшее подтверждённое в базе: {nearest}.\n"
            "Уточните товар, услугу или тему — и я подготовлю идеи."
        )
        return Reply(
            mode="clarification",
            location_id=location_id,
            text=text,
            status=STATUS_FIX,
            issues=(
                Issue(
                    code="no_confirmed_data",
                    severity="critical",
                    message=(
                        "В базе знаний нет подтверждённых данных по запросу: "
                        "нужно уточнение у владельца"
                    ),
                ),
            ),
            knowledge_version=self._knowledge_version(),
            prompt_version=self._prompt_version(),
        )

    def _registry_issues(self) -> list[Issue]:
        if not self._registry.is_empty():
            return []
        return [
            Issue(
                code="empty_publication_registry",
                severity="warning",
                message=EMPTY_REGISTRY_WARNING,
            )
        ]

    def _duplicate_issues(
        self,
        slots: list[PlanSlot],
        location_id: str,
    ) -> list[Issue]:
        if self._registry.is_empty():
            return []
        candidates = [
            PublicationCandidate(topic=slot.topic, format=slot.formation)
            for slot in slots
            if slot.topic and slot.topic != UNAVAILABLE_NOTE
        ]
        issues: list[Issue] = []
        for match in find_duplicates(candidates, self._registry):
            issues.append(
                Issue(
                    code="duplicate_topic",
                    severity="warning",
                    message=(
                        "Повтор публикации: "
                        f"{match.reason}. Предложите другой угол или формат."
                    ),
                    fragment=match.publication.published_at,
                )
            )
        return issues

    def _common_checks(
        self,
        text: str,
        facts: Facts,
        location_id: str,
        user_request: str = "",
        *,
        names_from_declared: bool = False,
    ) -> list[Issue]:
        issues: list[Issue] = []
        issues.extend(validate_locations(text, location_id))
        issues.extend(validate_prices(text, facts.prices()))
        issues.extend(
            validate_prices_for_entities(
                text, facts.price_map(), facts.entity_names()
            )
        )
        entity_text = text
        if names_from_declared:
            # В режиме проверки названия берём только из служебного блока
            # ИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ: цитаты из таблицы — не товары.
            declared, _cleaned = extract_declared_entities(text)
            entity_text = "\n".join(f"«{name}»" for name in declared)
        issues.extend(
            validate_entities(
                entity_text,
                [*facts.entity_names(), *facts.protected_names()],
                facts.categories(),
            )
        )
        issues.extend(
            validate_text_hashtags(text, location_id, facts.hashtag_geo())
        )
        issues.extend(
            validate_no_invented_promotions(text, facts.has_no_promotions)
        )
        issues.extend(
            validate_confirmed_promotions(text, facts.promotion_names())
        )
        issues.extend(validate_no_free_services(text))
        issues.extend(validate_cta(text, facts.all_cta()))
        issues.extend(validate_visuals(text))
        issues.extend(
            validate_no_stock_claims(
                text,
                supply_confirmation_markers_for_location(location_id),
            )
        )
        issues.extend(validate_free_slots(text, user_request))
        issues.extend(
            validate_soon_services(
                text, facts.soon_services(), user_request
            )
        )
        return issues

    def _finalize(
        self,
        mode: str,
        location_id: str,
        raw: str,
        facts: Facts,
        cached: bool,
        extra_issues: tuple[Issue, ...] | list[Issue] = (),
        user_request: str = "",
    ) -> Reply:
        protected = [
            *facts.protected_names(),
            *facts.categories(),
            *GENERIC_CONTENT_WORDS,
            str(facts.profile.get("address", "")),
            str(facts.profile.get("telegram", "")),
            str(facts.profile.get("booking_url", "")),
            str(facts.profile.get("phone", "")),
        ]
        entities = replace_unknown_entities(
            raw, facts.entity_names(), facts.categories(), protected
        )
        products = sanitize_unknown_products(
            entities.text, facts.entity_names(), facts.categories()
        )
        season = sanitize_season(products.text, project_today())
        prepared_text = season.text
        serp_fixes: list[str] = []
        if location_id in ZH_LOCATIONS:
            prepared_text, serp_fixes = replace_serpukhov_place(prepared_text)
        prepared_text, cta_fixes = replace_unconfirmed_cta(
            prepared_text, facts.all_cta()
        )
        sanitized = sanitize_text(prepared_text, location_id=location_id)
        post_date = project_today()
        try:
            post_date = request_date_from_text(
                user_request, today=project_today()
            )
        except Exception:
            post_date = project_today()
        hashtag_geos = hashtag_geos_for_post(
            facts, request_text=user_request, post_date=post_date
        )
        fixed_text, hashtag_fixes = replace_unknown_hashtags(
            sanitized.text, location_id, hashtag_geos
        )
        extra_fixes: list[str] = [*serp_fixes, *cta_fixes]
        if (
            mode in {"post", "quick", "draft"}
            and "свободн" in fixed_text.lower()
            and ("окн" in fixed_text.lower() or "слот" in fixed_text.lower())
            and FREE_SLOTS_SAFE_PHRASE not in fixed_text
        ):
            fixed_text = f"{fixed_text}\n\n{FREE_SLOTS_SAFE_PHRASE}"
            extra_fixes.append(
                "добавлена безопасная формулировка «Свободные окна уточняйте "
                "у администратора»"
            )
        issues = list(extra_issues)
        issues.extend(sanitized.issues)
        issues.extend(entities.issues)
        issues.extend(products.issues)
        issues.extend(season.issues)
        issues.extend(
            self._common_checks(fixed_text, facts, location_id, user_request)
        )
        if mode in {"post", "quick", "draft", "ideas"}:
            issues.extend(
                self._supply_claim_issues(
                    location_id, facts, fixed_text, date_value=post_date
                )
            )
        if facts.is_empty():
            issues.append(
                Issue(
                    code="no_facts",
                    severity="critical",
                    message=(
                        "В базе знаний нет подтверждённых данных по локации. "
                        "Требуется уточнение."
                    ),
                )
            )
        entity_issues = [*entities.issues, *products.issues]
        unknown_name_issues = [
            issue
            for issue in [*issues, *entity_issues]
            if issue.code in {"unknown_entity", "unknown_product"}
        ]
        if mode == "ideas":
            # В режиме идей предупреждение о незнакомом названии не блокирует
            # выдачу: статус «Требует правки» ставится только за критичное.
            blocking_entity_issues = [
                issue for issue in entity_issues if issue.critical
            ]
            unknown_name_issues = [
                issue for issue in unknown_name_issues if issue.critical
            ]
        else:
            blocking_entity_issues = entity_issues
        requires_fix = (
            any(issue.critical for issue in issues)
            or bool(entities.replaced)
            or bool(blocking_entity_issues)
            or bool(products.fixes)
            or season.changed
            or bool(season.issues)
            or bool(unknown_name_issues)
        )
        status = STATUS_FIX if requires_fix else STATUS_READY
        text = fixed_text
        if mode in {"post", "quick", "draft"}:
            # Контакты — только из таблицы профиля, модель их не придумывает.
            text, contacts_added = append_contact_block(
                text, contacts_from_profile(location_id, facts.profile)
            )
            if contacts_added:
                extra_fixes.append(
                    "добавлен контактный блок из профиля локации"
                )
        if mode == "post" and status == STATUS_READY and "Готов к проверке" not in text:
            text = f"{text}\n\nСтатус: {STATUS_READY}"
        return Reply(
            mode=mode,
            location_id=location_id,
            text=text,
            status=status,
            issues=tuple(issues),
            fixes=tuple(
                [
                    *sanitized.fixes,
                    *entities.fixes,
                    *products.fixes,
                    *season.fixes,
                    *hashtag_fixes,
                    *extra_fixes,
                ]
            ),
            cached=cached,
            knowledge_version=self._knowledge_version(),
            prompt_version=self._prompt_version(),
        )


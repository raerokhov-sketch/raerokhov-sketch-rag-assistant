"""Генерация черновика поста из строки контент-плана."""

import json
import re
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta

from ..knowledge.locations import (
    ZH_LOCATIONS,
    same_location,
)
from .dates import project_today
from .contacts import (
    contacts_from_profile,
    display_phone,
    phone_key,
    strip_foreign_contacts,
)
from .drafts import POST_SOURCE_MODE_PLAN, PostDraft, save_post_draft
from .facts import Facts, collect_facts
from .json_utils import loads_lenient
from .policies import (
    DEFAULT_POLICY_DIR,
    load_content_policy,
    load_platform_rule,
    niche_for_location,
)
from .place_names import canonicalize_place_names
from .post_pipeline import build_post_draft
from .post_prompt import (
    PromptFacts,
    build_post_prompt,
    collect_prompt_facts,
    supply_note_required,
)
from . import alcohol
from .safety import remove_forbidden_sentences

LLMCallable = Callable[[str, str, float], str]

_PHONE = re.compile(r"(?<!\d)(?:\+7|8)[\d\s()\-]{9,}\d")
_HASHTAG = re.compile(r"#[^\s#]+")
_SITE = re.compile(r"(?i)\bсайт\w*")
_PRICE_SUFFIX = re.compile(
    r"(?<=\d)\s*(?:руб\.?|рублей|рубля|р\.)\s*", re.IGNORECASE
)
CTA_BANNED = (
    "ссылка в профиле",
    "по ссылке в профиле",
    "делитесь в комментариях",
    "пишите в комментариях",
)
_ADDRESS_TAG = re.compile(
    r"(?<![а-яa-z])(?:дом|д\.|улиц|ул\.)", re.IGNORECASE
)
MAX_HASHTAGS = 4
MIN_HASHTAGS = 3
NEUTRAL_ALCOHOL_TITLE = "Магазин напитков и закусок"


class PostGenerationError(RuntimeError):
    """Не удалось сгенерировать или разобрать черновик поста."""


def _extract_json(raw: str) -> dict:
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end <= start:
        raise PostGenerationError("LLM вернула ответ без JSON.")
    try:
        data = loads_lenient(raw[start : end + 1])
    except json.JSONDecodeError as exc:
        raise PostGenerationError(f"LLM вернула некорректный JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise PostGenerationError("LLM вернула JSON не объектом.")
    return data


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def _phone_display(value: str) -> str:
    """Телефон профиля для подстановки в текст: без кода страны — форматируем."""
    return display_phone(value)


def _sanitize_phone(text: str, profile_phone: str, warnings: list[str]) -> str:
    expected = phone_key(profile_phone) if profile_phone else ""
    if not _PHONE.search(text):
        return text
    display = _phone_display(profile_phone)

    def replace(match: re.Match[str]) -> str:
        actual = phone_key(match.group(0))
        if expected and actual == expected:
            return match.group(0)
        if expected:
            warnings.append(
                "Телефон в тексте не совпал с профилем: заменён на профильный."
            )
            return display
        warnings.append("Телефон в тексте удалён: в профиле нет телефона.")
        return ""

    return _PHONE.sub(replace, text)


def _sanitize_site(text: str, warnings: list[str]) -> str:
    if not _SITE.search(text):
        return text
    warnings.append("Слово «сайт» заменено на «онлайн-запись».")
    return _SITE.sub("онлайн-запись", text)


def _normalize_prices(text: str, warnings: list[str]) -> str:
    if not _PRICE_SUFFIX.search(text):
        return text
    warnings.append("Формат цен приведён к «N ₽».")
    return _PRICE_SUFFIX.sub(" ₽", text)


def _sanitize_cta(
    cta: str,
    text: str,
    allowed: tuple[str, ...],
    booking_url: str,
    warnings: list[str],
) -> tuple[str, str]:
    allowed_values = [item.strip() for item in allowed if item.strip()]
    if booking_url:
        allowed_values.append(booking_url)
    for phrase in CTA_BANNED:
        pattern = re.compile(re.escape(phrase), re.IGNORECASE)
        if pattern.search(text):
            text = pattern.sub("", text)
            warnings.append(f"Удалена запрещённая CTA-фраза «{phrase}».")
        if pattern.search(cta):
            cta = pattern.sub("", cta)
            warnings.append(f"Удалена запрещённая CTA-фраза «{phrase}».")
    cta = " ".join(cta.split())
    if cta not in allowed_values:
        replacement = allowed_values[0] if allowed_values else ""
        if replacement and cta != replacement:
            warnings.append(
                "CTA заменён на разрешённый из листа 05/booking_url."
            )
        cta = replacement
    if cta and cta.lower() not in " ".join(text.split()).lower():
        text = f"{text.rstrip()}\n\n{cta}".strip()
    if cta:
        pattern = re.compile(re.escape(cta), re.IGNORECASE)
        occurrences = list(pattern.finditer(text))
        if len(occurrences) > 1:
            for match in reversed(occurrences[1:]):
                text = (text[: match.start()] + text[match.end() :]).strip()
            text = re.sub(r"\n{3,}", "\n\n", text)
            warnings.append("Повтор CTA удалён: CTA остаётся один раз.")
    return cta, text


def _ensure_disclaimers(
    text: str,
    required: tuple[str, ...],
    warnings: list[str],
) -> str:
    """Каждый дисклеймер — отдельной строкой в конце текста, один раз."""
    lines = text.strip().splitlines()
    for disclaimer in required:
        disclaimer = str(disclaimer or "").strip()
        if not disclaimer:
            continue
        if any(line.strip() == disclaimer for line in lines):
            continue
        pattern = re.compile(rf"(?<!\w){re.escape(disclaimer)}(?!\w)")
        if pattern.search("\n".join(lines)):
            lines = [
                " ".join(pattern.sub(" ", line).split()).rstrip(" ,;:—-")
                for line in lines
            ]
            warnings.append(f"Дисклеймер «{disclaimer}» вынесен отдельной строкой.")
        else:
            warnings.append(f"Добавлен обязательный дисклеймер «{disclaimer}».")
        lines.extend(["", disclaimer])
    return "\n".join(lines).strip()


def _normalize_tag(value: str) -> str:
    return value.strip().lower().replace("ё", "е")


def _append_alcohol_note(warnings: list[str]) -> None:
    if alcohol.ALCOHOL_REMOVED_NOTE not in warnings:
        warnings.append(alcohol.ALCOHOL_REMOVED_NOTE)


def _normalize_hashtags(
    raw: str,
    allowed: tuple[str, ...],
    warnings: list[str],
    *,
    text: str = "",
) -> str:
    allowed_map = {
        _normalize_tag(tag): tag.strip()
        for tag in allowed
        if tag.strip()
    }
    result: list[str] = []
    dropped: list[str] = []
    address_dropped: list[str] = []
    alcohol_dropped: list[str] = []
    mode = alcohol.policy_mode()
    for tag in _HASHTAG.findall(raw or ""):
        key = _normalize_tag(tag)
        if _ADDRESS_TAG.search(key):
            address_dropped.append(tag)
            continue
        canonical = allowed_map.get(key)
        if canonical is None:
            dropped.append(tag)
            continue
        if not alcohol.hashtag_allowed(canonical, text, mode):
            alcohol_dropped.append(tag)
            continue
        if canonical not in result:
            result.append(canonical)
    if address_dropped:
        warnings.append(
            "Удалены адресные хештеги: " + ", ".join(address_dropped)
        )
    if alcohol_dropped:
        warnings.append(
            "Удалены алкогольные хештеги: " + ", ".join(alcohol_dropped)
        )
        _append_alcohol_note(warnings)
    if dropped:
        warnings.append(
            "Удалены хештеги вне разрешённого списка: " + ", ".join(dropped)
        )
    if len(result) > MAX_HASHTAGS:
        warnings.append(
            f"Оставлено {MAX_HASHTAGS} хештегов из {len(result)}."
        )
        result = result[:MAX_HASHTAGS]
    if len(result) < MIN_HASHTAGS:
        warnings.append(
            f"Хештегов меньше {MIN_HASHTAGS}: {len(result)}."
        )
    return " ".join(result)


def _notes(
    raw_notes: object,
    prompt_facts: PromptFacts,
    warnings: list[str],
) -> str:
    parts: list[str] = []
    if str(raw_notes or "").strip():
        parts.append(str(raw_notes).strip())
    parts.extend(f"! {warning}" for warning in prompt_facts.warnings)
    parts.extend(f"! {warning}" for warning in warnings)
    return "\n".join(dict.fromkeys(parts))


def _text_is_coherent(text: str) -> bool:
    """Текст после удаления предложений остался связным (не пустой обрывок)."""
    words = re.findall(r"[A-Za-zА-Яа-яЁё]{2,}", str(text or ""))
    return len(words) >= 2 and sum(len(word) for word in words) >= 10


def _process_fields(
    data: dict,
    facts: Facts,
    prompt_facts: PromptFacts,
    *,
    location_id: str,
    required_disclaimers: tuple[str, ...],
    warnings: list[str],
) -> tuple[str, str, str, str, str, str]:
    title = str(data.get("title", "")).strip()
    text = str(data.get("text", "")).strip()
    if not title or not text:
        raise PostGenerationError("LLM не вернула title или text.")
    mode = alcohol.policy_mode()
    known_names = (
        alcohol.known_alcohol_names(facts.products)
        if mode in (alcohol.MODE_SOFT, alcohol.MODE_BLOCK)
        else ()
    )
    if mode in (alcohol.MODE_SOFT, alcohol.MODE_BLOCK):
        cleaned_title, title_alcohol_removed = alcohol.clean_text(
            title, mode, known_names
        )
        if title_alcohol_removed:
            _append_alcohol_note(warnings)
        title = cleaned_title or NEUTRAL_ALCOHOL_TITLE
    title, title_place_fixes = canonicalize_place_names(title, location_id)
    warnings.extend(title_place_fixes)
    text = _normalize_prices(text, warnings)
    profile_phone = str(facts.profile.get("phone", "")).strip()
    text = _sanitize_phone(text, profile_phone, warnings)
    text = _sanitize_site(text, warnings)
    cleaned_text, forbidden_fixes = remove_forbidden_sentences(
        text, location_id=location_id, alcohol_names=known_names
    )
    if forbidden_fixes:
        text = cleaned_text
        warnings.extend(forbidden_fixes)
        recheck_text, recheck_fixes = remove_forbidden_sentences(
            text, location_id=location_id, alcohol_names=known_names
        )
        if recheck_fixes:
            raise PostGenerationError(
                "Запрещённые формулировки остались после удаления: "
                + "; ".join(recheck_fixes)
            )
        text = recheck_text
        if not _text_is_coherent(text):
            raise PostGenerationError(
                "Текст потерял связность после удаления запрещённых формулировок."
            )
    cta, text = _sanitize_cta(
        str(data.get("cta", "")).strip(),
        text,
        prompt_facts.cta,
        str(facts.profile.get("booking_url", "")).strip(),
        warnings,
    )
    if mode in (alcohol.MODE_SOFT, alcohol.MODE_BLOCK):
        cleaned_cta, cta_alcohol_removed = alcohol.clean_text(
            cta, mode, known_names
        )
        if cta_alcohol_removed:
            _append_alcohol_note(warnings)
        cta = cleaned_cta or facts.neutral_cta
    disclaimers = list(required_disclaimers)
    if location_id in ZH_LOCATIONS and "18+" not in disclaimers:
        disclaimers.append("18+")
    text = _ensure_disclaimers(text, tuple(disclaimers), warnings)
    text, text_place_fixes = canonicalize_place_names(text, location_id)
    warnings.extend(text_place_fixes)
    text, contact_fixes = strip_foreign_contacts(
        text, contacts_from_profile(location_id, facts.profile)
    )
    warnings.extend(contact_fixes)
    cta, cta_place_fixes = canonicalize_place_names(cta, location_id)
    warnings.extend(cta_place_fixes)
    hashtags = _normalize_hashtags(
        str(data.get("hashtags", "")),
        prompt_facts.hashtags,
        warnings,
        text=text,
    )
    visual = str(data.get("visual_description", "")).strip()
    if mode in (alcohol.MODE_SOFT, alcohol.MODE_BLOCK):
        cleaned_visual, visual_alcohol_removed = alcohol.clean_text(
            visual, mode, known_names
        )
        if visual_alcohol_removed:
            _append_alcohol_note(warnings)
        visual = cleaned_visual
    notes = _notes(data.get("notes", ""), prompt_facts, warnings)
    return title, text, hashtags, cta, visual, notes


def _default_llm(system: str, user: str, temperature: float) -> str:
    from ..config import CHAT_MODEL, create_openai_client

    response = create_openai_client().chat.completions.create(
        model=CHAT_MODEL,
        temperature=temperature,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    if not response.choices:
        raise PostGenerationError("Chat API вернул ответ без вариантов.")
    content = response.choices[0].message.content
    if not isinstance(content, str) or not content.strip():
        raise PostGenerationError("Chat API вернул пустой ответ.")
    return content.strip()


def _parse_publication_date(value: object) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    try:
        return datetime.strptime(text, "%d.%m.%Y").date()
    except ValueError:
        return None


def load_recent_publications(
    writer,
    location_id: str,
    *,
    days: int = 30,
    today: date | None = None,
) -> list[dict[str, str]]:
    """Читает последние публикации локации из листа 11 через SheetsWriter."""
    cutoff = (today or project_today()) - timedelta(days=max(0, days))
    recent: list[dict[str, str]] = []
    for row in writer.read_publications():
        if not same_location(row.get("location_id"), location_id):
            continue
        publication_date = _parse_publication_date(
            row.get("published_at") or row.get("date")
        )
        if publication_date is not None and publication_date < cutoff:
            continue
        recent.append(dict(row))
    return recent


def generate_post(
    plan_row: dict[str, str],
    *,
    platform: str = "Telegram",
    facts: Facts | None = None,
    llm: LLMCallable | None = None,
    today: date | None = None,
    policy=None,
    style_examples: str = "",
    style_warnings: tuple[str, ...] = (),
    recent_publications: Sequence[dict[str, str]] = (),
    catalog_miss: bool = False,
    require_supply_note: bool | None = None,
    extra_warnings: tuple[str, ...] = (),
    source_mode: str = POST_SOURCE_MODE_PLAN,
    allow_approved_date: bool = False,
) -> PostDraft:
    """Генерирует PostDraft по строке листа 12; Sheets не пишет.

    ``allow_approved_date`` разрешает второй черновик на дату, строка которой
    уже утверждена: строка плана и старая публикация не меняются.
    """
    status = str(plan_row.get("status", "")).strip().lower()
    if status != "draft" and not allow_approved_date:
        raise PostGenerationError(
            f"План {plan_row.get('plan_id', '')} не в статусе draft."
        )
    location_id = str(plan_row.get("location_id", "")).strip()
    topic = str(plan_row.get("topic", "")).strip()
    if not location_id or not topic:
        raise PostGenerationError("В строке плана нет location_id или topic.")
    try:
        post_date = date.fromisoformat(str(plan_row.get("date", "")).strip())
    except ValueError as exc:
        raise PostGenerationError("В строке плана некорректная дата.") from exc

    policy = policy or load_content_policy(
        niche_for_location(location_id, policy_dir=DEFAULT_POLICY_DIR),
        policy_dir=DEFAULT_POLICY_DIR,
    )
    rule = load_platform_rule(policy, platform)
    min_chars = rule.min_chars
    required_disclaimers = tuple(policy.required_disclaimers)

    facts = facts or collect_facts(
        location_id,
        platform=platform,
        today=post_date,
    )
    if require_supply_note is None:
        require_supply_note = supply_note_required(
            plan_row, facts, policy.supply_note_triggers
        )
    prompt_facts = collect_prompt_facts(
        plan_row,
        facts,
        platform=platform,
        today=post_date,
        templates=style_examples,
        catalog_miss=catalog_miss,
        require_supply_note=require_supply_note,
    )
    system, user = build_post_prompt(
        plan_row,
        facts,
        platform=platform,
        today=post_date,
        templates=style_examples,
        min_chars=min_chars,
        required_disclaimers=required_disclaimers,
        recent_publications=tuple(recent_publications),
        catalog_miss=catalog_miss,
        require_supply_note=require_supply_note,
        supply_markers=policy.supply_confirmation_markers,
    )
    call = llm or _default_llm
    try:
        raw = call(system, user, 0.7)
    except PostGenerationError:
        raise
    except Exception as exc:
        raise PostGenerationError(f"LLM недоступна: {exc}") from exc

    warnings: list[str] = [*style_warnings, *extra_warnings]
    data = _extract_json(raw)
    title, text, hashtags, cta, visual, _notes_value = _process_fields(
        data,
        facts,
        prompt_facts,
        location_id=location_id,
        required_disclaimers=required_disclaimers,
        warnings=warnings,
    )

    if len(text.strip()) < min_chars:
        retry_user = (
            user
            + f"\n\nТекст короче {min_chars} символов. Допиши текст, "
            "используя только подтверждённые факты: товар/услугу, цену, "
            "адрес, часы. Не придумывай новых фактов."
        )
        try:
            retry_raw = call(system, retry_user, 0.7)
            data = _extract_json(retry_raw)
            title, text, hashtags, cta, visual, _notes_value = _process_fields(
                data,
                facts,
                prompt_facts,
                location_id=location_id,
                required_disclaimers=required_disclaimers,
                warnings=warnings,
            )
        except PostGenerationError:
            raise
        except Exception as exc:
            warnings.append(f"Повторная генерация не удалась: {exc}")
        if len(text.strip()) < min_chars:
            warnings.append(
                f"Текст остался короче {min_chars} символов: "
                "требуется ручная доработка."
            )

    notes = _notes(data.get("notes", ""), prompt_facts, warnings)
    draft = build_post_draft(
        plan_row,
        platform=platform,
        title=title,
        text=text,
        hashtags=hashtags,
        cta=cta,
        visual_description=visual,
        notes=notes,
        source_mode=source_mode,
    )
    save_post_draft(draft)
    return draft

"""Сборка запросов для шести режимов контент-ассистента."""

from collections.abc import Sequence

from .facts import Facts
from .post_prompt import PROMO_NO_PRODUCTS_RULE, PROMO_VERBATIM_RULE
from .validators import FORMATION_POST, PlanSlot

COMMON_RULES = """\
Правила:
- Используй только факты из блока «Данные локации».
- Не придумывай цены, наличие, акции, скидки, специальные предложения, бесплатные
  услуги, товары, отзывы, мастеров, свободные слоты.
- Не смешивай локации в одной публикации.
- Не используй поле «Когда и с чем лучше употреблять» в публичном тексте.
- Соблюдай сезон и дату из блока «Данные локации»: не переноси контент в другое
  время года.
- CTA бери только из списка «Разрешённые CTA».
- Хештеги бери только из списка «Разрешённые хештеги».
- В конце ответа добавь строку «ИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ: <название>|<название>»
  с точными названиями услуг и товаров из базы знаний (без выдуманных).
- Если данных не хватает, напиши «Требуется уточнение» и укажи, что именно нужно уточнить.
- Ничего не публикуй самостоятельно.
"""


def _facts_block(facts: Facts, promotions_block: str | None = None) -> str:
    if promotions_block is None:
        return f"Данные локации:\n{facts.context()}\n"
    context = facts.context(include_promotions=False)
    block = f"Данные локации:\n{context}\n"
    if promotions_block:
        block += (
            "\nДействующие акции (подтверждены в базе):\n"
            f"{promotions_block}\n"
        )
    return block


def _promo_rules(promo_intent: bool) -> str:
    if not promo_intent:
        return ""
    return f"{PROMO_VERBATIM_RULE}\n{PROMO_NO_PRODUCTS_RULE}\n"


PREVIOUS_TOPICS_LIMIT = 10
PREVIOUS_TOPIC_CHARS_LIMIT = 120
PREVIOUS_BLOCK_CHARS_LIMIT = 1200


def _previous_block(previous_topics: Sequence[str]) -> str:
    """Блок «не повторять темы прошлого плана» с ограничением размера.

    Маркер «…и ещё N» добавляется всегда, когда хотя бы одна тема отброшена —
    по лимиту количества или по лимиту символов; N — число отброшенных тем.
    Бюджет символов резервируется под маркер, поэтому обрезка его не съедает.
    """
    header = (
        "Предыдущий вариант плана для этой локации и периода — не повторяй "
        "темы, заголовки и идеи, предложи другие углы:"
    )
    topics = [
        " ".join(str(raw or "").split())[:PREVIOUS_TOPIC_CHARS_LIMIT]
        for raw in previous_topics
    ]
    topics = [topic for topic in topics if topic]
    if not topics:
        return ""
    total = len(topics)
    used = len(header) + 1
    shown: list[str] = []
    for topic in topics:
        if len(shown) >= PREVIOUS_TOPICS_LIMIT:
            break
        omitted = total - len(shown) - 1
        marker = len(f"…и ещё {omitted}") + 1 if omitted > 0 else 0
        line = len(topic) + 3
        if used + line + marker > PREVIOUS_BLOCK_CHARS_LIMIT:
            break
        shown.append(topic)
        used += line
    if not shown:
        return ""
    lines = [header]
    lines.extend(f"- {topic}" for topic in shown)
    omitted = total - len(shown)
    if omitted:
        lines.append(f"…и ещё {omitted}")
    return "\n".join(lines) + "\n"


def plan_request(
    facts: Facts,
    slots: list[PlanSlot],
    start,
    days: int,
    excluded_topics: list[str] | None = None,
    previous_topics: Sequence[str] = (),
    extra_instruction: str = "",
) -> str:
    """Запрос на контент-план: каркас строит код, модель заполняет темы."""
    rows = "\n".join(
        f"{index + 1}. {slot.date.isoformat()} · {slot.weekday} · {slot.formation}"
        for index, slot in enumerate(slots)
    )
    excluded_block = (
        "Не повторяй темы, опубликованные за последние 30 дней: "
        + "; ".join(excluded_topics)
        + ". Предложи другой угол, формат или аудиторию.\n"
        if excluded_topics
        else ""
    )
    instruction = " ".join(str(extra_instruction or "").split())
    instruction_block = (
        "Пожелание владельца (учти при заполнении плана): "
        f"{instruction}\n\n"
        if instruction
        else ""
    )
    return (
        f"Режим: контент-план для «{facts.label}» с {start.isoformat()} на {days} дн.\n"
        f"Каркас плана составлен по правилам частоты ({len(slots)} публикаций):\n{rows}\n\n"
        f"{excluded_block}"
        f"{instruction_block}"
        f"{_previous_block(previous_topics)}"
        f"{_facts_block(facts)}"
        f"{COMMON_RULES}\n"
        f"Заполни каждую строку каркаса по порядку.\n"
        f"Ответ верни строго в формате JSON без markdown и пояснений:\n"
        '{"rows": [{"topic": "...", "idea": "...", "cta": "..."}], '
        '"ideas": ["...", "...", "...", "..."], '
        '"checklist": ["...", "..."]}\n'
        f"В rows должно быть ровно {len(slots)} элементов — по одному на строку каркаса.\n"
        "В ideas — 4–5 самых сильных предложений постов, в checklist — 2–4 пункта проверки."
    )


def ideas_request(
    facts: Facts,
    source_plan: str | None = None,
    goal: str | None = None,
    *,
    promotions_block: str = "",
    promo_intent: bool = False,
) -> str:
    plan_block = (
        f"Готовый план, по которому нужно работать:\n{source_plan}\n\n"
        if source_plan
        else "Готового плана нет: опирайся на темы и рубрики из базы знаний.\n"
    )
    goal_block = f"Бизнес-задача: {goal}\n" if goal else ""
    return (
        f"Режим: идеи постов для «{facts.label}».\n"
        f"{plan_block}{goal_block}"
        f"{_facts_block(facts, promotions_block)}"
        f"{COMMON_RULES}\n"
        f"{_promo_rules(promo_intent)}"
        "Дай 4–5 разных предложений постов. Для каждого: тема, формат, идея, "
        "визуал, CTA. Не пересоздавай план."
    )


def quick_request(
    facts: Facts,
    request: str,
    *,
    promotions_block: str | None = None,
    promo_intent: bool = False,
) -> str:
    return (
        f"Режим: быстрый запрос для «{facts.label}».\n"
        f"Запрос владельца: {request}\n\n"
        f"{_facts_block(facts, promotions_block)}"
        f"{COMMON_RULES}\n"
        f"{_promo_rules(promo_intent)}"
        "Дай 4–5 разных предложений постов под эту задачу: тема, формат, идея, "
        "визуал, CTA. В конце отдельной строкой спроси: "
        "«Какие макеты или фотографии будем использовать: предоставите материалы, "
        "выберем из медиабанка или подготовить визуал для самостоятельного создания?»"
    )


def draft_request(
    facts: Facts,
    idea: str,
    count: int,
    *,
    promotions_block: str = "",
    promo_intent: bool = False,
) -> str:
    return (
        f"Режим: черновик поста для «{facts.label}».\n"
        f"Идея: {idea}\n"
        f"Подготовь {count} вариантов черновика.\n\n"
        f"{_facts_block(facts, promotions_block)}"
        f"{COMMON_RULES}\n"
        f"{_promo_rules(promo_intent)}"
        "Для каждого варианта: заголовок, текст 400–800 знаков, CTA, 5–8 хештегов "
        "только из разрешённого списка. Нумеруй варианты."
    )


def check_request(facts: Facts, text: str, platform: str) -> str:
    return (
        f"Режим: проверка текста для «{facts.label}» ({platform}).\n"
        f"Текст на проверку:\n{text}\n\n"
        f"{_facts_block(facts)}"
        f"{COMMON_RULES}\n"
        "Проверь: запрещённые слова, обещания результата, медицинские формулировки, "
        "контакты, CTA, локацию, цены, наличие, акции, свободные слоты, "
        "возрастные ограничения, дисклеймеры.\n"
        "Выведи таблицу: Проблема | Фрагмент | Как исправить | Критичность."
    )


def post_request(
    facts: Facts,
    text: str,
    platform: str,
    visual_description: str,
) -> str:
    visual = (
        f"Визуал: {visual_description}\n"
        if visual_description
        else "Визуал: не предоставлен, опиши требуемый визуал словами.\n"
    )
    return (
        f"Режим: готовый пост для «{facts.label}» ({platform}).\n"
        f"Основа поста:\n{text}\n\n"
        f"{visual}"
        f"{_facts_block(facts)}"
        f"{COMMON_RULES}\n"
        "Собери публикацию: заголовок, текст, CTA, 5–8 хештегов только из "
        "разрешённого списка, описание визуала и рекомендации по публикации "
        "(день, время, что проверить). В конце укажи: «Статус: Готов к проверке»."
    )


__all__ = [
    "COMMON_RULES",
    "check_request",
    "draft_request",
    "ideas_request",
    "plan_request",
    "post_request",
    "quick_request",
    "FORMATION_POST",
]

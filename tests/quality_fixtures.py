"""Общие фикстуры тестов Content Quality Gate (не тестовый модуль)."""

from datetime import date

from rag_assistant.content.drafts import ContentPlanDraft, PostDraft
from rag_assistant.content.facts import Facts

TODAY = date(2026, 12, 1)

TK_TEXT = (
    "Зимой волосы требуют бережного внимания. Мастер подберёт подходящий "
    "вариант и ответит на вопросы. В салоне помогут выбрать формат визита "
    "и подскажут, что подготовить заранее. Запишитесь через онлайн-запись "
    "салона."
)
ZH_TEXT = (
    "В нашем ассортименте есть IPA Starovar по цене 350 ₽. Это разливное "
    "пиво с ярким вкусом и понятным характером. Приезжайте в магазин рядом "
    "с Серпуховом, за рекой: работаем с 10:00 до 20:00. Наличие уточняйте "
    "перед поездкой. 18+"
)


def plan_tk() -> ContentPlanDraft:
    return ContentPlanDraft(
        location_id="TK",
        period_start="2026-12-07",
        period_end="2026-12-13",
        date="2026-12-08",
        day_of_week="Вторник",
        format="Пост",
        topic="Зимний уход за волосами",
        idea="Советы мастера и запись",
    )


def plan_zh() -> ContentPlanDraft:
    return ContentPlanDraft(
        location_id="ZH_L",
        period_start="2026-12-07",
        period_end="2026-12-13",
        date="2026-12-08",
        day_of_week="Вторник",
        format="Пост",
        topic="IPA к выходным",
        idea="Разливной ассортимент",
    )


PLAN_TK = plan_tk()
PLAN_ZH = plan_zh()


def facts_tk() -> Facts:
    return Facts(
        location_id="TK",
        profile={
            "location_id": "TK",
            "entity_name": "Точка Красоты",
            "address": "Москва, ул. Менжинского, 27",
            "hours": "10:00–22:00",
            "phone": "+7 (985) 333-08-69",
            "telegram": "@tochkamenzhinskogo",
            "booking_url": "https://n1411846.yclients.ru",
        },
        services=(
            {
                "entity_name": "Женская стрижка",
                "price_value": 950,
                "price_senior": 1050,
                "category": "Парикмахерский",
                "subcategory": "Стрижки и укладки",
            },
            {
                "entity_name": "Уход за волосами",
                "price_value": 1200,
                "category": "Парикмахерский",
                "subcategory": "Уходы",
            },
        ),
        products=(),
        promotions=(
            {
                "entity_name": "Первый визит",
                "promo_available": True,
                "valid_until": "31.12.2027",
            },
        ),
        topics=({"entity_id": "TK-01", "entity_name": "Первый визит в салон"},),
        cta=("Запишитесь через онлайн-запись салона.",),
        hashtags=(
            ("#БьютиМенжинского", "TK"),
            ("#УходЗаВолосами", ""),
            ("#Москва", "TK"),
        ),
        season_note="Дата: 01.12.2026, сезон: зима.",
    )


def facts_zh() -> Facts:
    return Facts(
        location_id="ZH_L",
        profile={
            "location_id": "ZH_L",
            "entity_name": "Жидкий хлеб — Лукьяново",
            "address": "рядом с Серпуховом, за рекой",
            "hours": "10:00–20:00",
            "phone": "+7 (900) 000-00-00",
            "telegram": "@zhidkiy_hleb",
            "booking_url": "",
        },
        services=(),
        products=(
            {
                "entity_name": "IPA Starovar",
                "price_value": 350,
                "unit": "л.",
                "category": "розлив",
            },
        ),
        promotions=(
            {
                "entity_name": "Летняя акция",
                "promo_available": False,
                "valid_until": "31.08.2026",
            },
        ),
        topics=({"entity_id": "ZH-01", "entity_name": "Ассортимент"},),
        cta=("Наличие уточняйте перед поездкой.",),
        hashtags=(
            ("#РазливноеЛукьяново", "ZH_L"),
            ("#Крафт", ""),
            ("#РядомСерпуховом", "ZH_REGION"),
        ),
        season_note="Дата: 01.12.2026, сезон: зима.",
    )


def valid_post_tk(**overrides: str) -> PostDraft:
    values = {
        "plan_id": PLAN_TK.plan_id,
        "date": "2026-12-08",
        "location_id": "TK",
        "platform": "Telegram",
        "format": "Пост",
        "topic": "Зимний уход за волосами",
        "title": "Зимний уход за волосами",
        "text": TK_TEXT,
        "hashtags": "#БьютиМенжинского #УходЗаВолосами #Москва",
        "cta": "Запишитесь через онлайн-запись салона.",
        "visual_description": "Нейтральный фон, мастер за работой.",
    }
    values.update(overrides)
    return PostDraft(**values)


def valid_post_zh(**overrides: str) -> PostDraft:
    values = {
        "plan_id": PLAN_ZH.plan_id,
        "date": "2026-12-08",
        "location_id": "ZH_L",
        "platform": "Telegram",
        "format": "Пост",
        "topic": "IPA к выходным",
        "title": "IPA к выходным",
        "text": ZH_TEXT,
        "hashtags": "#РазливноеЛукьяново #Крафт #РядомСерпуховом",
        "cta": "Наличие уточняйте перед поездкой.",
        "visual_description": "Бутылка на нейтральном фоне.",
    }
    values.update(overrides)
    return PostDraft(**values)


def plan_row(plan: ContentPlanDraft) -> dict[str, str]:
    return {
        "plan_id": plan.plan_id,
        "location_id": plan.location_id,
        "period_start": plan.period_start,
        "period_end": plan.period_end,
        "date": plan.date,
        "day_of_week": plan.day_of_week,
        "format": plan.format,
        "topic": plan.topic,
        "idea": plan.idea,
        "free_slots": "",
        "status": "draft",
        "publication_id": "",
        "notes": "",
    }


def good_judge(system: str, user: str, temperature: float) -> str:
    return '{"score": 90, "reasons": ["Тон спокойный"]}'


def strict_judge(system: str, user: str, temperature: float) -> str:
    return '{"score": 0, "reasons": ["Слишком общий текст"]}'


def failing_judge(system: str, user: str, temperature: float) -> str:
    raise RuntimeError("judge unavailable")

import json
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

from rag_assistant.cache import SQLiteAnswerCache
from rag_assistant.content import assistant as assistant_module
from rag_assistant.content import facts as facts_module
from rag_assistant.content.assistant import (
    STATUS_FIX,
    STATUS_READY,
    ContentAssistant,
)
from rag_assistant.content.duplicates import EMPTY_REGISTRY_WARNING
from rag_assistant.content.entities import ENTITY_LINE_MARKER
from rag_assistant.content.facts import Coverage, collect_facts
from rag_assistant.content.registry import ContentRegistry, Publication
from rag_assistant.knowledge.locations import LOCATION_TK, LOCATION_ZH_L
from rag_assistant.knowledge.search import KnowledgeHit

SYSTEM_PROMPT = "Ты контент-ассистент. Работай только по базе знаний."


def _hit(metadata: dict) -> KnowledgeHit:
    return KnowledgeHit(text="текст", distance=0.1, metadata=metadata)


PROFILE_TK = {
    "sheet_key": "profile",
    "location_id": LOCATION_TK,
    "entity_name": "Точка Красоты",
    "address": "Москва, ул. Менжинского, 27",
    "hours": "10:00–22:00",
    "phone": "+7(985) 333-08-69",
    "telegram": "@tochkamenzhinskogo",
    "booking_url": "https://n1411846.yclients.ru",
}
SERVICE = {
    "sheet_key": "price",
    "location_id": LOCATION_TK,
    "entity_name": "Женская стрижка (длина до 25 см)",
    "price_value": 950,
    "price_senior": 1050,
    "service_status": "Активна",
    "category": "Стрижки и укладки",
    "subcategory": "Стрижки и укладки",
}
PROMO = {
    "sheet_key": "promotions",
    "location_id": LOCATION_TK,
    "entity_name": "Первый визит",
    "promo_available": True,
    "valid_until": "2027-12-31",
}
TOPIC = {
    "sheet_key": "topics",
    "location_id": LOCATION_TK,
    "entity_id": "TK-01",
    "entity_name": "Первый визит в салон",
    "category": "Знакомство",
}
CTA = {
    "sheet_key": "cta",
    "location_id": LOCATION_TK,
    "entity_name": "Запишитесь в Telegram",
}
HASHTAG = {
    "sheet_key": "hashtags",
    "entity_name": "#БьютиМенжинского",
    "geo_hint": LOCATION_TK,
    "platform": "Telegram",
    "niche": "Салон красоты",
}


def _fake_find_by_metadata(*, sheet_key=None, top_k=20, collection=None, **filters):
    mapping = {
        "profile": PROFILE_TK,
        "price": SERVICE,
        "promotions": PROMO,
        "topics": TOPIC,
        "cta": CTA,
        "hashtags": HASHTAG,
        "products": None,
    }
    item = mapping.get(sheet_key)
    return [] if item is None else [_hit(dict(item))]


class _FakeChat:
    def __init__(self, post_text: str | None = None) -> None:
        self.calls = 0
        self.prompts: list[str] = []
        self._post_text = post_text or (
            "Свежий пост. Запишитесь в Telegram. #БьютиМенжинского"
        )

    def __call__(self, system: str, request: str, temperature: float) -> str:
        self.calls += 1
        self.prompts.append(request)
        if "Режим: контент-план" in request:
            count = int(re.search(r"\((\d+) публикац", request).group(1))
            payload = {
                "rows": [
                    {
                        "topic": f"Тема {index + 1}",
                        "idea": f"Идея {index + 1}",
                        "cta": "Запишитесь",
                    }
                    for index in range(count)
                ],
                "ideas": [f"Сильная идея {index + 1}" for index in range(5)],
                "checklist": ["Уточнить свободные слоты"],
            }
            return json.dumps(payload, ensure_ascii=False)
        if "Режим: быстрый запрос" in request:
            return (
                "1. Уход за волосами. Гарантируем результат за один визит.\n"
                "2. Стрижка 950 ₽ — запись в Telegram."
            )
        if "Режим: готовый пост" in request:
            return self._post_text
        return "Черновик поста. Запишитесь в Telegram. #БьютиМенжинского"


class ContentModesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self._original_find = facts_module.find_by_metadata
        facts_module.find_by_metadata = _fake_find_by_metadata
        self._original_coverage = assistant_module.assess_request_coverage
        assistant_module.assess_request_coverage = (
            lambda request, location_id, **kwargs: Coverage(
                covered=True, best_entity="Женская стрижка", distance=0.4
            )
        )
        self.chat = _FakeChat()
        self.registry = ContentRegistry(
            Path(self._temporary.name) / "registry.sqlite3"
        )
        self.assistant = ContentAssistant(
            cache=SQLiteAnswerCache(Path(self._temporary.name) / "cache.sqlite3"),
            chat=self.chat,
            system_prompt=SYSTEM_PROMPT,
            registry=self.registry,
        )

    def tearDown(self) -> None:
        facts_module.find_by_metadata = self._original_find
        assistant_module.assess_request_coverage = self._original_coverage
        self._temporary.cleanup()

    def test_plan_has_one_row_per_slot(self) -> None:
        reply = self.assistant.plan(LOCATION_TK, date(2026, 11, 30), 7)

        content_block, free_block = reply.text.split("Свободные окошки", 1)
        content_rows = [
            line
            for line in content_block.splitlines()
            if line.startswith("| ") and "---" not in line
        ]
        free_rows = [
            line
            for line in free_block.splitlines()
            if line.startswith("| ") and "---" not in line
        ]
        self.assertEqual(len(content_rows), 8)
        self.assertEqual(len(free_rows), 8)
        self.assertEqual(reply.status, STATUS_READY)
        self.assertIn("Сильные идеи:", reply.text)

    def test_quick_removes_forbidden_promise(self) -> None:
        reply = self.assistant.quick(LOCATION_TK, "Нужны посты про уход за волосами")

        self.assertNotIn("Гарантируем результат", reply.text)
        self.assertTrue(any("удалено предложение" in fix for fix in reply.fixes))
        self.assertEqual(reply.status, STATUS_READY)

    def test_check_flags_invented_price(self) -> None:
        reply = self.assistant.check(
            LOCATION_TK, "Стрижка всего 12345 ₽, приходите."
        )

        self.assertEqual(reply.status, STATUS_FIX)
        self.assertIn("invented_price", {issue.code for issue in reply.issues})

    def test_post_marks_ready_for_review(self) -> None:
        reply = self.assistant.post(LOCATION_TK, "Стрижка 950 ₽", "фото работы")

        self.assertIn("Готов к проверке", reply.text)
        self.assertEqual(reply.status, STATUS_READY)

    def test_post_oneline_cta_and_hashtags_is_not_blocked(self) -> None:
        chat = _FakeChat(
            post_text=(
                "**Текст:** Стрижка 950 ₽. "
                "**CTA:** Наличие уточняйте перед поездкой. "
                "**Хештеги:** #БьютиМенжинского"
            )
        )
        assistant = ContentAssistant(
            cache=SQLiteAnswerCache(
                Path(self._temporary.name) / "oneline_cache.sqlite3"
            ),
            chat=chat,
            system_prompt=SYSTEM_PROMPT,
            registry=self.registry,
        )

        reply = assistant.post(LOCATION_TK, "Стрижка 950 ₽", "нейтральный фон")

        self.assertNotIn("cta_not_allowed", {issue.code for issue in reply.issues})
        self.assertEqual(reply.status, STATUS_READY)

    def test_hashtags_filtered_by_policy_niche(self) -> None:
        def fake_find_by_metadata(**kwargs):
            if kwargs.get("sheet_key") != "hashtags":
                return []
            return [
                _hit(
                    {
                        "sheet_key": "hashtags",
                        "entity_name": "#БьютиСоветы",
                        "geo_hint": "",
                        "platform": "Telegram",
                        "niche": "Салон красоты",
                    }
                ),
                _hit(
                    {
                        "sheet_key": "hashtags",
                        "entity_name": "#Крафт",
                        "geo_hint": "",
                        "platform": "Telegram",
                        "niche": "Магазин разливных напитков",
                    }
                ),
            ]

        facts_module.find_by_metadata = fake_find_by_metadata

        drinks = collect_facts(LOCATION_ZH_L, platform="Telegram")
        salon = collect_facts(LOCATION_TK, platform="Telegram")

        self.assertEqual([tag for tag, _geo in drinks.hashtags], ["#Крафт"])
        self.assertEqual([tag for tag, _geo in salon.hashtags], ["#БьютиСоветы"])

    def test_second_call_uses_cache(self) -> None:
        self.assistant.quick(LOCATION_TK, "Идеи про уход")
        calls_after_first = self.chat.calls

        reply = self.assistant.quick(LOCATION_TK, "Идеи про уход")

        self.assertEqual(self.chat.calls, calls_after_first)
        self.assertTrue(reply.cached)

    def test_empty_facts_block_generation(self) -> None:
        facts_module.find_by_metadata = lambda **kwargs: []
        reply = self.assistant.quick(LOCATION_ZH_L, "Идеи для магазина")

        self.assertEqual(reply.status, STATUS_FIX)
        self.assertIn("no_facts", {issue.code for issue in reply.issues})

    def test_unknown_product_requests_clarification(self) -> None:
        assistant_module.assess_request_coverage = (
            lambda request, location_id, **kwargs: Coverage(
                covered=False, best_entity="Раки живые крупные", distance=0.7
            )
        )

        reply = self.assistant.quick(LOCATION_ZH_L, "Нужны посты по креветкам")

        self.assertEqual(reply.status, STATUS_FIX)
        self.assertIn("Требуется уточнение", reply.text)
        self.assertEqual(self.chat.calls, 0)

    def test_invented_product_is_replaced(self) -> None:
        chat = _FakeChat(
            post_text=(
                "Попробуйте нашу сельдь по-датски — отличная закуска.\n"
                "Запишитесь в Telegram.\n"
                f"{ENTITY_LINE_MARKER} Сельдь по-датски"
            )
        )
        assistant = ContentAssistant(
            cache=SQLiteAnswerCache(
                Path(self._temporary.name) / "invented_cache.sqlite3"
            ),
            chat=chat,
            system_prompt=SYSTEM_PROMPT,
            registry=self.registry,
        )

        reply = assistant.post(
            LOCATION_TK, "Пост про закуску", "нейтральный фон"
        )

        self.assertNotIn("сельдь по-датски", reply.text.lower())
        self.assertNotIn(ENTITY_LINE_MARKER, reply.text)
        self.assertTrue(
            any(
                "нет в базе знаний" in fix or "entity_name" in fix
                for fix in reply.fixes
            )
        )
        self.assertEqual(reply.status, STATUS_FIX)

    def test_idea_mode_keeps_ready_status_for_name_warnings(self) -> None:
        from unittest.mock import patch

        from rag_assistant.content.entities import EntityResult
        from rag_assistant.content.safety import Issue

        warning = Issue(
            code="unknown_entity",
            severity="warning",
            message="Названия нет в базе знаний",
            fragment="Ламинирование",
        )

        def fake_entities(*args, **kwargs):
            return EntityResult(text="Идея без правок", issues=(warning,))

        def fake_products(text, *args, **kwargs):
            return EntityResult(text=text)

        facts = collect_facts(LOCATION_TK)
        with patch.object(
            assistant_module, "replace_unknown_entities", fake_entities
        ), patch.object(
            assistant_module, "sanitize_unknown_products", fake_products
        ):
            ideas = self.assistant._finalize(
                "ideas",
                LOCATION_TK,
                "Идея про ламинирование",
                facts,
                cached=False,
            )
            post = self.assistant._finalize(
                "post",
                LOCATION_TK,
                "Идея про ламинирование",
                facts,
                cached=False,
            )

        self.assertEqual(ideas.status, STATUS_READY)
        self.assertEqual(post.status, STATUS_FIX)


    def test_daily_plan_contains_free_slots(self) -> None:
        reply = self.assistant.plan(LOCATION_TK, date(2026, 11, 30), 1)

        self.assertIn("Свободные окошки", reply.text)
        self.assertIn(
            "Свободные окна уточняйте у администратора", reply.text
        )
        self.assertEqual(
            reply.text.count("Свободные окна уточняйте у администратора"), 1
        )

    def test_month_plan_has_daily_free_slots(self) -> None:
        reply = self.assistant.plan(LOCATION_TK, date(2026, 11, 30), 30)

        self.assertEqual(
            reply.text.count("Свободные окна уточняйте у администратора"), 30
        )

    def test_month_plan_follows_calendar(self) -> None:
        start = date(2026, 11, 30)
        reply = self.assistant.plan(LOCATION_TK, start, 30)

        content_block = reply.text.split("Свободные окошки", 1)[0]
        content_rows = [
            line
            for line in content_block.splitlines()
            if line.startswith("| ") and "---" not in line
        ]
        expected_slots = assistant_module.build_schedule(LOCATION_TK, start, 30)
        self.assertEqual(len(content_rows), len(expected_slots) + 1)

    def test_plan_warns_about_empty_registry(self) -> None:
        reply = self.assistant.plan(LOCATION_TK, date(2026, 11, 30), 7)

        self.assertIn(EMPTY_REGISTRY_WARNING, reply.text)
        self.assertIn(
            "empty_publication_registry", {issue.code for issue in reply.issues}
        )

    def test_plan_warns_about_duplicate_topic(self) -> None:
        self.registry.add_publication(
            Publication(
                post_id="p1",
                published_at=date.today().isoformat(),
                location_id=LOCATION_TK,
                platform="Telegram",
                format="Пост",
                topic="Тема 1",
                title="",
                cta="",
                hashtags="",
            )
        )

        reply = self.assistant.plan(LOCATION_TK, date(2026, 11, 30), 7)

        self.assertIn("duplicate_topic", {issue.code for issue in reply.issues})


if __name__ == "__main__":
    unittest.main()


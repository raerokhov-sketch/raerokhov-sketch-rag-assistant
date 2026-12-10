import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rag_assistant.bot.handlers import MAX_PLAN_REGENERATIONS, TelegramBot
from rag_assistant.cache import SQLiteAnswerCache
from rag_assistant.content.assistant import ContentAssistant
from rag_assistant.content.drafts import ContentPlanDraft
from rag_assistant.content.facts import Facts
from rag_assistant.content.modes import (
    PREVIOUS_BLOCK_CHARS_LIMIT,
    PREVIOUS_TOPICS_LIMIT,
    plan_request,
)
from rag_assistant.content.registry import ContentRegistry
from rag_assistant.content.validators import FORMATION_POST, WEEKDAY_NAMES, build_schedule

START = date(2026, 12, 8)
CHAT_ID = 100
USER_ID = 1


def _facts() -> Facts:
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
        products=({"entity_name": "Сидр яблочный", "price_value": 300},),
        promotions=(),
        topics=(),
        cta=("Наличие уточняйте перед поездкой.",),
        hashtags=(("#Крафт", ""),),
        season_note="Дата: 08.12.2026, сезон: зима.",
    )


class FakeChat:
    """LLM-заглушка: считает вызовы и реагирует на блок «Предыдущий вариант»."""

    def __init__(self, slots: int = 7) -> None:
        self.calls = 0
        self.requests: list[str] = []
        self.slots = slots

    def __call__(self, system: str, user: str, temperature: float) -> str:
        self.calls += 1
        self.requests.append(user)
        marker = "Предыдущий вариант" in user
        rows = [
            {
                "topic": f"Вариант {self.calls} тема {index}",
                "idea": f"идея {index}",
                "cta": "Наличие уточняйте перед поездкой.",
            }
            for index in range(self.slots)
        ]
        return json.dumps({"rows": rows, "ideas": [], "checklist": []}, ensure_ascii=False)


class PlanRegenTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        root = Path(self._temporary.name)
        self.cache = SQLiteAnswerCache(database_path=root / "cache.sqlite3")
        self.registry = ContentRegistry(database_path=root / "registry.sqlite3")
        self.chat = FakeChat()
        self.assistant = ContentAssistant(
            cache=self.cache,
            chat=self.chat,
            system_prompt="тест",
            registry=self.registry,
            collection=None,
        )

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _patch_facts(self):
        return patch(
            "rag_assistant.content.assistant.collect_facts",
            side_effect=lambda location_id, **kwargs: _facts(),
        )

    def test_second_plan_without_previous_topics_uses_cache(self) -> None:
        with self._patch_facts():
            first = self.assistant.plan("ZH_L", START, 7)
            second = self.assistant.plan("ZH_L", START, 7)

        self.assertEqual(self.chat.calls, 1)
        self.assertFalse(first.cached)
        self.assertTrue(second.cached)
        self.assertEqual(first.text, second.text)

    def test_regen_nonce_bypasses_cache(self) -> None:
        with self._patch_facts():
            self.assistant.plan("ZH_L", START, 7)
            regen = self.assistant.plan(
                "ZH_L",
                START,
                7,
                previous_topics=("Тема 1",),
                regen_nonce=1,
            )

        self.assertEqual(self.chat.calls, 2)
        self.assertFalse(regen.cached)
        self.assertIn("Предыдущий вариант", self.chat.requests[-1])

    def test_regen_returns_different_topics(self) -> None:
        with self._patch_facts():
            first = self.assistant.plan("ZH_L", START, 7)
            first_topics = {draft.topic for draft in first.plan_drafts}
            second = self.assistant.plan(
                "ZH_L",
                START,
                7,
                previous_topics=tuple(sorted(first_topics)),
                regen_nonce=1,
            )
        second_topics = {draft.topic for draft in second.plan_drafts}

        self.assertTrue(first_topics)
        self.assertTrue(second_topics)
        self.assertFalse(first_topics & second_topics)

    def test_plan_request_without_previous_topics_is_unchanged(self) -> None:
        slots = build_schedule("ZH_L", START, 7)
        request = plan_request(_facts(), slots, START, 7, None)

        self.assertNotIn("Предыдущий вариант", request)
        self.assertEqual(request, plan_request(_facts(), slots, START, 7, None, ()))

    def test_previous_block_is_limited(self) -> None:
        slots = build_schedule("ZH_L", START, 7)
        topics = [f"Тема номер {index} " + "х" * 500 for index in range(30)]

        request = plan_request(_facts(), slots, START, 7, None, topics)
        block = request.split("Данные локации", 1)[0].split("Предыдущий вариант", 1)[1]
        lines = [line for line in block.splitlines() if line.startswith("- ")]

        self.assertLessEqual(len(lines), PREVIOUS_TOPICS_LIMIT)
        self.assertIn("…и ещё", block)
        self.assertLessEqual(len(block), PREVIOUS_BLOCK_CHARS_LIMIT + 400)
        for line in lines:
            self.assertLessEqual(len(line), 122)


def _callback(data: str) -> dict:
    return {
        "callback_query": {
            "id": "cb",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _message(text: str) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "text": text,
        }
    }


def _drafts(location_id: str = "ZH_L", days: int = 7, tag: str = "A"):
    schedule = {slot.date: slot.formation for slot in build_schedule(location_id, START, days)}
    drafts = []
    for offset in range(days):
        current = START + timedelta(days=offset)
        drafts.append(
            ContentPlanDraft(
                location_id=location_id,
                period_start=START.isoformat(),
                period_end="2026-12-14",
                date=current.isoformat(),
                day_of_week=WEEKDAY_NAMES[current.weekday()],
                format=schedule.get(current, FORMATION_POST),
                topic=f"{tag} тема {offset}",
                idea="идея",
            )
        )
    return tuple(drafts)


class _CountingAssistant:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def plan(
        self,
        location_id,
        start=None,
        days=7,
        *,
        previous_topics=(),
        regen_nonce=0,
        extra_instruction="",
    ):
        from rag_assistant.content.assistant import Reply

        self.calls.append(
            {
                "location_id": location_id,
                "start": start,
                "days": days,
                "previous_topics": tuple(previous_topics),
                "regen_nonce": regen_nonce,
                "extra_instruction": extra_instruction,
            }
        )
        tag = chr(ord("A") + len(self.calls) - 1)
        return Reply(
            mode="plan",
            location_id=location_id,
            text="Контент-план",
            status="Готов к проверке",
            plan_drafts=_drafts(location_id, days, tag),
        )


class _Writer:
    def read_plans(self):
        return []

    def find_plan_row(self, *args, **kwargs):
        return None

    def append_plans(self, drafts):
        drafts = tuple(drafts)
        return SimpleNamespace(
            created=tuple(draft.plan_id for draft in drafts),
            skipped=(),
            verified=True,
        )


class BotRegenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assistant = _CountingAssistant()
        self.bot = TelegramBot(
            self.assistant,
            writer_factory=lambda: _Writer(),
            facts_factory=lambda location_id, platform="Telegram": _facts(),
            allowed_user_ids=(USER_ID,),
        )

    def _preview(self, location: str = "ZH_L", days: int = 7):
        self.bot.handle(_callback("mode:plan"))
        self.bot.handle(_callback(f"loc:{location}"))
        return self.bot.handle(_callback(f"period:{days}"))

    def test_regen_without_previous_plan_does_not_fail(self) -> None:
        result = self.bot.handle(_callback("plan:regen"))

        self.assertTrue(result)
        self.assertEqual(self.assistant.calls, [])

    def test_regen_passes_previous_topics_and_nonce(self) -> None:
        self._preview()
        first = self.assistant.calls[0]
        self.assertEqual(first["previous_topics"], ())
        self.assertEqual(first["regen_nonce"], 0)

        self.bot.handle(_callback("plan:regen"))
        second = self.assistant.calls[1]

        self.assertTrue(second["previous_topics"])
        self.assertEqual(second["regen_nonce"], 1)

    def test_regen_does_not_reuse_pending_plans(self) -> None:
        self._preview()
        self.bot.handle(_callback("plan:regen"))
        self.bot.handle(_callback("plan:regen"))

        self.assertEqual(len(self.assistant.calls), 3)

    def test_regen_limit_stops_llm_call(self) -> None:
        self._preview()
        for _ in range(MAX_PLAN_REGENERATIONS):
            self.bot.handle(_callback("plan:regen"))
        calls_before = len(self.assistant.calls)

        result = self.bot.handle(_callback("plan:regen"))
        text = "\n".join(item.text for item in result)

        self.assertEqual(len(self.assistant.calls), calls_before)
        self.assertIn("Лимит перегенераций исчерпан", text)

    def test_location_change_resets_history(self) -> None:
        self._preview("ZH_L")
        self.bot.handle(_callback("loc:ZH_S"))
        self.bot.handle(_callback("period:7"))
        call = self.assistant.calls[-1]

        self.assertEqual(call["location_id"], "ZH_S")
        self.assertEqual(call["previous_topics"], ())
        self.assertEqual(call["regen_nonce"], 0)

    def test_period_change_resets_history(self) -> None:
        self._preview("ZH_L", 7)
        self.bot.handle(_callback("period:14"))
        call = self.assistant.calls[-1]

        self.assertEqual(call["days"], 14)
        self.assertEqual(call["previous_topics"], ())
        self.assertEqual(call["regen_nonce"], 0)

    def test_success_preview_has_regenerate_button(self) -> None:
        preview = self._preview()

        markup = str(preview[-1].reply_markup)
        self.assertIn("plan:regen", markup)
        self.assertIn("Перегенерировать план", markup)

    def test_regen_phrases_route_to_full_regen(self) -> None:
        for phrase in (
            "переделаем",
            "сделай новый",
            "мне не нравится",
            "другой вариант",
        ):
            with self.subTest(phrase=phrase):
                self.setUp()
                self._preview()
                calls_before = len(self.assistant.calls)

                self.bot.handle(_message(phrase))

                self.assertEqual(len(self.assistant.calls), calls_before + 1)
                self.assertEqual(self.assistant.calls[-1]["regen_nonce"], 1)
                self.assertEqual(
                    self.assistant.calls[-1]["extra_instruction"], ""
                )

    def test_regen_phrase_with_wish_passes_constraint(self) -> None:
        self._preview()

        self.bot.handle(_message("сделай новый, в пятницу пост про раков"))

        call = self.assistant.calls[-1]
        self.assertEqual(call["regen_nonce"], 1)
        self.assertIn("пятниц", call["extra_instruction"])
        self.assertIn("раков", call["extra_instruction"])

    def test_weekday_wish_is_plan_edit_not_regen(self) -> None:
        self._preview()
        calls_before = len(self.assistant.calls)

        self.bot.handle(_message("в пятницу пост про раков"))

        self.assertEqual(len(self.assistant.calls), calls_before)

    def test_cancel_preserves_plan_history(self) -> None:
        self._preview()
        self.bot.handle(_callback("plan:regen"))
        before = self.bot._sessions.get(CHAT_ID)
        topics_before = tuple(before.previous_plan_topics)
        count_before = before.plan_regen_count

        self.bot.handle(_callback("plan:cancel"))
        session = self.bot._sessions.get(CHAT_ID)

        self.assertIsNone(session.mode)
        self.assertEqual(session.pending_plans, ())
        self.assertEqual(tuple(session.previous_plan_topics), topics_before)
        self.assertTrue(topics_before)
        self.assertEqual(session.plan_regen_count, count_before)

    def test_preview_after_cancel_uses_previous_topics(self) -> None:
        first = self._preview()
        first_text = "\n".join(item.text for item in first)
        self.bot.handle(_callback("plan:cancel"))

        self._preview()

        call = self.assistant.calls[-1]
        self.assertTrue(call["previous_topics"])
        second_text = "\n".join(
            item.text
            for item in self.bot.handle(_callback("period:7"))
        )
        self.assertNotEqual(first_text, second_text)

    def test_start_resets_history(self) -> None:
        self._preview()
        self.bot.handle(_message("/start"))
        session = self.bot._sessions.get(CHAT_ID)

        self.assertEqual(session.previous_plan_topics, ())
        self.assertIsNone(session.previous_plan_key)

    def test_save_resets_history(self) -> None:
        self._preview()
        self.bot.handle(_callback("plan:save"))
        session = self.bot._sessions.get(CHAT_ID)

        self.assertEqual(session.previous_plan_topics, ())
        self.assertEqual(session.plan_regen_count, 0)


if __name__ == "__main__":
    unittest.main()

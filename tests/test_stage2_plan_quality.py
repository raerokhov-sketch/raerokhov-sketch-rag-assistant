import unittest
from datetime import date, timedelta

from rag_assistant.bot.handlers import TelegramBot
from rag_assistant.content.claims import extract_claims
from rag_assistant.content.drafts import ContentPlanDraft
from rag_assistant.content.facts import Facts
from rag_assistant.content.policies import load_content_policy
from rag_assistant.content.validators import (
    has_meaningful_text,
    validate_plan_ideas,
)

CHAT_ID = 100
USER_ID = 1


def _callback(data: str) -> dict:
    return {
        "callback_query": {
            "id": "cb",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


def _drafts(count: int = 5) -> tuple[ContentPlanDraft, ...]:
    start = date(2026, 12, 4)
    return tuple(
        ContentPlanDraft(
            location_id="TK",
            period_start=start.isoformat(),
            period_end="2026-12-08",
            date=(start + timedelta(days=index)).isoformat(),
            day_of_week="Пятница",
            format="Пост",
            topic=f"Тема {index + 1}",
            idea=f"Идея {index + 1}",
        )
        for index in range(count)
    )


class PlanIdeasTests(unittest.TestCase):
    def test_emoji_only_idea_is_flagged(self) -> None:
        issues = validate_plan_ideas([("2026-12-08", "Тема", "🙂🙂")])

        self.assertEqual([issue.code for issue in issues], ["empty_plan_idea"])
        self.assertTrue(issues[0].critical)

    def test_emoji_only_topic_is_flagged(self) -> None:
        issues = validate_plan_ideas([("2026-12-08", "✨", "Идея")])

        self.assertEqual([issue.code for issue in issues], ["empty_plan_topic"])
class PlanPreviewNumberingTests(unittest.TestCase):
    class _Assistant:
        def __init__(self, drafts: tuple[ContentPlanDraft, ...]) -> None:
            self.drafts = drafts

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

            return Reply(
                mode="plan",
                location_id=location_id,
                text=(
                    "| 1 | 04.12.2026 | Пятница | Пост | Тема 1 |\n"
                    "| 3 | 06.12.2026 | Воскресенье | Пост | Тема 3 |\n"
                    "| 4 | 07.12.2026 | Понедельник | Пост | Тема 4 |\n"
                    "| 5 | 08.12.2026 | Вторник | Пост | Тема 5 |"
                ),
                status="Готов к проверке",
                plan_drafts=self.drafts,
            )

    def _preview(self, bot):
        bot.handle(_callback("mode:plan"))
        bot.handle(_callback("loc:TK"))
        return bot.handle(_callback("period:7"))

    def test_preview_numbers_all_drafts_without_gaps(self) -> None:
        bot = TelegramBot(self._Assistant(_drafts(5)))
        preview = self._preview(bot)
        text = "\n".join(item.text for item in preview)

        for number in range(1, 6):
            self.assertIn(f"{number}. 2026-12-", text)
        self.assertNotIn("| 3 |", text)

    def test_preview_collapses_newlines_in_topic(self) -> None:
        drafts = list(_drafts(2))
        drafts[1] = ContentPlanDraft.from_dict(
            {**drafts[1].to_dict(), "topic": "Тема\nс переносом"}
        )
        bot = TelegramBot(self._Assistant(tuple(drafts)))
        preview = self._preview(bot)
        text = "\n".join(item.text for item in preview)

        self.assertIn("Тема с переносом", text)


def _zh_facts(products: tuple[dict, ...]) -> Facts:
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
        products=products,
        promotions=(),
        topics=(),
        cta=("Наличие уточняйте перед поездкой.",),
        hashtags=(),
        season_note="",
    )


class ZhProductClaimsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = load_content_policy("drinks")

    def test_catalog_products_are_confirmed(self) -> None:
        facts = _zh_facts(
            (
                {"entity_name": "Сидр яблочный", "price_value": 300},
                {"entity_name": "Уголь", "price_value": 200},
                {"entity_name": "Веники", "price_value": 350},
            )
        )
        claims = extract_claims(
            "Есть сидр, уголь и веники для бани.", facts, self.policy
        )
        products = {
            claim.value: claim.confirmed
            for claim in claims
            if claim.claim_type == "product"
        }

        self.assertTrue(products)
        self.assertTrue(all(products.values()), products)

    def test_missing_catalog_product_is_unconfirmed(self) -> None:
        facts = _zh_facts(({"entity_name": "Сидр яблочный"},))
        claims = extract_claims(
            "Есть сидр, уголь и веники для бани.", facts, self.policy
        )
        values = {
            claim.value.lower()
            for claim in claims
            if claim.claim_type == "product" and not claim.confirmed
        }

        self.assertIn("уголь", values)
        self.assertIn("веники", values)

    def test_generic_marker_does_not_false_positive(self) -> None:
        facts = _zh_facts(({"entity_name": "Пиво светлое"},))
        claims = extract_claims("Пиво и разливное рядом.", facts, self.policy)
        unconfirmed = [
            claim
            for claim in claims
            if claim.claim_type == "product" and not claim.confirmed
        ]

        self.assertEqual(unconfirmed, [])


if __name__ == "__main__":
    unittest.main()


    def test_normal_text_is_meaningful(self) -> None:
        self.assertTrue(has_meaningful_text("Снеки к напитку"))
        self.assertFalse(has_meaningful_text("— — ✨"))

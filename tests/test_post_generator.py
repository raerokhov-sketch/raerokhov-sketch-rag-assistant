import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from rag_assistant.content.drafts import save_post_draft as save_real
from rag_assistant.content.facts import Facts
from rag_assistant.content.post_generator import (
    PostGenerationError,
    generate_post,
    load_recent_publications,
)
from rag_assistant.content.quality_gate import validate_post_draft

TODAY = date(2026, 12, 1)
PLAN = {
    "plan_id": "plan-TK-2026-12-08-test",
    "location_id": "TK",
    "date": "2026-12-08",
    "format": "Пост",
    "topic": "Уход за волосами",
    "idea": "Пилинг",
    "status": "draft",
}


def _zh_facts() -> Facts:
    return Facts(
        location_id="ZH_L",
        profile={
            "location_id": "ZH_L",
            "entity_name": "Жидкий хлеб — Лукьяново",
            "address": "рядом с Серпуховом, за рекой",
            "hours": "10:00–20:00",
            "phone": "+7(900) 000-00-00",
            "booking_url": "",
        },
        services=(),
        products=(
            {
                "entity_name": "Дрова",
                "unit": "упаковка",
                "price_value": 700,
            },
        ),
        promotions=(),
        cta=("Наличие уточняйте перед поездкой.",),
        hashtags=(
            ("#РазливноеЛукьяново", "ZH_L"),
            ("#Крафт", ""),
            ("#РядомСерпуховом", "ZH_REGION"),
            ("#ЗагородныйОтдых", ""),
        ),
        season_note="Дата: 08.12.2026, сезон: зима.",
    )


PLAN_ZH = {
    "plan_id": "plan-ZH-2026-12-08-test",
    "location_id": "ZH_L",
    "date": "2026-12-08",
    "format": "Пост",
    "topic": "Дрова к выходным",
    "idea": "Дрова",
    "status": "draft",
}


def _facts() -> Facts:
    return Facts(
        location_id="TK",
        profile={
            "address": "Москва, ул. Менжинского, 27",
            "hours": "10:00–22:00",
            "phone": "+7(985) 333-08-69",
            "booking_url": "https://n1411846.yclients.ru",
        },
        services=(
            {"entity_name": "Женская стрижка", "price_value": 950, "is_active": True},
            {
                "entity_name": "Пилинг для лица",
                "price_value": 3200,
                "is_active": False,
                "service_status": "Скоро",
            },
        ),
        promotions=(
            {
                "entity_name": "Первый визит",
                "promo_available": True,
                "valid_until": "31.12.2027",
            },
        ),
        cta=("Запишитесь через онлайн-запись.",),
        hashtags=(("#БьютиМенжинского", "TK"),),
        season_note="Дата: 08.12.2026, сезон: зима.",
    )


def _response(**overrides) -> str:
    payload = {
        "title": "Зимний уход за волосами",
        "text": "Женская стрижка — 950 ₽. Запишитесь через онлайн-запись.",
        "hashtags": "#БьютиМенжинского",
        "cta": "Запишитесь через онлайн-запись.",
        "visual_description": "Нейтральный фон, мастер за работой.",
        "notes": "",
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def _llm(payload: str, captured: list | None = None):
    def call(system: str, user: str, temperature: float) -> str:
        if captured is not None:
            captured.append((system, user))
        return payload

    return call


class PostGeneratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.output = Path(self._temporary.name)
        self.saver = patch(
            "rag_assistant.content.post_generator.save_post_draft",
            side_effect=lambda draft: save_real(draft, directory=self.output),
        )
        self.saver.start()

    def tearDown(self) -> None:
        self.saver.stop()
        self._temporary.cleanup()

    def test_generation_saves_post_draft_and_not_sheets(self) -> None:
        captured: list = []
        draft = generate_post(
            PLAN, facts=_facts(), llm=_llm(_response(), captured), today=TODAY
        )

        path = self.output / f"{draft.publication_id}.json"
        self.assertTrue(path.is_file())
        self.assertEqual(draft.status, "draft")
        self.assertEqual(draft.plan_id, PLAN["plan_id"])
        self.assertIn("Женская стрижка", draft.text)
        self.assertIn("Активные услуги", captured[0][1])
        self.assertNotIn("Пилинг для лица", captured[0][1])

    def test_invented_price_and_promotion_are_rejected_by_gate(self) -> None:
        draft = generate_post(
            PLAN,
            facts=_facts(),
            llm=_llm(
                _response(
                    text="Женская стрижка — 999 ₽. Скидка 20% на всё.",
                    hashtags="#БьютиМенжинского #Ещё #Три",
                )
            ),
            today=TODAY,
        )

        report = validate_post_draft(
            draft,
            plan_row=PLAN,
            facts=_facts(),
            today=TODAY,
            with_judge=False,
        )

        self.assertEqual(report.decision, "rejected")
        self.assertIn(
            "unconfirmed_claim", {issue.code for issue in report.errors()}
        )

    def test_soon_service_is_not_in_prompt(self) -> None:
        captured: list = []
        generate_post(
            PLAN, facts=_facts(), llm=_llm(_response(), captured), today=TODAY
        )

        self.assertNotIn("Пилинг для лица", captured[0][1])

    def test_tk_prompt_does_not_contain_zh_products(self) -> None:
        facts = Facts(
            location_id="TK",
            profile=_facts().profile,
            products=({"entity_name": "IPA Starovar", "price_value": 350},),
            cta=_facts().cta,
            hashtags=_facts().hashtags,
        )
        captured: list = []
        generate_post(
            PLAN, facts=facts, llm=_llm(_response(), captured), today=TODAY
        )

        self.assertNotIn("IPA Starovar", captured[0][1])

    def test_phone_replaced_and_site_replaced(self) -> None:
        draft = generate_post(
            PLAN,
            facts=_facts(),
            llm=_llm(
                _response(
                    text="Позвоните +7 (900) 111-22-33 и зайдите на сайт."
                )
            ),
            today=TODAY,
        )

        self.assertNotIn("+7 (900) 111-22-33", draft.text)
        self.assertIn("+7(985) 333-08-69", draft.text)
        self.assertNotIn("сайт", draft.text.lower())
        self.assertIn("онлайн-запись", draft.text)
        self.assertIn("Телефон в тексте", draft.notes)

    def test_hashtags_are_normalized_and_filtered(self) -> None:
        draft = generate_post(
            PLAN,
            facts=_facts(),
            llm=_llm(_response(hashtags="#бьютименжинского #ЧужойТег")),
            today=TODAY,
        )

        self.assertEqual(draft.hashtags, "#БьютиМенжинского")
        self.assertIn("Удалены хештеги", draft.notes)

    def test_invalid_json_raises_without_file(self) -> None:
        with self.assertRaises(PostGenerationError):
            generate_post(
                PLAN, facts=_facts(), llm=_llm("не json"), today=TODAY
            )

        self.assertEqual(list(self.output.iterdir()), [])

    def test_empty_templates_add_warning(self) -> None:
        draft = generate_post(
            PLAN, facts=_facts(), llm=_llm(_response()), today=TODAY
        )

        self.assertIn("06_Шаблоны постов", draft.notes)


    def test_700_rub_is_confirmed_by_gate(self) -> None:
        draft = generate_post(
            PLAN_ZH,
            facts=_zh_facts(),
            llm=_llm(
                _response(
                    title="Дрова к выходным",
                    text="Дрова — 700 ₽ за упаковку. " * 8,
                    hashtags="#РазливноеЛукьяново #Крафт #РядомСерпуховом",
                    cta="Наличие уточняйте перед поездкой.",
                )
            ),
            today=TODAY,
        )

        report = validate_post_draft(
            draft,
            plan_row=PLAN_ZH,
            facts=_zh_facts(),
            today=TODAY,
            with_judge=False,
        )

        self.assertEqual(report.decision, "approve")
        self.assertTrue(
            any(
                claim.claim_type == "price" and claim.value == "700"
                for claim in report.claim_checks
            )
        )

    def test_recent_publications_are_passed_to_prompt(self) -> None:
        captured: list = []
        recent = [
            {
                "publication_id": "pub-old",
                "date": "2026-12-01",
                "location_id": "TK",
                "topic": "Старая тема",
                "title": "Старый заголовок",
                "cta": "Старый CTA",
                "hashtags": "#БьютиМенжинского",
            }
        ]
        generate_post(
            PLAN,
            facts=_facts(),
            llm=_llm(_response(), captured),
            today=TODAY,
            recent_publications=recent,
        )

        self.assertIn("Недавние публикации", captured[0][1])
        self.assertIn("Старая тема", captured[0][1])
        self.assertIn("Старый заголовок", captured[0][1])
        self.assertIn("Не повторяй тему", captured[0][0])

    def test_load_recent_publications_filters_location_and_window(self) -> None:
        class _Writer:
            def read_publications(self):
                return [
                    {
                        "publication_id": "pub-old",
                        "date": "2026-10-01",
                        "location_id": "TK",
                    },
                    {
                        "publication_id": "pub-recent",
                        "date": "2026-12-01",
                        "location_id": "TK",
                    },
                    {
                        "publication_id": "pub-other",
                        "date": "2026-12-01",
                        "location_id": "ZH_L",
                    },
                ]

        recent = load_recent_publications(
            _Writer(), "TK", today=date(2026, 12, 8), days=30
        )

        self.assertEqual([row["publication_id"] for row in recent], ["pub-recent"])

    def test_zh_prompt_contains_product_price_and_unit(self) -> None:
        captured: list = []
        draft = generate_post(
            PLAN_ZH,
            facts=_zh_facts(),
            llm=_llm(
                _response(
                    title="Дрова к выходным",
                    text="Дрова — 700 ₽ за упаковка. " * 8,
                    hashtags="#РазливноеЛукьяново #Крафт #РядомСерпуховом #ЗагородныйОтдых",
                    cta="Наличие уточняйте перед поездкой.",
                ),
                captured,
            ),
            today=TODAY,
        )

        self.assertIn("Дрова", captured[0][1])
        self.assertIn("упаковка", captured[0][1])
        self.assertIn("700 ₽", captured[0][1])
        self.assertIn("18+", draft.text)

    def test_tk_does_not_add_18_plus(self) -> None:
        draft = generate_post(
            PLAN, facts=_facts(), llm=_llm(_response()), today=TODAY
        )

        self.assertNotIn("18+", draft.text)

    def test_price_suffix_is_normalized(self) -> None:
        draft = generate_post(
            PLAN_ZH,
            facts=_zh_facts(),
            llm=_llm(
                _response(
                    title="Дрова",
                    text="Дрова — 700 руб. за упаковку. " * 8,
                    cta="Наличие уточняйте перед поездкой.",
                    hashtags="#РазливноеЛукьяново #Крафт #РядомСерпуховом",
                )
            ),
            today=TODAY,
        )

        self.assertIn("700 ₽", draft.text)
        self.assertNotIn("700 руб.", draft.text)

    def test_short_text_retries_once_then_accepts_long(self) -> None:
        responses = iter(
            [
                _response(text="Коротко."),
                _response(
                    text="Дрова — 700 ₽ за упаковку. "
                    "Приезжайте в магазин рядом с Серпуховом, за рекой: "
                    "работаем с 10:00 до 20:00. Наличие уточняйте перед поездкой. "
                    + "Подтверждённые факты. " * 8,
                    cta="Наличие уточняйте перед поездкой.",
                    hashtags="#РазливноеЛукьяново #Крафт #РядомСерпуховом",
                ),
            ]
        )
        calls: list[int] = []

        def llm(system: str, user: str, temperature: float) -> str:
            calls.append(1)
            return next(responses)

        draft = generate_post(
            PLAN_ZH, facts=_zh_facts(), llm=llm, today=TODAY
        )

        self.assertEqual(len(calls), 2)
        self.assertGreaterEqual(len(draft.text), 200)
        self.assertNotIn("короче", draft.notes)

    def test_cta_banned_phrases_are_removed(self) -> None:
        draft = generate_post(
            PLAN,
            facts=_facts(),
            llm=_llm(
                _response(
                    cta="ссылка в профиле",
                    text="Женская стрижка — 950 ₽. Делитесь в комментариях.",
                )
            ),
            today=TODAY,
        )

        self.assertNotIn("ссылка в профиле", draft.text.lower())
        self.assertNotIn("делитесь в комментариях", draft.text.lower())
        self.assertEqual(draft.cta, "Запишитесь через онлайн-запись.")

    def test_18_plus_is_standalone_line(self) -> None:
        draft = generate_post(
            PLAN_ZH,
            facts=_zh_facts(),
            llm=_llm(
                _response(
                    text="Дрова — 700 ₽ за упаковку. " * 8
                    + "Ждём гостей 18+ без спешки.",
                    cta="Наличие уточняйте перед поездкой.",
                    hashtags="#РазливноеЛукьяново #Крафт #РядомСерпуховом",
                )
            ),
            today=TODAY,
        )

        lines = [line.strip() for line in draft.text.splitlines()]
        self.assertIn("18+", lines)
        self.assertEqual(draft.text.count("18+"), 1)

    def test_cta_is_not_duplicated(self) -> None:
        cta = "Наличие уточняйте перед поездкой."
        draft = generate_post(
            PLAN_ZH,
            facts=_zh_facts(),
            llm=_llm(
                _response(
                    text=f"Дрова — 700 ₽ за упаковку. {cta} " * 8,
                    cta=cta,
                    hashtags="#РазливноеЛукьяново #Крафт #РядомСерпуховом",
                )
            ),
            today=TODAY,
        )

        self.assertEqual(draft.text.count(cta), 1)

    def test_hashtags_limited_and_address_tags_removed(self) -> None:
        draft = generate_post(
            PLAN_ZH,
            facts=_zh_facts(),
            llm=_llm(
                _response(
                    hashtags=(
                        "#РазливноеЛукьяново #Крафт #РядомСерпуховом "
                        "#ЗагородныйОтдых #УлицаМенжинского"
                    )
                )
            ),
            today=TODAY,
        )

        self.assertNotIn("#УлицаМенжинского", draft.hashtags)
        self.assertLessEqual(len(draft.hashtags.split()), 4)
        self.assertIn("адресные", draft.notes)


    def test_invalid_backslash_escape_is_repaired(self) -> None:
        text = "Креветка Магадан в\\м 70/90 — 2500 ₽. " * 8
        payload = (
            '{"title": "Креветка Магадан", '
            f'"text": "{text}", '
            '"hashtags": "#РазливноеЛукьяново #Крафт #РядомСерпуховом", '
            '"cta": "Наличие уточняйте перед поездкой.", '
            '"visual_description": "Нейтральный фон.", "notes": ""}'
        )

        draft = generate_post(
            PLAN_ZH, facts=_zh_facts(), llm=_llm(payload), today=TODAY
        )

        self.assertIn("в\\м 70/90", draft.text)

    def test_valid_escapes_are_kept(self) -> None:
        from rag_assistant.content.post_generator import _extract_json

        data = _extract_json('{"text": "первая\\nвторая \\"цитата\\""}')

        self.assertEqual(data["text"], 'первая\nвторая "цитата"')

    def test_catalog_miss_is_passed_to_prompt_and_notes(self) -> None:
        captured: list = []
        draft = generate_post(
            PLAN,
            facts=_facts(),
            llm=_llm(_response(), captured),
            today=TODAY,
            catalog_miss=True,
        )

        self.assertIn("Позиции из идеи нет в каталоге", captured[0][0])
        self.assertIn("В каталоге не найдено", draft.notes)

    def test_supply_note_rule_from_plan_note(self) -> None:
        captured: list = []
        draft = generate_post(
            {**PLAN_ZH, "notes": "подтвердить поставку"},
            facts=_zh_facts(),
            llm=_llm(
                _response(
                    title="Дрова к выходным",
                    text="Дрова — 700 ₽ за упаковку. " * 8,
                    hashtags="#РазливноеЛукьяново #Крафт #РядомСерпуховом",
                    cta="Наличие уточняйте перед поездкой.",
                ),
                captured,
            ),
            today=TODAY,
        )

        self.assertIn("Тема требует подтверждения поставки", captured[0][0])
        self.assertIn("свежие", captured[0][0])
        self.assertIn("подтверждения поставки", draft.notes)

if __name__ == "__main__":
    unittest.main()

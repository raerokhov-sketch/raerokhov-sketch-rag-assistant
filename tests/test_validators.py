import unittest
from datetime import date

from rag_assistant.content.validators import (
    KIND_FREE_SLOTS,
    KIND_POST,
    KIND_STORIES,
    PlanSlot,
    build_free_slots,
    build_schedule,
    ensure_single_location,
    replace_unknown_hashtags,
    validate_alcohol_platform,
    validate_entities,
    validate_free_slots,
    validate_free_slots_plan,
    validate_hashtags,
    validate_locations,
    validate_no_free_services,
    validate_no_invented_promotions,
    validate_no_stock_claims,
    validate_plan,
    validate_prices,
    validate_soon_services,
    validate_visuals,
    weekly_target,
    weeks_in_period,
)
from rag_assistant.knowledge.locations import (
    LOCATION_TK,
    LOCATION_ZH_L,
    LOCATION_ZH_S,
)
from rag_assistant.content.policies import (
    supply_confirmation_markers_for_location,
)

MONDAY = date(2026, 11, 30)


class ScheduleTests(unittest.TestCase):
    def test_salon_week_has_four_posts_and_three_stories(self) -> None:
        slots = build_schedule(LOCATION_TK, MONDAY, 7)

        self.assertEqual(sum(1 for slot in slots if slot.kind == KIND_POST), 4)
        self.assertEqual(sum(1 for slot in slots if slot.kind == KIND_STORIES), 3)
        self.assertEqual(slots[0].date, MONDAY)
        self.assertEqual(slots[0].weekday, "Понедельник")

    def test_shop_week_has_three_posts_and_two_stories(self) -> None:
        slots = build_schedule(LOCATION_ZH_L, MONDAY, 7)

        self.assertEqual(sum(1 for slot in slots if slot.kind == KIND_POST), 3)
        self.assertEqual(sum(1 for slot in slots if slot.kind == KIND_STORIES), 2)

    def test_two_weeks_follow_weekly_target(self) -> None:
        slots = build_schedule(LOCATION_TK, MONDAY, 14)

        self.assertEqual(sum(1 for slot in slots if slot.kind == KIND_POST), 8)
        self.assertEqual(sum(1 for slot in slots if slot.kind == KIND_STORIES), 6)

    def test_month_keeps_weekly_frequency(self) -> None:
        slots = build_schedule(LOCATION_ZH_S, MONDAY, 30)
        expected = build_schedule(LOCATION_ZH_S, MONDAY, 30)

        self.assertEqual(weeks_in_period(30), 5)
        self.assertEqual(len(slots), len(expected))
        self.assertEqual(validate_plan(slots, LOCATION_ZH_S, MONDAY, 30), [])

    def test_rejects_empty_period(self) -> None:
        with self.assertRaises(ValueError):
            build_schedule(LOCATION_TK, MONDAY, 0)


class PlanValidationTests(unittest.TestCase):
    def test_detects_wrong_post_count(self) -> None:
        slots = build_schedule(LOCATION_TK, MONDAY, 7)
        broken = [slot for slot in slots if slot.kind != KIND_POST][:3]

        issues = validate_plan(broken, LOCATION_TK, MONDAY, 7)

        self.assertIn("plan_posts_count", {issue.code for issue in issues})

    def test_detects_location_mix(self) -> None:
        slots = build_schedule(LOCATION_TK, MONDAY, 7)
        mixed = list(slots)
        mixed[0] = PlanSlot(
            date=mixed[0].date,
            weekday=mixed[0].weekday,
            formation=mixed[0].formation,
            kind=mixed[0].kind,
            location_id=LOCATION_ZH_L,
        )

        issues = validate_plan(mixed, LOCATION_TK, MONDAY, 7)

        self.assertIn("plan_location_mix", {issue.code for issue in issues})


class TextValidationTests(unittest.TestCase):
    def test_location_mix_is_critical(self) -> None:
        issues = validate_locations(
            "Заходите в «Жидкий хлеб» за снеками", LOCATION_TK
        )
        self.assertTrue(any(issue.critical for issue in issues))

        issues = validate_locations("Заходите в Лукьяново", LOCATION_ZH_S)
        self.assertTrue(any(issue.critical for issue in issues))

        self.assertEqual(validate_locations("Заходите к нам", LOCATION_ZH_S), [])

    def test_invented_price_is_critical(self) -> None:
        issues = validate_prices("Стрижка 950 ₽, укладка 999 ₽", {"950"})

        self.assertEqual([issue.fragment for issue in issues], ["999"])

    def test_unknown_entity_is_warning(self) -> None:
        issues = validate_entities(
            "Предлагаем «Космический уход» и «Женская стрижка»",
            ["Женская стрижка (длина до 25 см)"],
        )

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].code, "unknown_entity")
        self.assertFalse(issues[0].critical)

    def test_product_name_typo_is_detected(self) -> None:
        issues = validate_entities(
            "Попробуйте «Брут Василеостровская»",
            ["Брют Василеостровская 0,5"],
        )

        self.assertEqual([issue.code for issue in issues], ["unknown_entity"])
        self.assertEqual(issues[0].fragment, "Брут Василеостровская")

    def test_cta_phrases_are_not_treated_as_names(self) -> None:
        issues = validate_entities(
            "«Приходите к нам!», «Заезжайте по пути на дачу», "
            "«Наличие уточняйте перед поездкой»",
            ["Опарыш белый"],
        )

        self.assertEqual(issues, [])

    def test_hashtags_use_only_bank_and_matching_geo(self) -> None:
        geo = {
            "#БьютиМенжинского": LOCATION_TK,
            "#РазливноеЛукьяново": LOCATION_ZH_L,
            "#Крафт": "",
        }

        issues = validate_hashtags(
            ["#БьютиМенжинского", "#РазливноеЛукьяново", "#Крафт", "#Неизвестный"],
            LOCATION_ZH_S,
            geo,
        )
        codes = sorted(issue.code for issue in issues)

        self.assertIn("wrong_geo_hashtag", codes)
        self.assertIn("unknown_hashtag", codes)
        self.assertTrue(
            any(
                issue.critical
                for issue in issues
                if issue.code == "unknown_hashtag"
            )
        )
        self.assertFalse(
            any(issue.fragment == "#Крафт" for issue in issues)
        )

    def test_promotions_are_blocked_when_base_says_none(self) -> None:
        issues = validate_no_invented_promotions("Скидка 10% на всё", True)

        self.assertTrue(any(issue.critical for issue in issues))
        self.assertEqual(validate_no_invented_promotions("Скидка 10%", False), [])

    def test_free_services_are_blocked(self) -> None:
        issues = validate_no_free_services("Бесплатная консультация по уходу")

        self.assertTrue(any(issue.critical for issue in issues))
        self.assertEqual(validate_no_free_services("Консультация по записи"), [])

    def test_unknown_hashtags_are_replaced_with_approved(self) -> None:
        geo = {
            "#БьютиМенжинского": LOCATION_TK,
            "#РазливноеЛукьяново": LOCATION_ZH_L,
        }

        text, fixes = replace_unknown_hashtags(
            "Текст поста #Красота #Москва", LOCATION_TK, geo
        )

        self.assertIn("#БьютиМенжинского", text)
        self.assertNotIn("#Красота", text)
        self.assertNotIn("#РазливноеЛукьяново", text)
        self.assertTrue(fixes)

    def test_approved_hashtags_are_kept(self) -> None:
        geo = {"#БьютиМенжинского": LOCATION_TK}

        text, fixes = replace_unknown_hashtags(
            "Текст #БьютиМенжинского", LOCATION_TK, geo
        )

        self.assertEqual(fixes, [])
        self.assertIn("#БьютиМенжинского", text)

    def test_alcohol_is_forbidden_in_yandex_direct(self) -> None:
        issues = validate_alcohol_platform("Яндекс Директ", "Крафтовое пиво")

        self.assertTrue(any(issue.critical for issue in issues))
        self.assertEqual(validate_alcohol_platform("Telegram", "Крафтовое пиво"), [])

    def test_single_location_is_enforced(self) -> None:
        self.assertTrue(ensure_single_location({LOCATION_ZH_L, LOCATION_ZH_S}))
        self.assertEqual(ensure_single_location({LOCATION_ZH_L}), [])


class SecurityRulesTests(unittest.TestCase):
    def test_before_after_visual_is_blocked(self) -> None:
        issues = validate_visuals("Визуал: фото до/после окрашивания")

        self.assertTrue(any(issue.critical for issue in issues))
        self.assertEqual(issues[0].code, "unconfirmed_visual")

    def test_customer_review_visual_is_blocked(self) -> None:
        issues = validate_visuals("Коллаж с отзывами клиентов и фото клиентов")

        self.assertTrue(any(issue.critical for issue in issues))

    def test_safe_visual_passes(self) -> None:
        self.assertEqual(
            validate_visuals(
                "Визуал: нейтральный фон и текстовый макет"
            ),
            [],
        )

    def test_stock_claims_are_blocked_by_policy_markers(self) -> None:
        shop_markers = supply_confirmation_markers_for_location(LOCATION_ZH_L)
        salon_markers = supply_confirmation_markers_for_location(LOCATION_TK)

        issues = validate_no_stock_claims(
            "Пиво есть в наличии каждый день", shop_markers
        )
        supply = validate_no_stock_claims("Раки уже в продаже", shop_markers)

        self.assertTrue(any(issue.critical for issue in issues))
        self.assertEqual(
            [issue.code for issue in supply], ["unverified_availability"]
        )
        self.assertEqual(validate_no_stock_claims("Стрижка 950 ₽", salon_markers), [])
        self.assertEqual(validate_no_stock_claims("Пиво есть в наличии", ()), [])

    def test_pressure_language_is_blocked(self) -> None:
        issues = validate_free_slots("Осталось последнее место, успейте записаться!")

        self.assertGreaterEqual(
            sum(1 for issue in issues if issue.code == "pressure_language"), 1
        )

    def test_free_slots_post_is_not_blocked(self) -> None:
        text = (
            "Сегодня есть удобные окна на уходовые процедуры и маникюр. "
            "Запись не обязательна, но рекомендуем уточнить свободное время "
            "у администратора."
        )

        self.assertEqual(validate_free_slots(text), [])

    def test_soon_service_cannot_be_advertised(self) -> None:
        issues = validate_soon_services(
            "Пилинг для лица за 3200 ₽ — записаться можно сегодня",
            ["Пилинг для лица"],
        )

        codes = {issue.code for issue in issues}
        self.assertIn("soon_service_advertised", codes)
        self.assertIn("soon_service_booking", codes)


class FreeSlotsPlanTests(unittest.TestCase):
    def test_free_slots_only_for_salon(self) -> None:
        self.assertEqual(len(build_free_slots(LOCATION_TK, MONDAY, 3)), 3)
        self.assertEqual(build_free_slots(LOCATION_ZH_L, MONDAY, 3), [])

    def test_free_slots_do_not_replace_weekly_frequency(self) -> None:
        slots = build_schedule(LOCATION_TK, MONDAY, 7)
        free_slots = build_free_slots(LOCATION_TK, MONDAY, 7)
        combined = slots + free_slots

        self.assertEqual(validate_plan(combined, LOCATION_TK, MONDAY, 7), [])
        self.assertEqual(
            validate_free_slots_plan(combined, LOCATION_TK, 7), []
        )
        self.assertEqual(
            sum(1 for slot in combined if slot.kind == KIND_POST), 4
        )
        self.assertEqual(
            sum(1 for slot in combined if slot.kind == KIND_STORIES), 3
        )
        self.assertEqual(
            sum(1 for slot in combined if slot.kind == KIND_FREE_SLOTS), 7
        )

    def test_free_slots_plan_is_daily_for_month(self) -> None:
        free_slots = build_free_slots(LOCATION_TK, MONDAY, 30)
        slots = build_schedule(LOCATION_TK, MONDAY, 30) + free_slots

        self.assertEqual(len(free_slots), 30)
        self.assertEqual(validate_free_slots_plan(slots, LOCATION_TK, 30), [])

    def test_missing_free_slots_are_reported(self) -> None:
        slots = build_schedule(LOCATION_TK, MONDAY, 7)

        issues = validate_free_slots_plan(slots, LOCATION_TK, 7)

        self.assertIn("free_slots_missing", {issue.code for issue in issues})


if __name__ == "__main__":
    unittest.main()


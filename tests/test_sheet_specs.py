import unittest

from rag_assistant.knowledge.locations import (
    LOCATION_TK,
    LOCATION_ZH_L,
    LOCATION_ZH_REGION,
    LOCATION_ZH_S,
    LOCATION_ZH_SHARED,
    expand_location_filter,
    hashtag_allowed_for,
    hashtag_geo_hint,
    parse_locations,
)
from rag_assistant.knowledge.sheet_specs import (
    SHEET_SPECS,
    SheetSpec,
    find_spec,
    is_pending_sheet,
)

REAL_SHEETS = (
    "01_Профиль бизнеса",
    "02_Темы и рубрики",
    "04_Банк хештегов",
    "05_CTA и вопросы",
    "07_Акции и новости",
    "09_Прайс Точки красоты",
    "10_Товары Жидкого Хлеба",
)


class FindSpecTests(unittest.TestCase):
    def test_matches_all_seven_real_sheets(self) -> None:
        keys = [find_spec(title).key for title in REAL_SHEETS]

        self.assertEqual(
            keys,
            [
                "profile",
                "topics",
                "hashtags",
                "cta",
                "promotions",
                "price",
                "products",
            ],
        )

    def test_matches_titles_regardless_of_prefix_and_yo(self) -> None:
        self.assertEqual(find_spec("09_Прайс точки красоты").key, "price")
        self.assertEqual(find_spec("ТОВАРЫ ЖИДКОГО ХЛЕБА").key, "products")

    def test_registry_sheets_are_described(self) -> None:
        self.assertEqual(find_spec("11_Реестр публикаций").key, "publications")
        self.assertEqual(find_spec("12_Контент-планы").key, "plans")
        self.assertFalse(is_pending_sheet("11_Реестр публикаций"))

    def test_pending_sheets_are_not_described(self) -> None:
        self.assertIsNone(find_spec("06_Шаблоны постов"))
        self.assertIsNone(find_spec("08_Примеры постов"))
        self.assertTrue(is_pending_sheet("06_Шаблоны постов"))
        self.assertTrue(is_pending_sheet("08_Примеры постов"))
        self.assertFalse(is_pending_sheet("09_Прайс Точки красоты"))

    def test_all_specs_are_unique(self) -> None:
        keys = [spec.key for spec in SHEET_SPECS]

        self.assertEqual(len(keys), len(set(keys)))

    def test_fixed_location_is_required_for_fixed_mode(self) -> None:
        with self.assertRaises(ValueError):
            SheetSpec(
                key="broken",
                title_hint="Сломанный",
                required_columns=("Название",),
                name_column="Название",
                location_mode="fixed",
            )

    def test_unknown_location_mode_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            SheetSpec(
                key="broken",
                title_hint="Сломанный",
                required_columns=("Название",),
                name_column="Название",
                location_mode="magic",
            )


class ParseLocationsTests(unittest.TestCase):
    def test_parses_codes_and_multiple_locations(self) -> None:
        self.assertEqual(parse_locations("TK"), [LOCATION_TK])
        self.assertEqual(parse_locations("ZH_L;ZH_S"), [LOCATION_ZH_L, LOCATION_ZH_S])
        self.assertEqual(parse_locations(" zh_s "), [LOCATION_ZH_S])

    def test_parses_names_from_knowledge_base(self) -> None:
        self.assertEqual(parse_locations("Точка Красоты"), [LOCATION_TK])
        self.assertEqual(
            parse_locations("Жидкий хлеб — Лукьяново"), [LOCATION_ZH_L]
        )
        self.assertEqual(parse_locations("Жидкий хлеб — Скрипово"), [LOCATION_ZH_S])
        self.assertEqual(
            parse_locations("Обе точки; публикация отдельно для каждой"),
            [LOCATION_ZH_SHARED],
        )

    def test_returns_empty_list_for_unknown_value(self) -> None:
        self.assertEqual(parse_locations(""), [])
        self.assertEqual(parse_locations("Все сразу"), [])


class HashtagGeoTests(unittest.TestCase):
    def test_detects_village_and_city_tags(self) -> None:
        self.assertEqual(hashtag_geo_hint("#РазливноеЛукьяново"), LOCATION_ZH_L)
        self.assertEqual(hashtag_geo_hint("#СкриповоРядом"), LOCATION_ZH_S)
        self.assertEqual(hashtag_geo_hint("#БьютиБабушкинская"), LOCATION_TK)
        self.assertEqual(hashtag_geo_hint("#рядомссерпуховом"), LOCATION_ZH_REGION)
        self.assertEqual(hashtag_geo_hint("#крафт"), "")

    def test_village_tags_do_not_leak_between_stores(self) -> None:
        self.assertTrue(hashtag_allowed_for(LOCATION_ZH_L, LOCATION_ZH_L))
        self.assertFalse(hashtag_allowed_for(LOCATION_ZH_L, LOCATION_ZH_S))
        self.assertFalse(hashtag_allowed_for(LOCATION_ZH_S, LOCATION_ZH_L))
        self.assertTrue(hashtag_allowed_for(LOCATION_ZH_REGION, LOCATION_ZH_S))
        self.assertTrue(hashtag_allowed_for(LOCATION_ZH_REGION, LOCATION_ZH_L))
        self.assertFalse(hashtag_allowed_for(LOCATION_ZH_REGION, LOCATION_TK))
        self.assertFalse(hashtag_allowed_for(LOCATION_TK, LOCATION_ZH_L))
        self.assertTrue(hashtag_allowed_for("", LOCATION_TK))

    def test_general_assortment_is_visible_to_both_stores(self) -> None:
        self.assertEqual(
            expand_location_filter(LOCATION_ZH_L),
            [LOCATION_ZH_L, LOCATION_ZH_SHARED],
        )
        self.assertEqual(expand_location_filter(LOCATION_TK), [LOCATION_TK])
        self.assertIsNone(expand_location_filter(None))


if __name__ == "__main__":
    unittest.main()

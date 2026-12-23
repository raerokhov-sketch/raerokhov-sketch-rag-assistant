import unittest

from rag_assistant.knowledge.locations import (
    LOCATION_TK,
    LOCATION_TK_BB,
    LOCATION_TK_BL,
    LOCATION_TK_SHARED,
    LOCATION_ZH_L,
    LOCATION_ZH_REGION,
    LOCATION_ZH_S,
    LOCATION_ZH_SHARED,
    expand_location_filter,
    hashtag_allowed_for,
    hashtag_geo_hint,
    location_matches,
    parse_locations,
)
from rag_assistant.knowledge.sheet_specs import (
    PENDING_SHEET_HINTS,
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

    def test_publication_registry_is_excluded_from_knowledge_index(self) -> None:
        publications = find_spec("11_Реестр публикаций")
        plans = find_spec("12_Контент-планы")

        self.assertIsNotNone(publications)
        self.assertIsNotNone(plans)
        self.assertFalse(publications.index_for_knowledge)
        self.assertTrue(plans.index_for_knowledge)

    def test_style_sheets_are_described_and_indexed(self) -> None:
        templates = find_spec("06_Шаблоны постов")
        examples = find_spec("08_Примеры постов")

        self.assertIsNotNone(templates)
        self.assertIsNotNone(examples)
        self.assertEqual(templates.key, "templates")
        self.assertEqual(examples.key, "examples")
        self.assertTrue(templates.index_for_knowledge)
        self.assertTrue(examples.index_for_knowledge)
        self.assertFalse(is_pending_sheet("06_Шаблоны постов"))
        self.assertFalse(is_pending_sheet("08_Примеры постов"))

    def test_no_pending_style_hints_left(self) -> None:
        self.assertEqual(PENDING_SHEET_HINTS, ())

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

    def test_products_spec_reads_locations_column(self) -> None:
        spec = find_spec("10_Товары Жидкого Хлеба")

        self.assertEqual(spec.locations_column, "Локации")
        self.assertEqual(spec.fixed_location, LOCATION_ZH_SHARED)
        self.assertIsNone(find_spec("09_Прайс Точки красоты").locations_column)

    def test_locations_column_requires_location_aware_mode(self) -> None:
        with self.assertRaises(ValueError):
            SheetSpec(
                key="broken",
                title_hint="Сломанный",
                required_columns=("Название",),
                name_column="Название",
                location_mode="none",
                locations_column="Локации",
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
        self.assertEqual(parse_locations("Точка Красоты"), [LOCATION_TK_SHARED])
        self.assertEqual(
            parse_locations("Точка Красоты Бабушкинская"), [LOCATION_TK_BB]
        )
        self.assertEqual(parse_locations("Точка Красоты Беляево"), [LOCATION_TK_BL])
        self.assertEqual(parse_locations("Беляево"), [LOCATION_TK_BL])
        self.assertEqual(
            parse_locations("Жидкий хлеб — Лукьяново"), [LOCATION_ZH_L]
        )
        self.assertEqual(parse_locations("Жидкий хлеб — Скрипово"), [LOCATION_ZH_S])
        self.assertEqual(
            parse_locations("Обе точки; публикация отдельно для каждой"),
            [LOCATION_ZH_SHARED],
        )

    def test_shared_materials_are_visible_to_both_salons(self) -> None:
        self.assertTrue(location_matches("Точка Красоты", LOCATION_TK_BB))
        self.assertTrue(location_matches("Точка Красоты", LOCATION_TK_BL))
        self.assertTrue(location_matches("TK", LOCATION_TK_BL))
        self.assertTrue(location_matches("TK_BB", LOCATION_TK))
        self.assertFalse(location_matches("TK_BL", LOCATION_TK_BB))
        self.assertFalse(location_matches("Точка Красоты", LOCATION_ZH_L))

    def test_returns_empty_list_for_unknown_value(self) -> None:
        self.assertEqual(parse_locations(""), [])
        self.assertEqual(parse_locations("Все сразу"), [])


class HashtagGeoTests(unittest.TestCase):
    def test_detects_village_and_city_tags(self) -> None:
        self.assertEqual(hashtag_geo_hint("#РазливноеЛукьяново"), LOCATION_ZH_L)
        self.assertEqual(hashtag_geo_hint("#СкриповоРядом"), LOCATION_ZH_S)
        self.assertEqual(hashtag_geo_hint("#БьютиБабушкинская"), LOCATION_TK_BB)
        self.assertEqual(hashtag_geo_hint("#БьютиБеляево"), LOCATION_TK_BL)
        self.assertEqual(hashtag_geo_hint("#МиклухоМаклая"), LOCATION_TK_BL)
        self.assertEqual(hashtag_geo_hint("#Москва"), LOCATION_TK_SHARED)
        self.assertEqual(hashtag_geo_hint("#рядомссерпуховом"), LOCATION_ZH_REGION)
        self.assertEqual(hashtag_geo_hint("#крафт"), "")

    def test_village_tags_do_not_leak_between_stores(self) -> None:
        self.assertTrue(hashtag_allowed_for(LOCATION_ZH_L, LOCATION_ZH_L))
        self.assertFalse(hashtag_allowed_for(LOCATION_ZH_L, LOCATION_ZH_S))
        self.assertFalse(hashtag_allowed_for(LOCATION_ZH_S, LOCATION_ZH_L))
        self.assertTrue(hashtag_allowed_for(LOCATION_ZH_REGION, LOCATION_ZH_S))
        self.assertTrue(hashtag_allowed_for(LOCATION_ZH_REGION, LOCATION_ZH_L))
        self.assertFalse(hashtag_allowed_for(LOCATION_ZH_REGION, LOCATION_TK))
        self.assertFalse(hashtag_allowed_for(LOCATION_TK_BB, LOCATION_ZH_L))
        self.assertTrue(hashtag_allowed_for("", LOCATION_TK))

    def test_salon_branch_tags_do_not_leak(self) -> None:
        self.assertTrue(hashtag_allowed_for(LOCATION_TK_BB, LOCATION_TK_BB))
        self.assertTrue(hashtag_allowed_for(LOCATION_TK_BL, LOCATION_TK_BL))
        # TK — исторический код того же филиала, что и TK_BB.
        self.assertTrue(hashtag_allowed_for(LOCATION_TK_BB, LOCATION_TK))
        self.assertFalse(hashtag_allowed_for(LOCATION_TK_BB, LOCATION_TK_BL))
        self.assertFalse(hashtag_allowed_for(LOCATION_TK_BL, LOCATION_TK_BB))
        # Тег уровня города общий для обеих точек салона.
        self.assertTrue(hashtag_allowed_for(LOCATION_TK_SHARED, LOCATION_TK_BB))
        self.assertTrue(hashtag_allowed_for(LOCATION_TK_SHARED, LOCATION_TK_BL))

    def test_general_assortment_is_visible_to_both_stores(self) -> None:
        self.assertEqual(
            expand_location_filter(LOCATION_ZH_L),
            [LOCATION_ZH_L, LOCATION_ZH_SHARED],
        )
        self.assertEqual(
            expand_location_filter(LOCATION_TK_BB),
            [LOCATION_TK_BB, LOCATION_TK_SHARED, LOCATION_TK],
        )
        self.assertEqual(
            expand_location_filter(LOCATION_TK_BL),
            [LOCATION_TK_BL, LOCATION_TK_SHARED, LOCATION_TK],
        )
        self.assertEqual(
            expand_location_filter(LOCATION_TK),
            [LOCATION_TK, LOCATION_TK_SHARED],
        )
        self.assertIsNone(expand_location_filter(None))


if __name__ == "__main__":
    unittest.main()

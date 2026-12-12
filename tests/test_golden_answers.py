"""Golden-тесты по базе знаний. Требуют сеть и проиндексированную базу.

Запуск: $env:RUN_GOLDEN_TESTS="1"; python -m unittest discover -s tests -p "test_golden*.py"
"""

import os
import unittest

from rag_assistant.knowledge.locations import LOCATION_TK, LOCATION_ZH_L, LOCATION_ZH_S
from rag_assistant.knowledge.search import search_knowledge

RUN_GOLDEN = os.getenv("RUN_GOLDEN_TESTS", "").strip() in {"1", "true", "yes"}

SALON_CASES = (
    ("Сколько стоит женская стрижка длиной до 25 см?", "price", "950"),
    ("Сколько стоит детская стрижка до 7 лет?", "price", "900"),
    ("Сколько стоит глубокое бикини?", "price", "1950"),
    ("Сколько стоит пилинг для лица?", "price", "3200"),
    ("Сколько стоит мелирование всей головы у старшего мастера?", "price", "6800"),
    ("Сколько стоит акция СИСТЕМА СИЯЙ?", "promotions", "6000"),
    ("Какая скидка на первый визит?", "promotions", "20%"),
    ("До скольки работает салон и как записаться?", "profile", "10:00–22:00"),
)

SHOP_CASES = (
    ("Сколько стоит литр безалкогольного пива Старовар?", "products", "228"),
    ("Какие веники для бани есть и сколько стоят?", "products", "700"),
    ("Какие наживки есть для рыбалки?", "products", "Опарыш"),
    ("Сколько стоит опарыш?", "products", "45"),
    ("Что есть из разливных напитков?", "products", "розлив"),
    ("Есть ли живые раки?", "products", "Раки"),
    ("Где находится магазин в Скрипово?", "profile", "Лесная"),
    (
        "Какие акции действуют в Лукьяново?",
        "promotions",
        ("От 3 литров пенного дешевле", "Экономия при предзаказе"),
    ),
)



def _texts(query: str, location_id: str, sheet_key: str) -> str:
    hits = search_knowledge(
        query,
        top_k=5,
        location_id=location_id,
        sheet_key=sheet_key,
        chunk_kind="row",
    )
    return "\n".join(hit.text for hit in hits)


@unittest.skipUnless(RUN_GOLDEN, "нужен RUN_GOLDEN_TESTS=1 и индексированная база")
class SalonGoldenTests(unittest.TestCase):
    def test_salon_questions(self) -> None:
        for question, sheet_key, expected in SALON_CASES:
            with self.subTest(question=question):
                text = _texts(question, LOCATION_TK, sheet_key)
                self.assertIn(expected, text)


@unittest.skipUnless(RUN_GOLDEN, "нужен RUN_GOLDEN_TESTS=1 и индексированная база")
class ShopGoldenTests(unittest.TestCase):
    def test_shop_questions(self) -> None:
        for question, sheet_key, expected in SHOP_CASES:
            location = LOCATION_ZH_S if "Скрипово" in question else LOCATION_ZH_L
            expected_values = (expected,) if isinstance(expected, str) else expected
            with self.subTest(question=question):
                text = _texts(question, location, sheet_key)
                for value in expected_values:
                    self.assertIn(value, text)

    def test_assortment_is_visible_per_locations_column(self) -> None:
        for location in (LOCATION_ZH_L, LOCATION_ZH_S):
            with self.subTest(location=location):
                hits = search_knowledge(
                    "разливное пиво",
                    top_k=3,
                    location_id=location,
                    sheet_key="products",
                    chunk_kind="row",
                )
                self.assertTrue(hits)
                self.assertTrue(
                    all(
                        hit.metadata["location_id"] in {location, "ZH_SHARED"}
                        for hit in hits
                    )
                )

    def test_banya_assortment_is_not_visible_in_other_store(self) -> None:
        for location, expected in ((LOCATION_ZH_L, True), (LOCATION_ZH_S, False)):
            with self.subTest(location=location):
                hits = search_knowledge(
                    "веники для бани",
                    top_k=5,
                    location_id=location,
                    sheet_key="products",
                    chunk_kind="row",
                )
                names = [str(hit.metadata.get("entity_name", "")) for hit in hits]
                has_broom = any("веник" in name.lower() for name in names)
                self.assertEqual(has_broom, expected)


if __name__ == "__main__":
    unittest.main()

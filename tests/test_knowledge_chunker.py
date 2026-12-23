import unittest
from unittest.mock import patch

from rag_assistant.knowledge.chunk_builder import SheetTable, build_sheet_chunks
from rag_assistant.knowledge.locations import LOCATION_TK_BB, LOCATION_TK_SHARED
from rag_assistant.knowledge.sheet_specs import find_spec

SOURCE = "03_База_знаний.xlsx"
REVISION = "rev-1"


def _build(table: SheetTable, title: str):
    spec = find_spec(title)
    assert spec is not None
    return build_sheet_chunks(table, spec, SOURCE, REVISION)


def _price_table() -> SheetTable:
    return SheetTable(
        title="09_Прайс Точки красоты",
        headers=(
            "Статус",
            "Зал",
            "Группа услуг",
            "Название группы/услуги",
            "Мастер",
            "Старший мастер",
        ),
        rows=(
            {
                "Статус": "Активна",
                "Зал": "Парикмахерский",
                "Группа услуг": "Стрижки и укладки",
                "Название группы/услуги": "Женская стрижка (длина до 25 см)",
                "Мастер": "950",
                "Старший мастер": "1050",
                "__row__": "2",
            },
            {
                "Статус": "Активна",
                "Зал": "Косметология'",
                "Группа услуг": "Уходы для лица",
                "Название группы/услуги": 'Пилинг "Лёгкий"',
                "Мастер": "3200",
                "Старший мастер": "",
                "__row__": "3",
            },
            {
                "Статус": "Скоро",
                "Зал": "Косметология",
                "Группа услуг": "Уходы для лица",
                "Название группы/услуги": "Полировка волос'",
                "Мастер": "3700",
                "Старший мастер": "",
                "__row__": "4",
            },
        ),
        first_data_row=2,
    )


class PriceChunksTests(unittest.TestCase):
    def setUp(self) -> None:
        self.build = _build(_price_table(), "09_Прайс Точки красоты")
        self.rows = {
            chunk.metadata["service_name"]: chunk
            for chunk in self.build.chunks
            if chunk.metadata["chunk_kind"] == "row"
        }

    def test_keeps_both_prices_and_metadata(self) -> None:
        chunk = self.rows["Женская стрижка (длина до 25 см)"]

        self.assertIn("Цена: мастер — 950 ₽; старший мастер — 1050 ₽", chunk.text)
        self.assertEqual(chunk.metadata["price_value"], 950)
        self.assertEqual(chunk.metadata["price_senior"], 1050)
        # Прайс салона общий для Бабушкинской и Беляево.
        self.assertEqual(chunk.metadata["location_id"], LOCATION_TK_SHARED)
        self.assertEqual(chunk.metadata["hall"], "Парикмахерский")
        self.assertEqual(chunk.metadata["service_group"], "Стрижки и укладки")
        self.assertTrue(chunk.metadata["is_active"])

    def test_paired_quotes_inside_name_are_kept(self) -> None:
        chunk = self.rows['Пилинг "Лёгкий"']

        self.assertIn('Услуга: Пилинг "Лёгкий".', chunk.text)
        self.assertNotIn("raw_entity_name", chunk.metadata)

    def test_stray_quote_is_fixed_and_raw_value_kept(self) -> None:
        chunk = self.rows["Полировка волос"]

        self.assertNotIn("'", chunk.metadata["entity_name"])
        self.assertEqual(chunk.metadata["raw_entity_name"], "Полировка волос'")

    def test_soon_service_is_not_active_for_ads(self) -> None:
        chunk = self.rows["Полировка волос"]

        self.assertEqual(chunk.metadata["service_status"], "Скоро")
        self.assertFalse(chunk.metadata["is_active"])
        self.assertIn("нельзя подавать как доступную", chunk.text)

    def test_aggregates_are_limited_and_marked(self) -> None:
        aggregates = [
            chunk
            for chunk in self.build.chunks
            if chunk.metadata["chunk_kind"] == "aggregate"
        ]

        self.assertTrue(aggregates)
        for chunk in aggregates:
            self.assertLessEqual(chunk.metadata["item_count"], 12)
            self.assertEqual(chunk.metadata["location_id"], LOCATION_TK_SHARED)
            self.assertIn("Сводка", chunk.text)


class ProductsChunksTests(unittest.TestCase):
    def setUp(self) -> None:
        table = SheetTable(
            title="10_Товары Жидкого Хлеба",
            headers=(
                "Код",
                "Направление ТГ",
                "Производитель",
                "Наименование",
                "Крепость/IBU",
                "Сорт и вкусовые ощущения",
                "Когда и с чем лучше употреблять",
                "Ед. измерения",
                "Розничная цена",
            ),
            rows=(
                {
                    "Код": "НФ-1",
                    "Направление ТГ": "розлив",
                    "Производитель": "Starovar",
                    "Наименование": 'Пиво "ИПА Старовар"',
                    "Крепость/IBU": "~6-7%",
                    "Сорт и вкусовые ощущения": "цитрусово-смолистая горечь",
                    "Когда и с чем лучше употреблять": "Острые блюда, мясо, пицца",
                    "Ед. измерения": "л.",
                    "Розничная цена": "350",
                    "__row__": "2",
                },
                {
                    "Код": "НФ-2",
                    "Направление ТГ": "рыбалка",
                    "Производитель": "",
                    "Наименование": "Опарыш белый",
                    "Крепость/IBU": "",
                    "Сорт и вкусовые ощущения": "",
                    "Когда и с чем лучше употреблять": "",
                    "Ед. измерения": "",
                    "Розничная цена": "45",
                    "__row__": "3",
                },
            ),
            first_data_row=2,
        )
        self.build = _build(table, "10_Товары Жидкого Хлеба")
        self.rows = {
            chunk.metadata["entity_name"]: chunk
            for chunk in self.build.chunks
            if chunk.metadata["chunk_kind"] == "row"
        }

    def test_shared_location_and_product_metadata(self) -> None:
        chunk = self.rows['Пиво "ИПА Старовар"']

        self.assertEqual(chunk.metadata["location_id"], "ZH_SHARED")
        self.assertEqual(chunk.metadata["product_code"], "НФ-1")
        self.assertEqual(chunk.metadata["producer"], "Starovar")
        self.assertEqual(chunk.metadata["unit"], "л.")
        self.assertEqual(chunk.metadata["price_value"], 350)

    def test_pairing_field_stays_internal(self) -> None:
        chunk = self.rows['Пиво "ИПА Старовар"']

        self.assertNotIn("Острые блюда", chunk.text)
        self.assertTrue(chunk.metadata["pairing_internal"])
        self.assertEqual(
            chunk.metadata["pairing_note"], "Острые блюда, мясо, пицца"
        )

    def test_availability_is_not_invented(self) -> None:
        for chunk in self.rows.values():
            self.assertIn("Наличие уточняйте перед поездкой", chunk.text)

    def test_missing_description_is_not_invented(self) -> None:
        chunk = self.rows["Опарыш белый"]

        self.assertNotIn("Производитель:", chunk.text)
        self.assertNotIn("Профиль вкуса:", chunk.text)
        self.assertIn("Цена: 45 ₽.", chunk.text)



class ProductsLocationChunksTests(unittest.TestCase):
    """Колонка «Локации» листа 10: позиция видна только своим точкам."""

    POLICY = """\
schema_version: 1
locations:
  X1: {niche: test, names: ["Тестоград"]}
  X2: {niche: test, names: ["Тестополь"]}
"""

    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        from rag_assistant.knowledge.location_aliases import load_location_index

        self._temporary = tempfile.TemporaryDirectory()
        directory = Path(self._temporary.name)
        (directory / "quality_gate.yaml").write_text(self.POLICY, encoding="utf-8")
        self.index = load_location_index(directory)
        table = SheetTable(
            title="10_Товары Жидкого Хлеба",
            headers=(
                "Код",
                "Направление ТГ",
                "Производитель",
                "Наименование",
                "Ед. измерения",
                "Розничная цена",
                "Наличие",
                "Локации",
            ),
            rows=(
                {
                    "Код": "Т-1",
                    "Направление ТГ": "розлив",
                    "Производитель": "",
                    "Наименование": "Кружка тестовая",
                    "Ед. измерения": "шт.",
                    "Розничная цена": "300",
                    "Наличие": "В наличии",
                    "Локации": "Тестоград, Тестополь",
                    "__row__": "2",
                },
                {
                    "Код": "Т-2",
                    "Направление ТГ": "розлив",
                    "Производитель": "",
                    "Наименование": "Веник тестовый",
                    "Ед. измерения": "шт.",
                    "Розничная цена": "700",
                    "Наличие": "В наличии",
                    "Локации": "Тестоград",
                    "__row__": "3",
                },
                {
                    "Код": "Т-3",
                    "Направление ТГ": "закуска",
                    "Производитель": "",
                    "Наименование": "Уголь тестовый",
                    "Ед. измерения": "кг.",
                    "Розничная цена": "150",
                    "Наличие": "",
                    "Локации": "",
                    "__row__": "4",
                },
                {
                    "Код": "Т-4",
                    "Направление ТГ": "закуска",
                    "Производитель": "",
                    "Наименование": "Шапка тестовая",
                    "Ед. измерения": "шт.",
                    "Розничная цена": "200",
                    "Наличие": "В наличии",
                    "Локации": "Неизвестноград",
                    "__row__": "5",
                },
            ),
            first_data_row=2,
        )
        spec = find_spec("10_Товары Жидкого Хлеба")
        self.build = build_sheet_chunks(
            table, spec, SOURCE, REVISION, location_index=self.index
        )
        self.rows = [
            chunk
            for chunk in self.build.chunks
            if chunk.metadata["chunk_kind"] == "row"
        ]

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _by_name(self, name: str) -> list:
        return [
            chunk
            for chunk in self.rows
            if chunk.metadata["entity_name"] == name
        ]


    def test_product_is_indexed_for_each_listed_location(self) -> None:
        chunks = self._by_name("Кружка тестовая")

        self.assertEqual(
            sorted(chunk.metadata["location_id"] for chunk in chunks), ["X1", "X2"]
        )
        self.assertEqual(len({chunk.id for chunk in chunks}), 2)
        for chunk in chunks:
            self.assertEqual(chunk.metadata["locations_raw"], "Тестоград, Тестополь")
            self.assertEqual(chunk.metadata["location_source"], "column")

    def test_single_location_product_is_not_visible_elsewhere(self) -> None:
        chunks = self._by_name("Веник тестовый")

        self.assertEqual([chunk.metadata["location_id"] for chunk in chunks], ["X1"])

    def test_empty_locations_fall_back_to_shared_with_warning(self) -> None:
        chunks = self._by_name("Уголь тестовый")

        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].metadata["location_id"], "ZH_SHARED")
        self.assertEqual(chunks[0].metadata["location_source"], "fallback_shared")
        self.assertTrue(any("пуста" in warning for warning in self.build.warnings))

    def test_unknown_location_falls_back_to_shared_with_warning(self) -> None:
        chunks = self._by_name("Шапка тестовая")

        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].metadata["location_id"], "ZH_SHARED")
        self.assertTrue(
            any("Неизвестноград" in warning for warning in self.build.warnings)
        )

    def test_availability_column_is_not_used(self) -> None:
        for chunk in self.rows:
            self.assertNotIn("В наличии", chunk.text)
            self.assertIn("Наличие уточняйте перед поездкой", chunk.text)
            self.assertFalse(
                [key for key in chunk.metadata if "stock" in key or "налич" in key]
            )

    def test_location_label_comes_from_policy(self) -> None:
        chunks = self._by_name("Кружка тестовая")
        texts = {chunk.metadata["location_id"]: chunk.text for chunk in chunks}

        self.assertIn("Локация: Тестоград", texts["X1"])
        self.assertIn("Локация: Тестополь", texts["X2"])

    def test_aggregates_are_split_by_location(self) -> None:
        aggregates = [
            chunk
            for chunk in self.build.chunks
            if chunk.metadata["chunk_kind"] == "aggregate"
        ]

        self.assertTrue(aggregates)
        rozliv = [
            chunk
            for chunk in aggregates
            if chunk.metadata.get("category") == "розлив"
        ]
        self.assertEqual(
            {chunk.metadata["location_id"] for chunk in rozliv}, {"X1", "X2"}
        )
        for chunk in aggregates:
            self.assertLessEqual(chunk.metadata["item_count"], 12)
            self.assertIn("Локация: ", chunk.text)
        x2_chunks = [
            chunk for chunk in rozliv if chunk.metadata["location_id"] == "X2"
        ]
        self.assertTrue(x2_chunks)
        for chunk in x2_chunks:
            self.assertNotIn("Веник тестовый", chunk.text)


class PromotionsAndCtaTests(unittest.TestCase):
    def test_valid_until_is_parsed_from_status(self) -> None:
        table = SheetTable(
            title="07_Акции и новости",
            headers=(
                "location_id",
                "Название",
                "Условия",
                "Ограничения",
                "Действует до",
                "Статус",
            ),
            rows=(
                {
                    "location_id": "TK",
                    "Название": "СИСТЕМА СИЯЙ",
                    "Условия": "6000 руб.",
                    "Ограничения": "Не суммируется",
                    "Действует до": "",
                    "Статус": "до 31.12.2027",
                    "__row__": "2",
                },
                {
                    "location_id": "ZH_S",
                    "Название": "Акции отсутствуют",
                    "Условия": "",
                    "Ограничения": "",
                    "Действует до": "",
                    "Статус": "По брифу; не бессрочный факт",
                    "__row__": "3",
                },
                {
                    "location_id": "ZH_L",
                    "Название": "От 3 литров пенного дешевле",
                    "Условия": "Скидка 10%",
                    "Ограничения": "При покупке 3 литров разливного пива",
                    "Действует до": "2027-12-31 00:00:00",
                    "Статус": "Активна",
                    "__row__": "4",
                },
            ),
            first_data_row=2,
        )
        build = _build(table, "07_Акции и новости")
        rows = {
            chunk.metadata["entity_name"]: chunk
            for chunk in build.chunks
            if chunk.metadata["chunk_kind"] == "row"
        }

        self.assertEqual(rows["СИСТЕМА СИЯЙ"].metadata["valid_until"], "2027-12-31")
        self.assertEqual(
            rows["От 3 литров пенного дешевле"].metadata["valid_until"],
            "2027-12-31",
        )
        self.assertIn(
            "Действует до: 31.12.2027",
            rows["От 3 литров пенного дешевле"].text,
        )
        self.assertNotIn("00:00:00", rows["От 3 литров пенного дешевле"].text)
        self.assertTrue(rows["СИСТЕМА СИЯЙ"].metadata["promo_available"])
        self.assertFalse(rows["Акции отсутствуют"].metadata["promo_available"])
        self.assertEqual(rows["Акции отсутствуют"].metadata["location_id"], "ZH_S")

    def test_cta_is_split_by_location(self) -> None:
        table = SheetTable(
            title="05_CTA и вопросы",
            headers=("Ниша", "location_id", "Текст", "Тип"),
            rows=(
                {
                    "Ниша": "Магазин напитков",
                    "location_id": "ZH_L;ZH_S",
                    "Текст": "Напишите в Telegram — уточним наличие",
                    "Тип": "CTA",
                    "__row__": "2",
                },
            ),
            first_data_row=2,
        )
        build = _build(table, "05_CTA и вопросы")
        locations = sorted(chunk.metadata["location_id"] for chunk in build.chunks)

        self.assertEqual(locations, ["ZH_L", "ZH_S"])
        self.assertTrue(all("CTA:" in chunk.text for chunk in build.chunks))


class HashtagsChunksTests(unittest.TestCase):
    def test_hashtags_have_no_location_but_keep_geo_hint(self) -> None:
        table = SheetTable(
            title="04_Банк хештегов",
            headers=("Ниша", "Платформа", "Хештег", "Тип", "Статус"),
            rows=(
                {
                    "Ниша": "Магазин разливных напитков",
                    "Платформа": "Telegram",
                    "Хештег": "#РазливноеЛукьяново",
                    "Тип": "#Локальный",
                    "Статус": "Готов",
                    "__row__": "2",
                },
                {
                    "Ниша": "Салон красоты",
                    "Платформа": "Telegram",
                    "Хештег": "#БьютиМенжинского",
                    "Тип": "#Брендовый",
                    "Статус": "Готов",
                    "__row__": "3",
                },
            ),
            first_data_row=2,
        )
        build = _build(table, "04_Банк хештегов")
        rows = [
            chunk for chunk in build.chunks if chunk.metadata["chunk_kind"] == "row"
        ]

        for chunk in rows:
            self.assertNotIn("location_id", chunk.metadata)
            self.assertEqual(chunk.metadata["platform"], "Telegram")
        hints = sorted(str(chunk.metadata["geo_hint"]) for chunk in rows)
        self.assertEqual(hints, [LOCATION_TK_BB, "ZH_L"])
        self.assertEqual(build.aggregate_chunks, 2)


class ContentHashTests(unittest.TestCase):
    """content_hash считается по итоговому тексту чанка, а не по сырой строке."""

    def _table(self) -> SheetTable:
        return SheetTable(
            title="07_Акции и новости",
            headers=(
                "location_id",
                "Название",
                "Условия",
                "Ограничения",
                "Действует до",
                "Статус",
            ),
            rows=(
                {
                    "location_id": "ZH_L",
                    "Название": "От 3 литров пенного дешевле",
                    "Условия": "Скидка 10%",
                    "Ограничения": "При покупке 3 литров разливного пива",
                    "Действует до": "2027-12-31 00:00:00",
                    "Статус": "Активна",
                    "__row__": "2",
                },
            ),
            first_data_row=2,
        )

    def test_formatting_change_updates_hash_but_not_id(self) -> None:
        original = _build(self._table(), "07_Акции и новости")
        with patch(
            "rag_assistant.knowledge.normalize.format_display_date",
            return_value="31 декабря 2027",
        ):
            reformatted = _build(self._table(), "07_Акции и новости")

        original_chunk = original.chunks[0]
        reformatted_chunk = reformatted.chunks[0]
        self.assertEqual(original_chunk.id, reformatted_chunk.id)
        self.assertNotEqual(original_chunk.text, reformatted_chunk.text)
        self.assertNotEqual(
            original_chunk.metadata["content_hash"],
            reformatted_chunk.metadata["content_hash"],
        )

    def test_identical_chunks_keep_the_same_hash(self) -> None:
        first = _build(self._table(), "07_Акции и новости")
        second = _build(self._table(), "07_Акции и новости")

        self.assertEqual(
            [chunk.metadata["content_hash"] for chunk in first.chunks],
            [chunk.metadata["content_hash"] for chunk in second.chunks],
        )
        self.assertEqual(
            [chunk.id for chunk in first.chunks],
            [chunk.id for chunk in second.chunks],
        )


if __name__ == "__main__":
    unittest.main()


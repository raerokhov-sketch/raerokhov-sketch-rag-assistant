import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

from rag_assistant.knowledge.indexer import index_knowledge
from rag_assistant.knowledge.manifest import load_manifest


def _write_workbook(
    path: Path,
    *,
    price: int = 950,
    include_topics: bool = True,
    product_locations: str = "Тестоград, Тестополь",
) -> None:
    workbook = Workbook()

    profile = workbook.active
    profile.title = "01_Профиль бизнеса"
    profile.append(
        [
            "location_id",
            "Ниша",
            "Название",
            "Адрес",
            "Часы",
            "Телефон",
            "Telegram",
            "Онлайн-запись",
            "Источник",
            "Статус",
        ]
    )
    profile.append(
        [
            "TK",
            "Салон красоты",
            "Точка Красоты",
            "Москва, ул. Менжинского, 27",
            "10:00–22:00",
            "+7(985) 333-08-69",
            "@tochkamenzhinskogo",
            "https://n1411846.yclients.ru",
            "01_Бриф_проекта.docx",
            "Из брифа",
        ]
    )

    topics = workbook.create_sheet("02_Темы и рубрики")
    topics.append(
        [
            "ID",
            "Ниша",
            "location_id",
            "Рубрика",
            "Тема",
            "Формат",
            "Что подготовить или проверить",
            "Статус",
            "Ссылка на макет / изображение",
        ]
    )
    if include_topics:
        topics.append(
            [
                "TK-01",
                "Салон красоты",
                "Точка Красоты",
                "Знакомство",
                "Первый визит в салон",
                "Карусель",
                "Услуги и запись",
                "Идея — требует подготовки",
                "",
            ]
        )
        topics.append(
            [
                "ZH-01",
                "Магазин напитков",
                "Жидкий хлеб — Скрипово",
                "Дача",
                "Список покупок на дачу",
                "Пост",
                "Ассортимент",
                "Идея — требует подготовки",
                "",
            ]
        )

    hashtags = workbook.create_sheet("04_Банк хештегов")
    hashtags.append(["Ниша", "Платформа", "Хештег", "Тип", "Статус"])
    hashtags.append(
        ["Салон красоты", "Telegram", "#БьютиМенжинского", "#Брендовый", "Готов"]
    )
    hashtags.append(
        [
            "Магазин разливных напитков",
            "Telegram",
            "#РазливноеЛукьяново",
            "#Локальный",
            "Готов",
        ]
    )

    cta = workbook.create_sheet("05_CTA и вопросы")
    cta.append(["Ниша", "location_id", "Текст", "Тип"])
    cta.append(["Магазин напитков", "ZH_L;ZH_S", "Уточним наличие", "CTA"])

    promotions = workbook.create_sheet("07_Акции и новости")
    promotions.append(
        ["location_id", "Название", "Условия", "Ограничения", "Действует до", "Статус"]
    )
    promotions.append(
        ["TK", "Первый визит", "Скидка 20%", "Для новых гостей", "", "до 31.12.2027"]
    )
    promotions.append(
        ["ZH_S", "Акции отсутствуют", "", "", "", "По брифу; не бессрочный факт"]
    )

    price_sheet = workbook.create_sheet("09_Прайс Точки красоты")
    price_sheet.append(
        [
            "Статус",
            "Зал",
            "Группа услуг",
            "Название группы/услуги",
            "Мастер",
            "Старший мастер",
        ]
    )
    price_sheet.append(
        [
            "Активна",
            "Парикмахерский",
            "Стрижки и укладки",
            "Женская стрижка (длина до 25 см)",
            price,
            1050,
        ]
    )
    price_sheet.append(
        ["Скоро", "Косметология", "Уходы для лица", "Пилинг для лица", 3200, None]
    )

    products = workbook.create_sheet("10_Товары Жидкого Хлеба")
    products.append(
        [
            "Код",
            "Направление ТГ",
            "Производитель",
            "Наименование",
            "Крепость/IBU",
            "Сорт и вкусовые ощущения",
            "Когда и с чем лучше употреблять",
            "Ед. измерения",
            "Розничная цена",
            "Наличие",
            "Локации",
        ]
    )
    products.append(
        [
            "НФ-1",
            "розлив",
            "Starovar",
            "IPA Starovar",
            "~6-7%",
            "смолистая горечь",
            "Мясо, пицца",
            "л.",
            350,
            "В наличии",
            product_locations,
        ]
    )

    empty = workbook.create_sheet("06_Шаблоны постов")
    empty.append(["ID", "Ниша", "Формат", "Структура", "Ограничения", "Статус"])

    workbook.save(path)


class _FakeCollection:
    def __init__(self) -> None:
        self.ids: list[str] = []
        self.metadatas: list[dict] = []
        self.documents: list[str] = []
        self.upsert_history: list[list[str]] = []
        self.deleted_history: list[list[str]] = []

    def count(self) -> int:
        return len(self.ids)

    def get(self, include=None, where=None, limit=None) -> dict:
        return {
            "ids": list(self.ids),
            "metadatas": [dict(metadata) for metadata in self.metadatas],
        }

    def upsert(self, ids, documents, metadatas, embeddings=None) -> None:
        self.upsert_history.append(list(ids))
        for chunk_id, document, metadata in zip(ids, documents, metadatas):
            if chunk_id in self.ids:
                index = self.ids.index(chunk_id)
                self.metadatas[index] = dict(metadata)
                self.documents[index] = document
            else:
                self.ids.append(chunk_id)
                self.metadatas.append(dict(metadata))
                self.documents.append(document)

    def delete(self, ids) -> None:
        ids = list(ids)
        self.deleted_history.append(ids)
        for chunk_id in ids:
            if chunk_id in self.ids:
                index = self.ids.index(chunk_id)
                del self.ids[index]
                del self.metadatas[index]
                del self.documents[index]


class _EmbedCounter:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.calls = 0

    def __call__(self, texts) -> list[list[float]]:
        self.calls += 1
        self.texts.extend(texts)
        return [[0.1, 0.2, 0.3] for _ in texts]



class IndexKnowledgeTests(unittest.TestCase):
    POLICY = """\
schema_version: 1
locations:
  X1: {niche: test, names: ["Тестоград"]}
  X2: {niche: test, names: ["Тестополь"]}
"""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.root = Path(self._temporary.name)
        self.path = self.root / "knowledge.xlsx"
        self.manifest_path = self.root / "manifest.json"
        self.policy_dir = self.root / "policies"
        self.policy_dir.mkdir()
        (self.policy_dir / "quality_gate.yaml").write_text(
            self.POLICY, encoding="utf-8"
        )
        self.collection = _FakeCollection()
        self.embed = _EmbedCounter()
        _write_workbook(self.path)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _index(self, **kwargs):
        return index_knowledge(
            self.path,
            collection=self.collection,
            manifest_path=self.manifest_path,
            embed=self.embed,
            policy_dir=self.policy_dir,
            **kwargs,
        )

    def test_indexes_all_described_sheets(self) -> None:
        result = self._index()

        self.assertTrue(result.changed)
        self.assertEqual(result.embedded, result.total_chunks)
        self.assertEqual(
            {sheet.sheet_key for sheet in result.sheets},
            {"profile", "topics", "hashtags", "cta", "promotions", "price", "products"},
        )
        self.assertEqual(self.collection.count(), result.total_chunks)

    def test_empty_sheet_is_skipped_with_warning(self) -> None:
        result = self._index()

        self.assertIn("06_Шаблоны постов", result.skipped_sheets)
        self.assertTrue(
            any("06_Шаблоны постов" in warning for warning in result.warnings)
        )

    def test_second_sync_creates_no_embeddings(self) -> None:
        self._index()
        texts_after_first = len(self.embed.texts)

        result = self._index()

        self.assertFalse(result.changed)
        self.assertEqual(result.embedded, 0)
        self.assertEqual(result.unchanged, result.total_chunks)
        self.assertEqual(len(self.embed.texts), texts_after_first)

    def test_formatting_change_reindexes_only_affected_chunks(self) -> None:
        self._index()
        self.collection.upsert_history.clear()
        self.embed.texts.clear()

        with patch(
            "rag_assistant.knowledge.normalize.format_display_date",
            return_value="31 декабря 2027",
        ):
            result = self._index()

        self.assertTrue(result.changed)
        self.assertEqual(result.embedded, 1)
        self.assertEqual(result.unchanged, result.total_chunks - 1)
        self.assertEqual(len(self.collection.upsert_history), 1)
        updated_ids = self.collection.upsert_history[0]
        self.assertEqual(len(updated_ids), 1)
        updated_index = self.collection.ids.index(updated_ids[0])
        updated = self.collection.metadatas[updated_index]
        self.assertEqual(updated["sheet_key"], "promotions")
        self.assertEqual(updated["location_id"], "TK")
        self.assertIn("31 декабря 2027", self.embed.texts[0])

    def test_repeated_sync_after_formatting_change_reports_no_changes(self) -> None:
        self._index()
        with patch(
            "rag_assistant.knowledge.normalize.format_display_date",
            return_value="31 декабря 2027",
        ):
            self._index()
            self.collection.upsert_history.clear()
            self.embed.texts.clear()
            result = self._index()

        self.assertFalse(result.changed)
        self.assertEqual(result.embedded, 0)
        self.assertEqual(result.unchanged, result.total_chunks)
        self.assertEqual(self.embed.texts, [])
        self.assertEqual(self.collection.upsert_history, [])

    def test_changed_row_reindexes_only_its_chunks(self) -> None:
        self._index()
        self.collection.upsert_history.clear()
        self.embed.texts.clear()

        _write_workbook(self.path, price=990)
        result = self._index()

        self.assertTrue(result.changed)
        self.assertEqual(len(self.collection.upsert_history), 1)
        updated = [
            metadata
            for metadata in self.collection.metadatas
            if metadata.get("chunk_kind") == "row"
            and metadata.get("sheet_key") == "price"
            and metadata.get("service_name") == "Женская стрижка (длина до 25 см)"
        ]
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0]["price_value"], 990)
        self.assertEqual(result.embedded, 2)
        self.assertEqual(len(self.embed.texts), 2)

    def test_removed_rows_are_deleted(self) -> None:
        self._index()
        topics_before = [
            chunk_id
            for chunk_id, metadata in zip(self.collection.ids, self.collection.metadatas)
            if metadata.get("sheet_key") == "topics"
        ]
        self.assertTrue(topics_before)

        _write_workbook(self.path, include_topics=False)
        result = self._index()

        self.assertEqual(result.deleted, len(topics_before))
        remaining = [
            chunk_id
            for chunk_id, metadata in zip(self.collection.ids, self.collection.metadatas)
            if metadata.get("sheet_key") == "topics"
        ]
        self.assertEqual(remaining, [])

    def test_products_are_split_by_locations_column(self) -> None:
        self._index()

        products = [
            metadata
            for metadata in self.collection.metadatas
            if metadata.get("sheet_key") == "products"
        ]
        rows = [
            metadata for metadata in products if metadata.get("chunk_kind") == "row"
        ]
        self.assertEqual(sorted(row["location_id"] for row in rows), ["X1", "X2"])
        for row in rows:
            self.assertEqual(row["locations_raw"], "Тестоград, Тестополь")
            self.assertEqual(row["location_source"], "column")

    def test_location_change_reindexes_only_products_chunks(self) -> None:
        self._index()
        self.collection.upsert_history.clear()
        self.collection.deleted_history.clear()
        self.embed.texts.clear()

        _write_workbook(self.path, product_locations="Тестоград")
        result = self._index()

        # Осталась одна строка товара: её метаданные локаций изменились, поэтому
        # переиндексируется только она. Агрегированный чанк X1 по тексту и
        # значимым метаданным не изменился и эмбеддинг не пересоздаёт.
        self.assertEqual(result.embedded, 1)
        self.assertEqual(len(self.collection.deleted_history), 1)
        self.assertEqual(len(self.collection.deleted_history[0]), 2)
        locations = sorted(
            metadata["location_id"]
            for metadata in self.collection.metadatas
            if metadata.get("sheet_key") == "products"
        )
        self.assertEqual(locations, ["X1", "X1"])

    def test_manifest_is_saved(self) -> None:
        result = self._index()

        manifest = load_manifest(self.manifest_path)
        self.assertIsNotNone(manifest)
        self.assertEqual(manifest.knowledge_version, result.knowledge_version)
        self.assertEqual(manifest.total_chunks, result.total_chunks)

    def test_force_reindex_ignores_manifest_version(self) -> None:
        self._index()

        result = self._index(force=True)

        self.assertTrue(result.changed)
        self.assertEqual(result.embedded, result.total_chunks)


if __name__ == "__main__":
    unittest.main()


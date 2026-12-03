import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook

from rag_assistant.content.duplicates import (
    EMPTY_REGISTRY_WARNING,
    PublicationCandidate,
    find_duplicates,
    recent_topics,
)
from rag_assistant.content.registry import ContentRegistry, Publication
from rag_assistant.content.registry_import import (
    import_plans,
    import_publications,
    prune_publications,
    read_sheet_records,
)


def _publication(
    topic: str,
    *,
    post_id: str = "p1",
    published_at: str | None = None,
    title: str = "",
    cta: str = "",
    hashtags: str = "",
    location_id: str = "TK",
    format: str = "Пост",
) -> Publication:
    return Publication(
        post_id=post_id,
        published_at=published_at or date.today().isoformat(),
        location_id=location_id,
        platform="Telegram",
        format=format,
        topic=topic,
        title=title,
        cta=cta,
        hashtags=hashtags,
    )


class RegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.registry = ContentRegistry(
            Path(self._temporary.name) / "registry.sqlite3"
        )

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_empty_registry(self) -> None:
        self.assertTrue(self.registry.is_empty())
        self.assertEqual(self.registry.publications(), [])

    def test_add_publication_is_idempotent(self) -> None:
        publication = _publication("Уход за волосами зимой")

        self.assertTrue(self.registry.add_publication(publication))
        self.assertFalse(self.registry.add_publication(publication))
        self.assertEqual(len(self.registry.publications()), 1)

    def test_publications_since_filters_by_date(self) -> None:
        self.registry.add_publication(_publication("Свежая тема", post_id="new"))
        self.registry.add_publication(
            _publication(
                "Старая тема",
                post_id="old",
                published_at=(date.today() - timedelta(days=60)).isoformat(),
            )
        )

        recent = self.registry.publications_since(days=30)

        self.assertEqual([item.topic for item in recent], ["Свежая тема"])

    def test_plans_are_stored_once(self) -> None:
        items = [(1, "2026-12-01", "Пост", "Тема")]

        self.assertTrue(
            self.registry.add_plan("plan-1", "TK", "2026-12-01", "2026-12-07", items)
        )
        self.assertFalse(
            self.registry.add_plan("plan-1", "TK", "2026-12-01", "2026-12-07", items)
        )
        self.assertEqual(len(self.registry.plans()), 1)

    def test_publications_with_unparsed_date_are_included(self) -> None:
        self.registry.add_publication(
            _publication("Тема без даты", published_at="пусто")
        )

        recent = self.registry.publications_since(days=30)

        self.assertEqual([item.topic for item in recent], ["Тема без даты"])

    def test_clear_removes_everything(self) -> None:
        self.registry.add_publication(_publication("Тема"))

        self.registry.clear()

        self.assertTrue(self.registry.is_empty())


class DuplicateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.registry = ContentRegistry(
            Path(self._temporary.name) / "registry.sqlite3"
        )

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_same_topic_within_30_days_is_duplicate(self) -> None:
        self.registry.add_publication(_publication("Уход за волосами зимой"))

        matches = find_duplicates(
            [PublicationCandidate(topic="Уход за волосами зимой")],
            self.registry,
        )

        self.assertEqual(len(matches), 1)
        self.assertIn("та же тема", matches[0].reason)

    def test_old_publication_is_not_duplicate(self) -> None:
        self.registry.add_publication(
            _publication(
                "Уход за волосами зимой",
                published_at=(date.today() - timedelta(days=60)).isoformat(),
            )
        )

        matches = find_duplicates(
            [PublicationCandidate(topic="Уход за волосами зимой")],
            self.registry,
        )

        self.assertEqual(matches, [])

    def test_same_cta_and_hashtags_are_detected(self) -> None:
        self.registry.add_publication(
            _publication(
                "Совершенно другая тема",
                cta="Запишитесь в Telegram",
                hashtags="#БьютиМенжинского #СалонКрасотыМосква",
            )
        )

        cta_matches = find_duplicates(
            [PublicationCandidate(topic="Новая тема", cta="Запишитесь в Telegram")],
            self.registry,
        )
        hashtag_matches = find_duplicates(
            [
                PublicationCandidate(
                    topic="Другая тема",
                    hashtags=("#БьютиМенжинского", "#СалонКрасотыМосква"),
                )
            ],
            self.registry,
        )

        self.assertTrue(cta_matches)
        self.assertTrue(hashtag_matches)

    def test_recent_topics_returns_unique_list(self) -> None:
        self.registry.add_publication(_publication("Тема А", post_id="a"))
        self.registry.add_publication(_publication("Тема Б", post_id="b"))
        self.registry.add_publication(_publication("Тема А", post_id="c"))

        topics = recent_topics(self.registry)

        self.assertEqual(topics, ["Тема А", "Тема Б"])

    def test_empty_registry_warning_text(self) -> None:
        self.assertIn("повторы не гарантируются", EMPTY_REGISTRY_WARNING)



class RegistryImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.path = Path(self._temporary.name) / "knowledge.xlsx"
        workbook = Workbook()
        publications = workbook.active
        publications.title = "11_Реестр публикаций"
        publications.append(
            [
                "publication_id", "date", "location_id", "platform", "format",
                "topic", "title", "text", "hashtags", "cta",
                "visual_description", "status", "source_mode", "created_at",
                "published_at", "content_hash", "notes",
            ]
        )
        publications.append(
            [
                "test-001", "пусто", "TK", "Telegram", "Пост",
                "Тестовая публикация", "Тестовый заголовок", "", "", "",
                "", "draft", "draft", "", "пусто", "", "",
            ]
        )
        plans = workbook.create_sheet("12_Контент-планы")
        plans.append(
            [
                "plan_id", "location_id", "period_start", "period_end", "date",
                "day_of_week", "format", "topic", "idea", "free_slots",
                "status", "publication_id", "notes",
            ]
        )
        plans.append(
            [
                "plan-test", "TK", "2026-12-01", "2026-12-07", "2026-12-01",
                "Вторник", "Пост", "Тестовая тема плана", "", "",
                "draft", "", "",
            ]
        )
        workbook.save(self.path)
        self.registry = ContentRegistry(
            Path(self._temporary.name) / "registry.sqlite3"
        )

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_reads_records_by_header(self) -> None:
        records = read_sheet_records(self.path, "publications")

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["publication_id"], "test-001")
        self.assertEqual(records[0]["topic"], "Тестовая публикация")

    def test_imports_publication_and_plan(self) -> None:
        publications = import_publications(self.path, self.registry)
        plans = import_plans(self.path, self.registry)

        self.assertEqual(publications, 1)
        self.assertEqual(plans, 1)
        self.assertFalse(self.registry.is_empty())
        self.assertEqual(self.registry.publications()[0].post_id, "test-001")
        self.assertEqual(len(self.registry.plans()), 1)

    def test_imported_publication_is_found_by_antirepeat(self) -> None:
        import_publications(self.path, self.registry)

        matches = find_duplicates(
            [PublicationCandidate(topic="Тестовая публикация")],
            self.registry,
        )

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].publication.post_id, "test-001")

    def test_repeated_import_is_idempotent(self) -> None:
        import_publications(self.path, self.registry)
        second = import_publications(self.path, self.registry)

        self.assertEqual(second, 0)
        self.assertEqual(len(self.registry.publications()), 1)

    def test_prune_removes_publications_missing_from_sheet(self) -> None:
        import_publications(self.path, self.registry)
        self.assertEqual(len(self.registry.publications()), 1)

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "11_Реестр публикаций"
        sheet.append(
            [
                "publication_id", "date", "location_id", "platform", "format",
                "topic", "title", "text", "hashtags", "cta",
                "visual_description", "status", "source_mode", "created_at",
                "published_at", "content_hash", "notes",
            ]
        )
        workbook.save(self.path)

        removed = prune_publications(self.path, self.registry)

        self.assertEqual(removed, 1)
        self.assertTrue(self.registry.is_empty())

    def test_prune_keeps_manual_publications(self) -> None:
        self.registry.add_publication(_publication("Ручная тема", post_id="manual-1"))

        removed = prune_publications(self.path, self.registry)

        self.assertEqual(removed, 0)
        self.assertEqual(len(self.registry.publications()), 1)

    def test_mark_imported_allows_prune_for_legacy_rows(self) -> None:
        self.registry.add_publication(_publication("Легаси", post_id="test-001"))

        import_publications(self.path, self.registry)

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "11_Реестр публикаций"
        sheet.append(
            [
                "publication_id", "date", "location_id", "platform", "format",
                "topic", "title", "text", "hashtags", "cta",
                "visual_description", "status", "source_mode", "created_at",
                "published_at", "content_hash", "notes",
            ]
        )
        workbook.save(self.path)

        removed = prune_publications(self.path, self.registry)

        self.assertEqual(removed, 1)
        self.assertTrue(self.registry.is_empty())


if __name__ == "__main__":
    unittest.main()

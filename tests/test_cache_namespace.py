import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from rag_assistant.cache import (
    DEFAULT_NAMESPACE,
    LEGACY_NAMESPACE,
    SQLiteAnswerCache,
)


class CacheNamespaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.path = Path(self._temporary.name) / "answers.sqlite3"
        self.cache = SQLiteAnswerCache(self.path)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_namespaces_are_isolated(self) -> None:
        self.cache.put("Вопрос", "Ответ TK", namespace="knowledge-v1|TK")

        self.assertEqual(
            self.cache.get("Вопрос", namespace="knowledge-v1|TK"), "Ответ TK"
        )
        self.assertIsNone(self.cache.get("Вопрос", namespace="knowledge-v1|ZH_L"))
        self.assertIsNone(self.cache.get("Вопрос"))

    def test_default_namespace_is_used_without_argument(self) -> None:
        self.cache.put("Вопрос", "Ответ")

        self.assertEqual(
            self.cache.get("Вопрос", namespace=DEFAULT_NAMESPACE), "Ответ"
        )

    def test_new_knowledge_version_does_not_reuse_old_answer(self) -> None:
        self.cache.put("Сколько стоит стрижка?", "950 ₽", namespace="v1|TK")

        self.assertIsNone(self.cache.get("Сколько стоит стрижка?", namespace="v2|TK"))
        self.cache.put("Сколько стоит стрижка?", "990 ₽", namespace="v2|TK")
        self.assertEqual(
            self.cache.get("Сколько стоит стрижка?", namespace="v2|TK"), "990 ₽"
        )
        self.assertEqual(
            self.cache.get("Сколько стоит стрижка?", namespace="v1|TK"), "950 ₽"
        )

    def test_clear_one_namespace_keeps_others(self) -> None:
        self.cache.put("Вопрос", "Ответ TK", namespace="v1|TK")
        self.cache.put("Вопрос", "Ответ ZH", namespace="v1|ZH_L")

        self.cache.clear("v1|TK")

        self.assertIsNone(self.cache.get("Вопрос", namespace="v1|TK"))
        self.assertEqual(self.cache.get("Вопрос", namespace="v1|ZH_L"), "Ответ ZH")

    def test_statistics_can_be_limited_to_namespace(self) -> None:
        self.cache.put("Вопрос", "Ответ TK", namespace="v1|TK")
        self.cache.put("Вопрос", "Ответ ZH", namespace="v1|ZH_L")

        self.assertEqual(self.cache.get_statistics().entry_count, 2)
        self.assertEqual(
            self.cache.get_statistics(namespace="v1|TK").entry_count, 1
        )

    def test_legacy_answers_are_migrated(self) -> None:
        legacy_path = Path(self._temporary.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy_path)) as connection:
            with connection:
                connection.execute(
                    """
                    CREATE TABLE answers (
                        question TEXT PRIMARY KEY,
                        answer TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    "INSERT INTO answers (question, answer) VALUES (?, ?)",
                    ("Старый вопрос", "Старый ответ"),
                )

        cache = SQLiteAnswerCache(legacy_path)

        self.assertEqual(
            cache.get("Старый вопрос", namespace=LEGACY_NAMESPACE), "Старый ответ"
        )
        self.assertIsNone(cache.get("Старый вопрос"))


if __name__ == "__main__":
    unittest.main()

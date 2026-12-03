"""SQLite-кеш ответов на вопросы."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .config import PROJECT_ROOT

DEFAULT_CACHE_PATH = PROJECT_ROOT / "storage" / "cache" / "answers.sqlite3"
DEFAULT_NAMESPACE = "default"
LEGACY_NAMESPACE = "legacy"


@dataclass(frozen=True)
class CacheStatistics:
    entry_count: int
    hits: int
    misses: int
    hit_rate: float
    database_size_bytes: int


def _normalize_question(question: str) -> str:
    normalized = " ".join(question.split())
    if not normalized:
        raise ValueError("Вопрос не должен быть пустым.")
    return normalized


class SQLiteAnswerCache:
    """Хранит готовые ответы по namespace и нормализованному тексту вопроса.

    Namespace позволяет разделять кеш по версии базы знаний, версии промпта
    и локации: при изменении любого из них старые ответы не используются.
    """

    def __init__(
        self,
        database_path: Path = DEFAULT_CACHE_PATH,
        namespace: str = DEFAULT_NAMESPACE,
    ) -> None:
        self.database_path = Path(database_path)
        self.namespace = namespace or DEFAULT_NAMESPACE
        self._hits = 0
        self._misses = 0
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database_path)) as connection:
            with connection:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS answers_v2 (
                        namespace TEXT NOT NULL,
                        question TEXT NOT NULL,
                        answer TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (namespace, question)
                    )
                    """
                )
                self._migrate_legacy_answers(connection)

    @staticmethod
    def _migrate_legacy_answers(connection: sqlite3.Connection) -> None:
        """Переносит ответы старой таблицы ``answers`` в namespace ``legacy``."""
        legacy_table = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='answers'"
        ).fetchone()
        if legacy_table is None:
            return
        connection.execute(
            """
            INSERT OR IGNORE INTO answers_v2 (namespace, question, answer, created_at)
            SELECT ?, question, answer, created_at FROM answers
            """,
            (LEGACY_NAMESPACE,),
        )

    def get(self, question: str, namespace: str | None = None) -> str | None:
        normalized_question = _normalize_question(question)
        with closing(sqlite3.connect(self.database_path)) as connection:
            row = connection.execute(
                "SELECT answer FROM answers_v2 WHERE namespace = ? AND question = ?",
                (namespace or self.namespace, normalized_question),
            ).fetchone()
        if row is None:
            self._misses += 1
        else:
            self._hits += 1
        return None if row is None else str(row[0])

    def put(self, question: str, answer: str, namespace: str | None = None) -> None:
        normalized_question = _normalize_question(question)
        if not answer.strip():
            raise ValueError("Нельзя сохранить пустой ответ в кеш.")

        with closing(sqlite3.connect(self.database_path)) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO answers_v2 (namespace, question, answer)
                    VALUES (?, ?, ?)
                    ON CONFLICT(namespace, question) DO UPDATE SET
                        answer = excluded.answer,
                        created_at = CURRENT_TIMESTAMP
                    """,
                    (namespace or self.namespace, normalized_question, answer),
                )

    def clear(self, namespace: str | None = None) -> None:
        """Удаляет ответы одного namespace или весь кеш."""
        with closing(sqlite3.connect(self.database_path)) as connection:
            with connection:
                if namespace is None:
                    connection.execute("DELETE FROM answers_v2")
                else:
                    connection.execute(
                        "DELETE FROM answers_v2 WHERE namespace = ?", (namespace,)
                    )

    def get_statistics(self, namespace: str | None = None) -> CacheStatistics:
        """Возвращает размер кеша и счётчики обращений текущего экземпляра."""
        with closing(sqlite3.connect(self.database_path)) as connection:
            if namespace is None:
                entry_count = int(
                    connection.execute("SELECT COUNT(*) FROM answers_v2").fetchone()[0]
                )
            else:
                entry_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM answers_v2 WHERE namespace = ?",
                        (namespace,),
                    ).fetchone()[0]
                )
        total_requests = self._hits + self._misses
        return CacheStatistics(
            entry_count=entry_count,
            hits=self._hits,
            misses=self._misses,
            hit_rate=self._hits / total_requests if total_requests else 0.0,
            database_size_bytes=self.database_path.stat().st_size,
        )


"""Локальный реестр публикаций и контент-планов (SQLite).

Схема совместима с будущими листами «11_Реестр публикаций» и
«12_Контент-планы»: локальная база работает без сети и не пишет в Google Sheets.
"""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from ..config import PROJECT_ROOT

DEFAULT_REGISTRY_PATH = PROJECT_ROOT / "storage" / "registry" / "registry.sqlite3"


@dataclass(frozen=True)
class Publication:
    """Строка реестра публикаций."""

    post_id: str
    published_at: str
    location_id: str
    platform: str
    format: str
    topic: str
    title: str
    cta: str
    hashtags: str
    status: str = "Готов к проверке"
    source: str = "manual"
    post_format: str = "post"

    def published_date(self) -> date | None:
        try:
            return datetime.fromisoformat(self.published_at).date()
        except ValueError:
            return None


class ContentRegistry:
    """Хранит историю публикаций и контент-планов локально."""

    def __init__(self, database_path: Path = DEFAULT_REGISTRY_PATH) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._create_schema()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.database_path)

    def _create_schema(self) -> None:
        with closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS publications (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        post_id TEXT NOT NULL UNIQUE,
                        published_at TEXT NOT NULL,
                        location_id TEXT NOT NULL,
                        platform TEXT NOT NULL DEFAULT '',
                        format TEXT NOT NULL DEFAULT '',
                        topic TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL DEFAULT '',
                        cta TEXT NOT NULL DEFAULT '',
                        hashtags TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'Готов к проверке',
                        source TEXT NOT NULL DEFAULT 'manual',
                        post_format TEXT NOT NULL DEFAULT 'post',
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                columns = {
                    row[1]
                    for row in connection.execute(
                        "PRAGMA table_info(publications)"
                    ).fetchall()
                }
                if "source" not in columns:
                    connection.execute(
                        "ALTER TABLE publications ADD COLUMN "
                        "source TEXT NOT NULL DEFAULT 'manual'"
                    )
                if "post_format" not in columns:
                    connection.execute(
                        "ALTER TABLE publications ADD COLUMN "
                        "post_format TEXT NOT NULL DEFAULT 'post'"
                    )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS content_plans (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        plan_id TEXT NOT NULL,
                        location_id TEXT NOT NULL,
                        period_start TEXT NOT NULL,
                        period_end TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        status TEXT NOT NULL DEFAULT 'Готов к проверке',
                        UNIQUE (plan_id, location_id, period_start)
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS plan_items (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        plan_id TEXT NOT NULL,
                        item_no INTEGER NOT NULL,
                        item_date TEXT NOT NULL,
                        format TEXT NOT NULL DEFAULT '',
                        topic TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'Готов к проверке'
                    )
                    """
                )

    # --- реестр публикаций ------------------------------------------------

    def add_publication(self, publication: Publication) -> bool:
        """Добавляет публикацию; False, если такой post_id уже есть."""
        with closing(self._connect()) as connection:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT OR IGNORE INTO publications (
                        post_id, published_at, location_id, platform, format,
                        topic, title, cta, hashtags, status, source, post_format
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        publication.post_id,
                        publication.published_at,
                        publication.location_id,
                        publication.platform,
                        publication.format,
                        publication.topic,
                        publication.title,
                        publication.cta,
                        publication.hashtags,
                        publication.status,
                        publication.source,
                        publication.post_format,
                    ),
                )
        return cursor.rowcount > 0

    def publications(self, limit: int = 200) -> list[Publication]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT post_id, published_at, location_id, platform, format,
                       topic, title, cta, hashtags, status, source, post_format
                FROM publications
                ORDER BY published_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [Publication(*row) for row in rows]

    def publications_since(
        self,
        days: int = 30,
        limit: int = 500,
    ) -> list[Publication]:
        """Публикации за период; если дата не распознана, берётся дата записи.

        Строка с некорректной датой публикации не должна выпадать из
        антиповторов: считаем её недавно добавленной.
        """
        since = (date.today() - timedelta(days=days)).isoformat()
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT post_id, published_at, location_id, platform, format,
                       topic, title, cta, hashtags, status, source, post_format
                FROM publications
                WHERE COALESCE(date(published_at), date(created_at)) >= ?
                ORDER BY published_at DESC, id DESC
                LIMIT ?
                """,
                (since, limit),
            ).fetchall()
        return [Publication(*row) for row in rows]

    def delete_publications_not_in(self, post_ids: set[str]) -> int:
        """Удаляет импортированные из Sheets записи, которых больше нет в листе.

        Ручные записи (source='manual') не затрагиваются.
        """
        with closing(self._connect()) as connection:
            with connection:
                rows = connection.execute(
                    "SELECT post_id FROM publications WHERE source = 'sheet'"
                ).fetchall()
                stale = [row[0] for row in rows if row[0] not in post_ids]
                if stale:
                    connection.executemany(
                        "DELETE FROM publications WHERE post_id = ?",
                        [(post_id,) for post_id in stale],
                    )
        return len(stale)

    def mark_imported(self, post_ids: set[str]) -> int:
        """Помечает записи как импортированные из листа.

        Нужно для баз, созданных до появления колонки ``source``: строка
        с тем же ID могла остаться с признаком ``manual``.
        """
        ids = [post_id for post_id in post_ids if post_id]
        if not ids:
            return 0
        with closing(self._connect()) as connection:
            with connection:
                cursor = connection.executemany(
                    "UPDATE publications SET source = 'sheet' WHERE post_id = ?",
                    [(post_id,) for post_id in ids],
                )
        return cursor.rowcount or 0

    def is_empty(self) -> bool:
        with closing(self._connect()) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM publications"
            ).fetchone()[0]
        return int(count) == 0

    # --- контент-планы ----------------------------------------------------

    def add_plan(
        self,
        plan_id: str,
        location_id: str,
        period_start: str,
        period_end: str,
        items: list[tuple[int, str, str, str]],
    ) -> bool:
        """Сохраняет контент-план и его строки; False при дубликате плана."""
        with closing(self._connect()) as connection:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT OR IGNORE INTO content_plans (
                        plan_id, location_id, period_start, period_end
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (plan_id, location_id, period_start, period_end),
                )
                if cursor.rowcount == 0:
                    return False
                connection.executemany(
                    """
                    INSERT INTO plan_items (
                        plan_id, item_no, item_date, format, topic
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (plan_id, item_no, item_date, item_format, topic)
                        for item_no, item_date, item_format, topic in items
                    ],
                )
        return True

    def plans(self, limit: int = 20) -> list[dict]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT plan_id, location_id, period_start, period_end, status
                FROM content_plans
                ORDER BY period_start DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "plan_id": row[0],
                "location_id": row[1],
                "period_start": row[2],
                "period_end": row[3],
                "status": row[4],
            }
            for row in rows
        ]

    def clear(self) -> None:
        with closing(self._connect()) as connection:
            with connection:
                connection.execute("DELETE FROM publications")
                connection.execute("DELETE FROM plan_items")
                connection.execute("DELETE FROM content_plans")


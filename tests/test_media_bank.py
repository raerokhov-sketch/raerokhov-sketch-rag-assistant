import hashlib
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from rag_assistant.content.media_bank import (
    DEFAULT_LIMIT,
    MediaEntry,
    MediaIndex,
    MediaLink,
    MediaResolver,
    format_media_inspection,
    format_media_sync,
    load_media_index,
    parse_drive_links,
)
from rag_assistant.drive.models import DownloadedFile, DriveItem
from rag_assistant.drive.public_provider import DriveAccessDenied, DriveNotFound
from rag_assistant.knowledge.locations import LOCATION_TK_SHARED

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-png-body"

MEDIA_HEADERS = [
    "ID",
    "Локация",
    "Рубрика",
    "Тема/ключевые слова",
    "Формат",
    "Ссылка на папку/файл",
    "Приоритет",
    "Статус",
    "Подпись",
]
TOPICS_HEADERS = [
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


def _write_registry(path: Path, media_rows=(), topic_rows=()) -> None:
    workbook = Workbook()
    media_sheet = workbook.active
    media_sheet.title = "13_Медиабанк"
    media_sheet.append(MEDIA_HEADERS)
    for row in media_rows:
        media_sheet.append(list(row))
    topics_sheet = workbook.create_sheet("02_Темы и рубрики")
    topics_sheet.append(TOPICS_HEADERS)
    for row in topic_rows:
        topics_sheet.append(list(row))
    workbook.save(path)


def _downloaded(content: bytes) -> DownloadedFile:
    return DownloadedFile(
        content=content,
        sha256=hashlib.sha256(content).hexdigest(),
        content_type="image/png",
    )


class FakeDriveProvider:
    """Фейковый провайдер Диска: никаких сетевых вызовов."""

    def __init__(
        self,
        folders: dict[str, list[DriveItem]] | None = None,
        files: dict[str, bytes] | None = None,
    ) -> None:
        self.folders = folders or {}
        self.files = files or {}
        self.list_calls: list[str] = []
        self.download_calls: list[str] = []
        self.list_error: Exception | None = None
        self.download_errors: dict[str, Exception] = {}

    def list_children(self, folder_id: str) -> list[DriveItem]:
        self.list_calls.append(folder_id)
        if self.list_error is not None:
            raise self.list_error
        if folder_id not in self.folders:
            raise DriveNotFound(f"Папка {folder_id} не найдена")
        return list(self.folders[folder_id])

    def download_binary(self, file_id: str) -> DownloadedFile:
        self.download_calls.append(file_id)
        error = self.download_errors.get(file_id)
        if error is not None:
            raise error
        if file_id not in self.files:
            raise DriveAccessDenied(f"Файл {file_id} закрыт")
        return _downloaded(self.files[file_id])


class ParseDriveLinksTests(unittest.TestCase):
    def test_parses_file_folder_and_open_links(self) -> None:
        text = (
            "https://drive.google.com/file/d/1VEEa3eSy5ErYJ52KywmwyFVY03dHXVd8/view?usp=drive_link, \n"
            "https://drive.google.com/drive/folders/1AaBbCcDdEeFfGg?usp=sharing\n"
            "https://drive.google.com/open?id=1OoPpQqRrSsTtUuVv"
        )

        links = parse_drive_links(text)

        self.assertEqual(
            [(link.kind, link.file_id) for link in links],
            [
                ("file", "1VEEa3eSy5ErYJ52KywmwyFVY03dHXVd8"),
                ("folder", "1AaBbCcDdEeFfGg"),
                ("unknown", "1OoPpQqRrSsTtUuVv"),
            ],
        )

    def test_parses_uc_link_and_deduplicates(self) -> None:
        url = "https://drive.google.com/uc?export=download&id=1FileId123"
        links = parse_drive_links(f"{url}; {url}")

        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].kind, "file")
        self.assertEqual(links[0].file_id, "1FileId123")

    def test_ignores_other_links_and_empty_cells(self) -> None:
        self.assertEqual(parse_drive_links(""), ())
        self.assertEqual(parse_drive_links("https://example.com/file/d/123"), ())


class LoadMediaIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.path = Path(self._temporary.name) / "03_База_знаний.xlsx"

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_reads_media_sheet_and_topics_links(self) -> None:
        _write_registry(
            self.path,
            media_rows=[
                (
                    "M-01",
                    "Точка Красоты",
                    "Свободные слоты",
                    "Свободные окна на сегодня",
                    "Сторис-серия",
                    "https://drive.google.com/drive/folders/1FolderTK",
                    5,
                    "Активно",
                    "Шаблон окошек",
                ),
                (
                    "M-02",
                    "Точка Красоты",
                    "Стрижки",
                    "Женская стрижка",
                    "Пост",
                    "https://drive.google.com/file/d/1FileTK/view?usp=drive_link",
                    1,
                    "Активно",
                    "",
                ),
                (
                    "M-03",
                    "Точка Красоты",
                    "Архив",
                    "Старая тема",
                    "Пост",
                    "https://drive.google.com/file/d/1Archived/view",
                    0,
                    "Архив",
                    "",
                ),
                (
                    "M-04",
                    "Точка Красоты",
                    "Стрижки",
                    "Без ссылки",
                    "Пост",
                    "",
                    0,
                    "Активно",
                    "",
                ),
            ],
            topic_rows=[
                (
                    "TK-28",
                    "Салон красоты",
                    "Точка Красоты",
                    "Спецпредложения",
                    "Что входит в систему",
                    "Карусель",
                    "Проверить условия",
                    "Идея — требует подготовки",
                    "https://drive.google.com/file/d/1Carousel/view?usp=drive_link",
                ),
                (
                    "TK-05",
                    "Салон красоты",
                    "Точка Красоты",
                    "Свободные слоты",
                    "Какие окна доступны сегодня",
                    "Сторис",
                    "Подтверждённые окна",
                    "Идея — требует подготовки",
                    "",
                ),
            ],
        )

        index = load_media_index(self.path)

        self.assertEqual(len(index.entries), 3)
        by_id = {entry.entry_id: entry for entry in index.entries}
        self.assertEqual(by_id["M-01"].location_ids, (LOCATION_TK_SHARED,))
        self.assertEqual(by_id["M-01"].links[0].kind, "folder")
        self.assertEqual(by_id["M-01"].priority, 5)
        self.assertEqual(by_id["M-01"].caption, "Шаблон окошек")
        self.assertEqual(by_id["M-01"].source_sheet, "13_Медиабанк")
        self.assertEqual(by_id["M-02"].links[0].kind, "file")
        self.assertNotIn("M-03", by_id)
        self.assertNotIn("M-04", by_id)
        self.assertIn("TK-28", by_id)
        self.assertEqual(by_id["TK-28"].format_name, "Карусель")
        self.assertEqual(by_id["TK-28"].links[0].file_id, "1Carousel")
        self.assertNotIn("TK-05", by_id)

    def test_warns_about_unknown_location_and_missing_file(self) -> None:
        _write_registry(
            self.path,
            media_rows=[
                (
                    "M-10",
                    "Неизвестный город",
                    "",
                    "",
                    "",
                    "https://drive.google.com/file/d/1AnyFile/view",
                    0,
                    "Активно",
                    "",
                )
            ],
        )

        index = load_media_index(self.path)

        self.assertEqual(len(index.entries), 1)
        self.assertEqual(index.entries[0].location_ids, ())
        self.assertTrue(
            any("не распознана" in warning for warning in index.warnings)
        )

    def test_missing_file_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_media_index(Path(self._temporary.name) / "nope.xlsx")

    def test_inspection_report_lists_entries_and_warnings(self) -> None:
        _write_registry(
            self.path,
            media_rows=[
                (
                    "M-01",
                    "Точка Красоты",
                    "Свободные слоты",
                    "",
                    "Сторис-серия",
                    "https://drive.google.com/drive/folders/1FolderTK",
                    0,
                    "Активно",
                    "Шаблон",
                )
            ],
        )
        index = load_media_index(self.path)

        report = format_media_inspection(index)

        self.assertIn("Записей со ссылками: 1", report)
        self.assertIn("M-01", report)
        self.assertIn("folder:1FolderTK", report)
        self.assertIn("Шаблон", report)


class MediaIndexResolveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.index = MediaIndex(
            entries=(
                MediaEntry(
                    entry_id="M-01",
                    location_ids=("TK",),
                    rubric="Свободные слоты",
                    topic="Свободные окна на сегодня",
                    format_name="Сторис-серия",
                    links=(MediaLink("folder", "1FolderTK"),),
                    priority=1,
                ),
                MediaEntry(
                    entry_id="M-02",
                    location_ids=("TK",),
                    rubric="Стрижки",
                    topic="Женская стрижка",
                    format_name="Пост",
                    links=(MediaLink("file", "1FileTK"),),
                    priority=5,
                ),
                MediaEntry(
                    entry_id="M-03",
                    location_ids=("ZH_L",),
                    rubric="Баня",
                    topic="Дрова для бани",
                    format_name="Пост",
                    links=(MediaLink("file", "1FileZH"),),
                    priority=9,
                ),
                MediaEntry(
                    entry_id="M-04",
                    location_ids=("TK",),
                    format_name="Карусель",
                    links=(MediaLink("file", "1Carousel"),),
                    priority=0,
                ),
            )
        )

    def test_matches_rubric_and_format(self) -> None:
        entries = self.index.resolve(
            "TK", rubric="Свободные окошки", format_name="Сторис-серия"
        )

        self.assertEqual([entry.entry_id for entry in entries], ["M-01"])

    def test_matches_topic_through_word_forms(self) -> None:
        entries = self.index.resolve(
            "TK", topic="Свободная стрижка", format_name="Пост"
        )

        self.assertEqual([entry.entry_id for entry in entries], ["M-02"])

    def test_format_mismatch_excludes_entry(self) -> None:
        entries = self.index.resolve("TK", format_name="Пост")

        self.assertEqual([entry.entry_id for entry in entries], ["M-02"])

    def test_foreign_location_and_rubric_are_not_returned(self) -> None:
        self.assertEqual(self.index.resolve("TK", rubric="Баня"), ())
        self.assertEqual(self.index.resolve("ZH_L", rubric="Стрижки"), ())

    def test_empty_query_sorts_by_priority(self) -> None:
        entries = self.index.resolve("TK", limit=DEFAULT_LIMIT)

        self.assertEqual(
            [entry.entry_id for entry in entries], ["M-02", "M-01", "M-04"]
        )

    def test_zero_limit_returns_nothing(self) -> None:
        self.assertEqual(self.index.resolve("TK", limit=0), ())


class MediaResolverTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self._temporary.name)
        self.entry = MediaEntry(
            entry_id="M-01",
            location_ids=("TK",),
            rubric="Свободные слоты",
            topic="Свободные окна",
            format_name="Сторис-серия",
            links=(MediaLink("folder", "folder-root", url=""),),
            caption="Шаблон окошек",
            priority=5,
        )
        self.index = MediaIndex(entries=(self.entry,))

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _provider(self) -> FakeDriveProvider:
        return FakeDriveProvider(
            folders={
                "folder-root": [
                    DriveItem("img1", "slot_1.jpg", is_folder=False),
                    DriveItem("doc1", "readme.txt", is_folder=False),
                    DriveItem("folder-sub", "Архив", is_folder=True),
                ],
                "folder-sub": [
                    DriveItem("img2", "slot_2.png", is_folder=False),
                ],
            },
            files={
                "img1": PNG_BYTES,
                "img2": PNG_BYTES + b"-2",
            },
        )

    def test_collect_files_expands_nested_folders_and_skips_documents(self) -> None:
        resolver = MediaResolver(
            self.index, provider=self._provider(), cache_dir=self.cache_dir
        )

        resolution = resolver.resolve("TK", rubric="Свободные слоты")

        self.assertEqual(
            [(item.file_id, item.name) for item in resolution.files],
            [("img1", "slot_1.jpg"), ("img2", "slot_2.png")],
        )
        self.assertTrue(all(item.local_path is None for item in resolution.files))
        self.assertEqual(resolution.warnings, ())

    def test_folder_access_error_is_warning_not_failure(self) -> None:
        provider = self._provider()
        provider.list_error = DriveAccessDenied("доступ закрыт")
        resolver = MediaResolver(self.index, provider=provider, cache_dir=self.cache_dir)

        resolution = resolver.resolve("TK", rubric="Свободные слоты")

        self.assertEqual(resolution.files, ())
        self.assertTrue(any("недоступна" in item for item in resolution.warnings))

    def test_sync_downloads_and_second_run_is_unchanged(self) -> None:
        provider = self._provider()
        resolver = MediaResolver(self.index, provider=provider, cache_dir=self.cache_dir)

        first = resolver.sync()
        second = resolver.sync()

        self.assertEqual(len(first.files), 2)
        self.assertTrue(all(item.status == "downloaded" for item in first.files))
        self.assertTrue(all(item.status == "unchanged" for item in second.files))
        cached = self.cache_dir / "img1.jpg"
        self.assertEqual(cached.read_bytes(), PNG_BYTES)
        self.assertEqual(len(provider.download_calls), 4)

    def test_direct_file_link_without_extension_uses_content_type(self) -> None:
        entry = MediaEntry(
            entry_id="M-02",
            location_ids=("TK",),
            rubric="Свободные слоты",
            format_name="Сторис-серия",
            links=(MediaLink("file", "file-no-ext", url=""),),
            caption="Макет",
        )
        provider = FakeDriveProvider(files={"file-no-ext": PNG_BYTES})
        resolver = MediaResolver(
            MediaIndex(entries=(entry,)), provider=provider, cache_dir=self.cache_dir
        )

        report = resolver.sync()

        self.assertEqual(len(report.files), 1)
        self.assertEqual(report.files[0].path, self.cache_dir / "file-no-ext.png")
        self.assertTrue(report.files[0].path.exists())

    def test_download_error_becomes_warning(self) -> None:
        provider = self._provider()
        provider.download_errors["img1"] = DriveAccessDenied("файл закрыт")
        resolver = MediaResolver(self.index, provider=provider, cache_dir=self.cache_dir)

        report = resolver.sync()

        self.assertEqual([item.file_id for item in report.files], ["img2"])
        self.assertTrue(any("img1" in warning for warning in report.warnings))

    def test_resolve_after_sync_returns_cached_paths(self) -> None:
        provider = self._provider()
        resolver = MediaResolver(self.index, provider=provider, cache_dir=self.cache_dir)
        resolver.sync()

        resolution = resolver.resolve("TK", rubric="Свободные слоты")

        paths = {item.file_id: item.local_path for item in resolution.files}
        self.assertEqual(paths["img1"], self.cache_dir / "img1.jpg")
        self.assertEqual(paths["img2"], self.cache_dir / "img2.png")

    def test_resolve_with_download_true_returns_downloaded_paths(self) -> None:
        resolver = MediaResolver(
            self.index, provider=self._provider(), cache_dir=self.cache_dir
        )

        resolution = resolver.resolve("TK", rubric="Свободные слоты", download=True)

        self.assertEqual(len(resolution.files), 2)
        self.assertTrue(all(item.local_path is not None for item in resolution.files))

    def test_sync_without_provider_returns_warning(self) -> None:
        resolver = MediaResolver(self.index, provider=None, cache_dir=self.cache_dir)

        report = resolver.sync()

        self.assertEqual(report.files, ())
        self.assertTrue(any("не задан" in warning for warning in report.warnings))

    def test_unknown_link_kind_is_treated_as_folder_first(self) -> None:
        entry = MediaEntry(
            entry_id="M-03",
            location_ids=("TK",),
            links=(MediaLink("unknown", "folder-root"),),
        )
        provider = self._provider()
        resolver = MediaResolver(
            MediaIndex(entries=(entry,)), provider=provider, cache_dir=self.cache_dir
        )

        resolution = resolver.resolve("TK")

        self.assertEqual(
            {item.file_id for item in resolution.files}, {"img1", "img2"}
        )

    def test_sync_report_formatting(self) -> None:
        provider = self._provider()
        resolver = MediaResolver(self.index, provider=provider, cache_dir=self.cache_dir)
        report = resolver.sync()

        text = format_media_sync(report)

        self.assertIn("Файлов скачано: 2", text)
        self.assertIn("slot_1.jpg", text)


if __name__ == "__main__":
    unittest.main()

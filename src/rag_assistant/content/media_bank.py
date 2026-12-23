"""Медиабанк Google Drive: реестр ссылок из Excel, подбор и кеш изображений.

Реестр читается из локальной копии базы знаний (``03_База_знаний.xlsx``):

* лист с названием, содержащим «Медиабанк» (например, ``13_Медиабанк``);
* лист «Темы и рубрики» — колонка «Ссылка на макет / изображение».

Поддерживаются ссылки ``/file/d/<id>``, ``/drive/folders/<id>``,
``open?id=<id>`` и ``uc?id=<id>``. Папки раскрываются через
``PublicDriveProvider.list_children``; скачанные файлы кешируются в
``data/media_cache`` с проверкой SHA-256 (хелпер ``store_downloaded``).

Модуль только читает данные: сетевые ошибки превращаются в предупреждения.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook

from ..config import DRIVE_CACHE_DIR, PROJECT_ROOT
from ..drive.models import DriveItem
from ..drive.public_provider import DriveError
from ..drive.sync import STATUS_DOWNLOADED, STATUS_UNCHANGED, store_downloaded
from ..knowledge.excel_reader import clean_text
from ..knowledge.locations import location_matches, parse_locations
from ..knowledge.sheet_specs import normalize_title
from .entities import normalize_name, words_match

MEDIA_CACHE_DIR = PROJECT_ROOT / "data" / "media_cache"
DEFAULT_MEDIA_REGISTRY = DRIVE_CACHE_DIR / "03_База_знаний.xlsx"

MEDIA_SHEET_HINT = "медиабанк"
TOPICS_SHEET_HINT = "темы и рубрики"
TOPICS_LINK_COLUMN_HINT = "ссылка на макет"

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"})
INACTIVE_STATUSES = frozenset({"архив", "отклонено", "не использовать", "удалено"})
MAX_FOLDER_DEPTH = 2
MAX_FILES = 20
DEFAULT_LIMIT = 5
MIN_WORD_LENGTH = 3

_FILE_LINK = re.compile(r"https?://drive\.google\.com/file/d/([A-Za-z0-9_-]+)")
_FOLDER_LINK = re.compile(
    r"https?://drive\.google\.com/drive/(?:u/\d+/)?folders/([A-Za-z0-9_-]+)"
)
_OPEN_LINK = re.compile(r"https?://drive\.google\.com/open\?id=([A-Za-z0-9_-]+)")
_UC_LINK = re.compile(
    r"https?://drive\.google\.com/uc\?(?:[^#\s]*&)?id=([A-Za-z0-9_-]+)"
)
_ANY_DRIVE_LINK = re.compile(r"https?://[^\s,;\"']*drive\.google\.com[^\s,;\"']*")


@dataclass(frozen=True)
class MediaLink:
    """Ссылка на элемент Google Drive из ячейки Excel."""

    kind: str  # "file" | "folder" | "unknown"
    file_id: str
    url: str = ""


@dataclass(frozen=True)
class MediaEntry:
    """Строка реестра медиа: что за визуал, для кого и где лежит."""

    entry_id: str
    location_ids: tuple[str, ...]
    rubric: str = ""
    topic: str = ""
    format_name: str = ""
    links: tuple[MediaLink, ...] = ()
    caption: str = ""
    priority: int = 0
    status: str = ""
    source_sheet: str = ""
    row_number: int = 0


@dataclass(frozen=True)
class MediaFile:
    """Найденный файл-изображение (с локальной копией, если она уже скачана)."""

    file_id: str
    name: str
    local_path: Path | None = None
    entry_id: str = ""


@dataclass(frozen=True)
class MediaResolution:
    """Результат подбора медиа: записи реестра, файлы и предупреждения."""

    entries: tuple[MediaEntry, ...] = ()
    files: tuple[MediaFile, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SyncedMediaFile:
    """Итог скачивания одного медиафайла."""

    file_id: str
    name: str
    entry_id: str
    path: Path
    status: str


@dataclass(frozen=True)
class MediaSyncReport:
    """Итог синхронизации медиабака с Google Drive."""

    files: tuple[SyncedMediaFile, ...] = ()
    warnings: tuple[str, ...] = ()
    entries: tuple[MediaEntry, ...] = field(default_factory=tuple)


def parse_drive_links(text: str) -> tuple[MediaLink, ...]:
    """Извлекает ссылки Google Drive из ячейки Excel (их может быть несколько)."""
    raw = str(text or "")
    links: list[MediaLink] = []
    for url in _ANY_DRIVE_LINK.findall(raw):
        kind = "unknown"
        match = _FILE_LINK.search(url)
        if match is not None:
            kind = "file"
        else:
            match = _FOLDER_LINK.search(url)
            if match is not None:
                kind = "folder"
            else:
                match = _UC_LINK.search(url)
                if match is not None:
                    kind = "file"
                else:
                    match = _OPEN_LINK.search(url)
        if match is None:
            continue
        link = MediaLink(kind=kind, file_id=match.group(1), url=url)
        if link not in links:
            links.append(link)
    return tuple(links)


def _find_header_row(rows: list[list[str]], required_hint: str) -> int | None:
    for index, row in enumerate(rows[:5]):
        if any(required_hint in cell.lower() for cell in row if cell):
            return index
    return None


def _column_index(headers: list[str], *keywords: str) -> int | None:
    for index, title in enumerate(headers):
        lowered = title.lower()
        if any(keyword in lowered for keyword in keywords):
            return index
    return None


def _value(row: list[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return row[index]


def _priority_value(value: str) -> int:
    try:
        return int(float(str(value).replace(",", ".")))
    except (TypeError, ValueError):
        return 0


def _is_active(status: str) -> bool:
    lowered = normalize_name(status)
    return not lowered or lowered not in INACTIVE_STATUSES


def _entry_from_row(
    row: list[str],
    *,
    headers: list[str],
    source_sheet: str,
    row_number: int,
    links_column: int | None = None,
) -> tuple[MediaEntry | None, list[str]]:
    """Собирает запись реестра из строки листа; None, если ссылок нет."""
    warnings: list[str] = []
    if links_column is None:
        links_column = _column_index(headers, "ссылк")
    links = parse_drive_links(_value(row, links_column))
    if not links:
        return None, warnings

    status = _value(row, _column_index(headers, "статус", "status"))
    if not _is_active(status):
        return None, warnings

    raw_location = _value(row, _column_index(headers, "локац", "location"))
    location_ids = tuple(parse_locations(raw_location))
    if raw_location and not location_ids:
        warnings.append(
            f"Лист «{source_sheet}», строка {row_number}: локация "
            f"«{raw_location}» не распознана — запись считается общей."
        )

    entry_id = _value(row, _column_index(headers, "id", "код"))
    rubric = _value(row, _column_index(headers, "рубрик"))
    topic = _value(row, _column_index(headers, "тема", "ключев"))
    format_name = _value(row, _column_index(headers, "формат"))
    caption = _value(
        row, _column_index(headers, "подпись", "текст на макете", "коммент")
    )
    priority = _priority_value(_value(row, _column_index(headers, "приоритет")))

    return (
        MediaEntry(
            entry_id=entry_id or f"{source_sheet}:{row_number}",
            location_ids=location_ids,
            rubric=rubric,
            topic=topic,
            format_name=format_name,
            links=links,
            caption=caption,
            priority=priority,
            status=status,
            source_sheet=source_sheet,
            row_number=row_number,
        ),
        warnings,
    )


def _query_words(value: str) -> list[str]:
    return [
        word
        for word in normalize_name(value).split()
        if len(word) >= MIN_WORD_LENGTH
    ]


def _matches(query_words: list[str], target_words: list[str]) -> bool:
    return any(
        words_match(query, target) for query in query_words for target in target_words
    )


@dataclass(frozen=True)
class MediaIndex:
    """Реестр медиа, прочитанный из Excel."""

    entries: tuple[MediaEntry, ...] = ()
    warnings: tuple[str, ...] = ()
    source_path: Path | None = None

    def resolve(
        self,
        location_id: str,
        *,
        rubric: str = "",
        topic: str = "",
        format_name: str = "",
        limit: int = DEFAULT_LIMIT,
    ) -> tuple[MediaEntry, ...]:
        """Подбирает записи по локации, рубрике, теме и формату.

        Локация и формат — жёсткие фильтры (пустое значение в записи — общее).
        Совпадения рубрики и темы считаются по основам слов (``words_match``);
        при заданных рубрике/теме запись без единого совпадения не подходит.
        """
        rubric_words = _query_words(rubric)
        topic_words = _query_words(topic)
        format_words = _query_words(format_name)
        wants_match = bool(rubric_words or topic_words)

        scored: list[tuple[int, int, str, MediaEntry]] = []
        for entry in self.entries:
            if location_id and (
                not entry.location_ids
                or not any(
                    location_matches(code, location_id)
                    for code in entry.location_ids
                )
            ):
                continue
            score = 0
            if format_words:
                if not entry.format_name:
                    continue
                if not _matches(format_words, _query_words(entry.format_name)):
                    continue
                score += 1
            if rubric_words and entry.rubric:
                if _matches(rubric_words, _query_words(entry.rubric)):
                    score += 2
            if topic_words and entry.topic:
                if _matches(topic_words, _query_words(entry.topic)):
                    score += 2
            if wants_match and score == 0:
                continue
            scored.append((score, entry.priority, entry.entry_id, entry))
        scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
        return tuple(item[3] for item in scored[: max(0, limit)])


def load_media_index(path: Path | str | None = None) -> MediaIndex:
    """Читает реестр медиа из Excel-базы знаний (только чтение)."""
    registry_path = Path(path) if path is not None else DEFAULT_MEDIA_REGISTRY
    if not registry_path.is_file():
        raise FileNotFoundError(
            f"Файл базы знаний с реестром медиа не найден: {registry_path}"
        )

    entries: list[MediaEntry] = []
    warnings: list[str] = []
    workbook = load_workbook(registry_path, read_only=True, data_only=True)
    try:
        for sheet in workbook.worksheets:
            title_normalized = normalize_title(sheet.title)
            is_media_sheet = MEDIA_SHEET_HINT in title_normalized
            is_topics_sheet = TOPICS_SHEET_HINT in title_normalized
            if not is_media_sheet and not is_topics_sheet:
                continue
            rows = [
                [clean_text(value) for value in row]
                for row in sheet.iter_rows(values_only=True)
            ]
            if not rows:
                continue
            header_index = _find_header_row(rows, "ссылк")
            if header_index is None:
                warnings.append(
                    f"Лист «{sheet.title}»: не найдена строка заголовка "
                    "с колонкой ссылок."
                )
                continue
            headers = rows[header_index]
            if is_topics_sheet and not is_media_sheet:
                links_column = _column_index(headers, TOPICS_LINK_COLUMN_HINT)
            else:
                links_column = _column_index(headers, "ссылк")
            for offset, row in enumerate(
                rows[header_index + 1 :], start=header_index + 2
            ):
                if not any(row):
                    continue
                entry, row_warnings = _entry_from_row(
                    row,
                    headers=headers,
                    source_sheet=sheet.title,
                    row_number=offset,
                    links_column=links_column,
                )
                warnings.extend(row_warnings)
                if entry is not None:
                    entries.append(entry)
    finally:
        workbook.close()
    return MediaIndex(
        entries=tuple(entries),
        warnings=tuple(dict.fromkeys(warnings)),
        source_path=registry_path,
    )


def _detect_extension(content: bytes) -> str:
    """Определяет расширение изображения по сигнатуре файла."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if content.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    if content[:6] in {b"GIF87a", b"GIF89a"}:
        return ".gif"
    if content.startswith(b"BM"):
        return ".bmp"
    return ""


class MediaResolver:
    """Подбор медиа и скачивание файлов Диска в локальный кеш."""

    def __init__(
        self,
        index: MediaIndex,
        *,
        provider=None,
        cache_dir: Path | str = MEDIA_CACHE_DIR,
    ) -> None:
        self._index = index
        self._provider = provider
        self._cache_dir = Path(cache_dir)
        self._folder_cache: dict[str, list[DriveItem] | None] = {}

    @property
    def cache_dir(self) -> Path:
        return self._cache_dir

    def resolve(
        self,
        location_id: str,
        *,
        rubric: str = "",
        topic: str = "",
        format_name: str = "",
        limit: int = DEFAULT_LIMIT,
        download: bool = False,
    ) -> MediaResolution:
        """Подбирает медиа под пост; при ``download=True`` качает файлы в кеш."""
        entries = self._index.resolve(
            location_id,
            rubric=rubric,
            topic=topic,
            format_name=format_name,
            limit=limit,
        )
        warnings: list[str] = list(self._index.warnings)
        if download:
            report = self.sync(entries)
            files = tuple(
                MediaFile(
                    file_id=item.file_id,
                    name=item.name,
                    local_path=item.path,
                    entry_id=item.entry_id,
                )
                for item in report.files
            )
            warnings.extend(report.warnings)
        else:
            files, extra_warnings = self.collect_files(entries)
            warnings.extend(extra_warnings)
        return MediaResolution(
            entries=entries,
            files=files,
            warnings=tuple(dict.fromkeys(warnings)),
        )

    def collect_files(
        self,
        entries: tuple[MediaEntry, ...],
    ) -> tuple[tuple[MediaFile, ...], tuple[str, ...]]:
        """Раскрывает папки и возвращает найденные изображения (без скачивания)."""
        warnings: list[str] = []
        files: list[MediaFile] = []
        seen: set[str] = set()
        for entry in entries:
            for link in entry.links:
                for media_file in self._expand_link(link, entry, warnings, depth=0):
                    if media_file.file_id in seen:
                        continue
                    seen.add(media_file.file_id)
                    files.append(media_file)
        return tuple(files), tuple(dict.fromkeys(warnings))

    def sync(self, entries: tuple[MediaEntry, ...] | None = None) -> MediaSyncReport:
        """Скачивает изображения выбранных записей в кеш и считает SHA-256."""
        selected = self._index.entries if entries is None else entries
        files, warnings = self.collect_files(selected)
        warning_list: list[str] = list(warnings)
        if self._provider is None:
            warning_list.append("Провайдер Google Drive не задан: скачивание пропущено.")
            return MediaSyncReport(
                warnings=tuple(dict.fromkeys(warning_list)), entries=selected
            )

        synced: list[SyncedMediaFile] = []
        for media_file in files:
            name = media_file.name
            try:
                downloaded = self._provider.download_binary(media_file.file_id)
            except (DriveError, ValueError) as exc:
                warning_list.append(
                    f"Не удалось скачать «{name}» ({media_file.file_id}): {exc}"
                )
                continue
            suffix = Path(name).suffix.lower()
            if suffix not in IMAGE_EXTENSIONS:
                suffix = _detect_extension(downloaded.content)
                if not suffix:
                    warning_list.append(
                        f"Файл «{name}» ({media_file.file_id}) не похож на "
                        "изображение — пропущен."
                    )
                    continue
            target = self._cache_dir / f"{media_file.file_id}{suffix}"
            try:
                stored = store_downloaded(
                    target, downloaded, label=f"Медиафайл «{name}»"
                )
            except OSError as exc:
                warning_list.append(f"Не удалось сохранить «{name}» в кеш: {exc}")
                continue
            synced.append(
                SyncedMediaFile(
                    file_id=media_file.file_id,
                    name=name,
                    entry_id=media_file.entry_id,
                    path=stored.path,
                    status=stored.status,
                )
            )
        return MediaSyncReport(
            files=tuple(synced),
            warnings=tuple(dict.fromkeys(warning_list)),
            entries=selected,
        )

    def _expand_link(
        self,
        link: MediaLink,
        entry: MediaEntry,
        warnings: list[str],
        *,
        depth: int,
    ) -> list[MediaFile]:
        if link.kind == "folder":
            return self._folder_files(link.file_id, entry, warnings, depth=depth)
        if link.kind == "unknown":
            children = self._children(link.file_id, warnings)
            if children:
                return self._files_from_items(children, entry, warnings, depth=depth)
        name = entry.caption or f"{entry.entry_id}{_suffix_from_links(entry)}"
        return [
            MediaFile(
                file_id=link.file_id,
                name=name,
                local_path=self._cached_path(link.file_id),
                entry_id=entry.entry_id,
            )
        ]

    def _folder_files(
        self,
        folder_id: str,
        entry: MediaEntry,
        warnings: list[str],
        *,
        depth: int,
    ) -> list[MediaFile]:
        if depth > MAX_FOLDER_DEPTH:
            warnings.append(
                f"Папка {folder_id}: превышена глубина вложенности {MAX_FOLDER_DEPTH}."
            )
            return []
        children = self._children(folder_id, warnings)
        if not children:
            return []
        return self._files_from_items(children, entry, warnings, depth=depth)

    def _files_from_items(
        self,
        items: list[DriveItem],
        entry: MediaEntry,
        warnings: list[str],
        *,
        depth: int,
    ) -> list[MediaFile]:
        result: list[MediaFile] = []
        for item in items:
            suffix = Path(item.name).suffix.lower()
            if item.is_folder is True:
                if depth < MAX_FOLDER_DEPTH:
                    result.extend(
                        self._folder_files(
                            item.file_id, entry, warnings, depth=depth + 1
                        )
                    )
                continue
            if suffix in IMAGE_EXTENSIONS:
                result.append(
                    MediaFile(
                        file_id=item.file_id,
                        name=item.name,
                        local_path=self._cached_path(item.file_id),
                        entry_id=entry.entry_id,
                    )
                )
                continue
            if item.is_folder is None and not suffix:
                # Тип элемента не определён: пробуем как вложенную папку.
                result.extend(
                    self._folder_files(item.file_id, entry, warnings, depth=depth + 1)
                )
        return result

    def _children(self, folder_id: str, warnings: list[str]) -> list[DriveItem] | None:
        if folder_id in self._folder_cache:
            return self._folder_cache[folder_id]
        if self._provider is None:
            self._folder_cache[folder_id] = None
            return None
        try:
            items = list(self._provider.list_children(folder_id))
        except (DriveError, ValueError) as exc:
            warnings.append(f"Папка {folder_id} недоступна: {exc}")
            self._folder_cache[folder_id] = None
            return None
        self._folder_cache[folder_id] = items
        return items

    def _cached_path(self, file_id: str) -> Path | None:
        if not self._cache_dir.is_dir():
            return None
        for candidate in sorted(self._cache_dir.glob(f"{file_id}.*")):
            if candidate.suffix.lower() in IMAGE_EXTENSIONS:
                return candidate
        return None


def _suffix_from_links(entry: MediaEntry) -> str:
    for link in entry.links:
        suffix = Path(link.url.split("?", 1)[0]).suffix.lower()
        if suffix in IMAGE_EXTENSIONS:
            return suffix
    return ""


def format_media_inspection(index: MediaIndex) -> str:
    """Текстовый отчёт ``media-inspect`` по реестру медиа."""
    lines = [f"Реестр медиа: {index.source_path or '—'}"]
    lines.append(f"Записей со ссылками: {len(index.entries)}")
    for entry in index.entries:
        locations = ", ".join(entry.location_ids) or "общая"
        links = "; ".join(f"{link.kind}:{link.file_id}" for link in entry.links)
        lines.append(
            f"  [{entry.source_sheet} · строка {entry.row_number}] "
            f"{entry.entry_id} | локация: {locations} | "
            f"рубрика: {entry.rubric or '—'} | тема: {entry.topic or '—'} | "
            f"формат: {entry.format_name or '—'} | приоритет: {entry.priority}"
        )
        lines.append(f"      ссылки: {links}")
        if entry.caption:
            lines.append(f"      подпись: {entry.caption}")
    if index.warnings:
        lines.append("Предупреждения:")
        lines.extend(f"  ! {warning}" for warning in index.warnings)
    return "\n".join(lines)


def format_media_sync(report: MediaSyncReport) -> str:
    """Текстовый отчёт ``media-sync``: что скачано, что не изменилось."""
    downloaded = [item for item in report.files if item.status == STATUS_DOWNLOADED]
    unchanged = [item for item in report.files if item.status == STATUS_UNCHANGED]
    lines = [
        f"Записей в выборке: {len(report.entries)}",
        f"Файлов скачано: {len(downloaded)}, без изменений: {len(unchanged)}",
    ]
    for item in report.files:
        lines.append(f"  {item.status}: {item.name} -> {item.path}")
    if report.warnings:
        lines.append("Предупреждения:")
        lines.extend(f"  ! {warning}" for warning in report.warnings)
    return "\n".join(lines)

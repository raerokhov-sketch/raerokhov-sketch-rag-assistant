"""Расписание мастеров из Google Sheets: свободные окна по филиалам.

Источник данных — публичная таблица расписания (ID в ``SCHEDULE_SHEET_ID``).
Скачивание только на чтение тем же механизмом, что ``knowledge-sync``:
``PublicDriveProvider`` экспортирует таблицу в xlsx, копия кладётся в
``DRIVE_CACHE_DIR`` рядом с остальными файлами синхронизации.
Кеш в памяти живёт 10 минут; последняя удачная копия на диске используется
при ошибке сети или пустом/повреждённом файле (с сообщением времени копии).

Окна мастеров — только для ответов бота: в посты они не вставляются.
"""

from __future__ import annotations

import json
import logging
import re
import time as time_module
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import load_workbook

from .config import (
    DRIVE_CACHE_DIR,
    PROJECT_TIMEZONE,
    SCHEDULE_SHEET_ID,
    SCHEDULE_SHEET_NAME,
)
from .content.validators import WEEKDAY_NAMES
from .drive.public_provider import PublicDriveProvider
from .drive.sync import write_bytes_atomic
from .knowledge.locations import parse_locations

logger = logging.getLogger(__name__)

SCHEDULE_CACHE_FILENAME = "schedule.xlsx"
SCHEDULE_META_FILENAME = "schedule.meta.json"
SCHEDULE_MEMORY_TTL_SECONDS = 600
MIN_VISIBLE_WINDOW_MINUTES = 30
SCHEDULE_MESSAGE_LIMIT = 3900
DEFAULT_KNOWLEDGE_REGISTRY = DRIVE_CACHE_DIR / "03_База_знаний.xlsx"
BRANCH_HEADER = "филиал yc"

SCHEDULE_NOT_CONNECTED_TEXT = "Расписание не подключено."
SCHEDULE_NO_BRANCH_TEXT = "Для этой локации расписание не подключено."
SCHEDULE_NO_DATA_TEXT = "На эту дату в расписании нет данных."
SCHEDULE_NO_WINDOWS_TEXT = "Свободных окон нет."
SCHEDULE_LOCATION_QUESTION = "Выберите локацию:"


class ScheduleError(RuntimeError):
    """Ошибка получения или чтения расписания."""


class ScheduleNotConfigured(ScheduleError):
    """SCHEDULE_SHEET_ID не задан — фича расписания отключена."""


class ScheduleUnavailable(ScheduleError):
    """Не удалось получить расписание и нет сохранённой копии."""


class ScheduleFormatError(ScheduleError):
    """Файл расписания пуст или в нём нет нужных колонок."""


@dataclass(frozen=True)
class FreeWindow:
    """Свободный интервал мастера (минуты от начала суток)."""

    start_minute: int
    end_minute: int
    declared_minutes: int | None = None

    @property
    def minutes(self) -> int:
        if self.declared_minutes is not None:
            return self.declared_minutes
        return max(0, self.end_minute - self.start_minute)

    @property
    def start(self) -> str:
        return _hhmm(self.start_minute)

    @property
    def end(self) -> str:
        return _hhmm(self.end_minute)

    def label(self) -> str:
        return f"{self.start}–{self.end}"


@dataclass(frozen=True)
class MasterDay:
    """Строка расписания «мастер-день» из таблицы."""

    branch: str
    date: date
    master: str
    work_intervals: str = ""
    available_minutes: int = 0
    busy_minutes: int = 0
    workload: float | None = None
    free_windows: tuple[FreeWindow, ...] = ()
    source_row: int = 0
    position: str = ""


@dataclass(frozen=True)
class MasterWindows:
    """Свободные окна одного мастера на дату (для ответа пользователю)."""

    master: str
    windows: tuple[FreeWindow, ...] = ()
    position: str = ""


@dataclass(frozen=True)
class ScheduleData:
    """Разобранное расписание и сведения об источнике."""

    sheet_title: str = ""
    headers: tuple[str, ...] = ()
    sheet_names: tuple[str, ...] = ()
    rows: tuple[MasterDay, ...] = ()
    warnings: tuple[str, ...] = ()
    fetched_at: datetime | None = None
    from_cache: bool = False
    cache_path: str = ""


@dataclass(frozen=True)
class BranchMapping:
    """Словарь «код локации бота → ID филиала» из базы знаний."""

    mapping: dict[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    source_path: str = ""
    column_found: bool = False

    def branch_for(self, location_id: str | None) -> str | None:
        if not location_id:
            return None
        return self.mapping.get(str(location_id).strip())


@dataclass(frozen=True)
class ScheduleInspection:
    """Итог ``schedule-inspect``: структура таблицы и словарь филиалов."""

    sheet_id: str
    sheets: tuple[str, ...] = ()
    sheet_title: str = ""
    headers: tuple[str, ...] = ()
    row_count: int = 0
    first_date: date | None = None
    last_date: date | None = None
    branches: tuple[str, ...] = ()
    masters: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    branch_mapping: dict[str, str] = field(default_factory=dict)
    branch_warnings: tuple[str, ...] = ()
    from_cache: bool = False
    fetched_at: datetime | None = None


def _hhmm(minutes: int) -> str:
    minutes = max(0, int(minutes))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _normalize(value: object) -> str:
    text = str(value if value is not None else "").replace("\u00a0", " ")
    return " ".join(text.lower().replace("ё", "е").split())


def parse_branch(value: object) -> str:
    """Филиал строкой: 183947, 183947.0, «183947» → «183947»."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value:  # NaN
            return ""
        if float(value).is_integer():
            return str(int(value))
        return str(value)
    text = str(value).strip().replace("\u00a0", "")
    if not text:
        return ""
    try:
        number = float(text.replace(",", ".").replace(" ", ""))
    except ValueError:
        return text
    if number.is_integer():
        return str(int(number))
    return text


def parse_schedule_date(value: object) -> date | None:
    """Дата расписания: datetime/date или строка ДД.ММ.ГГГГ."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    text = " ".join(str(value).replace("\u00a0", " ").split())
    if not text:
        return None
    for pattern in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def parse_minutes(value: object) -> int:
    """Минуты из числа или строки («720», «720 мин»); нечитаемое → 0."""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(round(value))
    match = re.search(r"-?\d[\d\s\u00a0]*(?:[.,]\d+)?", str(value))
    if match is None:
        return 0
    digits = match.group(0).replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        return int(round(float(digits)))
    except ValueError:
        return 0


def parse_workload(value: object) -> float | None:
    """Загрузка долей 0..1: «8%», «8,3%», число 0.083 (доля) или 8.3."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return max(0.0, number / 100.0 if number > 1 else number)
    text = str(value).strip().replace("\u00a0", " ").replace(",", ".")
    if not text:
        return None
    percent = "%" in text or "процент" in text.lower()
    digits = "".join(re.findall(r"\d+\.?\d*", text.replace(" ", "")))
    if not digits:
        return None
    try:
        number = float(digits)
    except ValueError:
        return None
    if percent or number > 1:
        number = number / 100.0
    return max(0.0, number)


_WINDOW_PATTERN = re.compile(
    r"(\d{1,2})[:.](\d{2})\s*[–—\-−]\s*(\d{1,2})[:.](\d{2})"
    r"(?:\s*\(\s*(\d+)\s*мин[а-я]*\s*\))?",
    re.IGNORECASE,
)


def parse_free_windows(value: object) -> tuple[FreeWindow, ...]:
    """«10:00–11:00 (60 мин), 11:30–15:00» → окна; пустая ячейка = окон нет."""
    if value is None:
        return ()
    text = str(value).replace("\u00a0", " ")
    if not text.strip():
        return ()
    windows: list[FreeWindow] = []
    for match in _WINDOW_PATTERN.finditer(text):
        start_h, start_m, end_h, end_m, declared = match.groups()
        start = int(start_h) * 60 + int(start_m)
        end = int(end_h) * 60 + int(end_m)
        if start < 0 or end > 24 * 60 or end <= start:
            continue
        declared_minutes = int(declared) if declared else None
        windows.append(FreeWindow(start, end, declared_minutes))
    return tuple(windows)


_COLUMN_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("branch", ("филиал",)),
    ("date", ("дата",)),
    ("master", ("мастер",)),
    ("position", ("должность",)),
    ("work_intervals", ("рабочие интервалы", "рабочий интервал")),
    ("available", ("доступно",)),
    ("busy", ("занято",)),
    ("workload", ("загрузка",)),
    ("free", ("свободные интервалы", "свободный интервал")),
)
_REQUIRED_COLUMNS = {"branch": "Филиал", "date": "Дата", "master": "Мастер"}


def _column_positions(headers: Sequence[object]) -> dict[str, int]:
    """Позиции нужных колонок по названию заголовка (порядок не важен)."""
    titles = [_normalize(title) for title in headers]
    positions: dict[str, int] = {}
    for key, hints in _COLUMN_HINTS:
        for index, title in enumerate(titles):
            if title and any(title == hint or title.startswith(hint) for hint in hints):
                positions[key] = index
                break
    return positions


def parse_schedule_rows(
    headers: Sequence[object],
    rows: Iterable[Sequence[object]],
    *,
    sheet_title: str = "",
) -> tuple[tuple[MasterDay, ...], tuple[str, ...]]:
    """Строки листа → записи «мастер-день» и предупреждения контроля."""
    positions = _column_positions(headers)
    missing = [
        label for key, label in _REQUIRED_COLUMNS.items() if key not in positions
    ]
    if missing:
        raise ScheduleFormatError(
            f"Лист «{sheet_title}»: не найдены обязательные колонки: "
            f"{', '.join(missing)}."
        )
    warnings: list[str] = []
    records: list[MasterDay] = []
    for number, row in enumerate(rows, start=2):
        values = list(row)
        if not any(value not in (None, "") for value in values):
            continue

        def cell(key: str):
            index = positions.get(key)
            if index is None or index >= len(values):
                return None
            return values[index]

        raw_date = cell("date")
        day = parse_schedule_date(raw_date)
        if day is None:
            warnings.append(
                f"Лист «{sheet_title}», строка {number}: дата «{raw_date}» "
                "не распознана — строка пропущена."
            )
            continue
        branch = parse_branch(cell("branch"))
        master = " ".join(str(cell("master") or "").split())
        if not branch:
            warnings.append(
                f"Лист «{sheet_title}», строка {number}: не указан филиал — "
                "строка пропущена."
            )
            continue
        if not master:
            warnings.append(
                f"Лист «{sheet_title}», строка {number}: не указан мастер — "
                "строка пропущена."
            )
            continue
        available = parse_minutes(cell("available"))
        busy = parse_minutes(cell("busy"))
        workload = parse_workload(cell("workload"))
        windows = parse_free_windows(cell("free"))
        total_free = sum(window.minutes for window in windows)
        expected = available - busy
        if total_free != expected:
            warnings.append(
                f"Лист «{sheet_title}», строка {number} ({master}, "
                f"{day:%d.%m.%Y}): сумма свободных интервалов {total_free} мин "
                f"≠ Доступно − Занято = {expected} мин."
            )
        records.append(
            MasterDay(
                branch=branch,
                date=day,
                master=master,
                work_intervals=" ".join(
                    str(cell("work_intervals") or "").split()
                ),
                available_minutes=available,
                busy_minutes=busy,
                workload=workload,
                free_windows=windows,
                source_row=number,
                position=" ".join(str(cell("position") or "").split()),
            )
        )
    return tuple(records), tuple(warnings)


def parse_schedule(
    content: bytes,
    *,
    sheet_name: str = "",
    source: str = "Расписание",
) -> ScheduleData:
    """Разбирает xlsx-таблицу расписания (только чтение)."""
    if not content:
        raise ScheduleFormatError(f"{source}: пустой файл.")
    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # повреждённый xlsx
        raise ScheduleFormatError(
            f"{source}: не удалось открыть xlsx ({exc})."
        ) from exc
    try:
        sheet_names = tuple(workbook.sheetnames)
        if not sheet_names:
            raise ScheduleFormatError(f"{source}: в книге нет листов.")
        title = (sheet_name or "").strip() or sheet_names[0]
        if title not in sheet_names:
            raise ScheduleFormatError(
                f"{source}: лист «{title}» не найден; доступны: "
                f"{', '.join(sheet_names)}."
            )
        rows_iter = workbook[title].iter_rows(values_only=True)
        try:
            header_row = next(rows_iter)
        except StopIteration:
            raise ScheduleFormatError(
                f"{source}: лист «{title}» пуст."
            ) from None
        headers = tuple(
            str(cell).strip() if cell is not None else "" for cell in header_row
        )
        if not any(headers):
            raise ScheduleFormatError(
                f"{source}: лист «{title}» без строки заголовков."
            )
        data_rows = [row for row in rows_iter]
    finally:
        workbook.close()
    records, warnings = parse_schedule_rows(
        headers, data_rows, sheet_title=title
    )
    for warning in warnings:
        logger.warning(warning)
    return ScheduleData(
        sheet_title=title,
        headers=headers,
        sheet_names=sheet_names,
        rows=records,
        warnings=warnings,
    )


_BRANCH_MAPPING_CACHE: dict[tuple[str, float], BranchMapping] = {}


def load_branch_mapping(path: Path | str | None = None) -> BranchMapping:
    """Словарь «локация → филиал» из колонки «Филиал YC» базы знаний.

    Колонка ищется по заголовку на всех листах книги (лист может быть любой).
    Если у локации несколько разных филиалов или колонки нет — предупреждение.
    Значение по умолчанию не подставляется.
    """
    registry = Path(path) if path is not None else DEFAULT_KNOWLEDGE_REGISTRY
    if not registry.is_file():
        warning = (
            f"Локальной копии базы знаний нет ({registry}) — выполните "
            "knowledge-sync: филиал для локации не задан."
        )
        logger.warning(warning)
        return BranchMapping(warnings=(warning,), source_path=str(registry))
    stamp = registry.stat().st_mtime
    key = (str(registry), stamp)
    cached = _BRANCH_MAPPING_CACHE.get(key)
    if cached is not None:
        return cached
    warnings: list[str] = []
    values: dict[str, set[str]] = {}
    column_found = False
    try:
        workbook = load_workbook(registry, read_only=True, data_only=True)
    except Exception as exc:
        warning = f"Не удалось прочитать базу знаний ({exc}) — филиал не задан."
        logger.warning(warning)
        return BranchMapping(warnings=(warning,), source_path=str(registry))
    try:
        for sheet in workbook.worksheets:
            rows_iter = sheet.iter_rows(values_only=True)
            try:
                header_row = next(rows_iter)
            except StopIteration:
                continue
            headers = [_normalize(cell) for cell in header_row]
            branch_index = next(
                (
                    index
                    for index, title in enumerate(headers)
                    if title == BRANCH_HEADER or title.startswith("филиал yc")
                ),
                None,
            )
            if branch_index is None:
                continue
            location_index = next(
                (
                    index
                    for index, title in enumerate(headers)
                    if title in {"location_id", "локация", "локации"}
                ),
                None,
            )
            if location_index is None:
                location_index = next(
                    (
                        index
                        for index, title in enumerate(headers)
                        if title.startswith("локац") or title.startswith("location")
                    ),
                    None,
                )
            if location_index is None:
                warnings.append(
                    f"Лист «{sheet.title}»: колонка «Филиал YC» есть, но "
                    "колонка локации не найдена."
                )
                continue
            column_found = True
            for row in rows_iter:
                branch = parse_branch(
                    row[branch_index] if branch_index < len(row) else None
                )
                if not branch:
                    continue
                raw_location = (
                    row[location_index] if location_index < len(row) else None
                )
                if raw_location is None or not str(raw_location).strip():
                    continue
                for location_id in parse_locations(str(raw_location)):
                    values.setdefault(location_id, set()).add(branch)
    finally:
        workbook.close()
    mapping: dict[str, str] = {}
    for location_id, branches in values.items():
        if len(branches) == 1:
            mapping[location_id] = next(iter(branches))
        else:
            warnings.append(
                f"Локация {location_id}: указано несколько филиалов "
                f"({', '.join(sorted(branches))}) — филиал не задан."
            )
    if not column_found:
        warnings.append(
            "В базе знаний нет колонки «Филиал YC» — филиал для локации не задан."
        )
    warning_tuple = tuple(warnings)
    for warning in warning_tuple:
        logger.warning(warning)
    result = BranchMapping(
        mapping=mapping,
        warnings=warning_tuple,
        source_path=str(registry),
        column_found=column_found,
    )
    _BRANCH_MAPPING_CACHE.clear()
    _BRANCH_MAPPING_CACHE[key] = result
    return result


def branch_for_location(
    location_id: str | None, path: Path | str | None = None
) -> str | None:
    """ID филиала для кода локации бота (TK, ZH_L, ZH_S…); None, если не задан."""
    return load_branch_mapping(path).branch_for(location_id)


_MEMORY_CACHE: dict[tuple[str, str, str], tuple[float, ScheduleData]] = {}


def clear_schedule_cache() -> None:
    """Сбрасывает кеш расписания в памяти (тесты, принудительное обновление)."""
    _MEMORY_CACHE.clear()
    _BRANCH_MAPPING_CACHE.clear()


def is_configured() -> bool:
    """True, если SCHEDULE_SHEET_ID задан и фича расписания включена."""
    return bool(str(SCHEDULE_SHEET_ID or "").strip())


def format_local_moment(moment: datetime | None) -> str:
    """Время получения копии в часовом поясе проекта: «19.12 13:44»."""
    if moment is None:
        return ""
    zone = ZoneInfo(PROJECT_TIMEZONE)
    return moment.astimezone(zone).strftime("%d.%m %H:%M")


def _write_meta(meta_path: Path, sheet_id: str, fetched_at: datetime) -> None:
    payload = {
        "sheet_id": sheet_id,
        "downloaded_at": fetched_at.astimezone(timezone.utc).isoformat(),
    }
    write_bytes_atomic(
        meta_path, json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )


def _meta_fetched_at(path: Path, meta_path: Path) -> datetime:
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
        value = str(payload.get("downloaded_at", "")).strip()
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except Exception:
        try:
            return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        except OSError:
            return datetime.now(timezone.utc)


def load_schedule(
    *,
    sheet_id: str | None = None,
    sheet_name: str | None = None,
    provider: PublicDriveProvider | None = None,
    cache_dir: Path | str | None = None,
    now: datetime | None = None,
    monotonic: Callable[[], float] | None = None,
    force: bool = False,
) -> ScheduleData:
    """Скачивает и разбирает таблицу расписания (кеш памяти 10 минут).

    Последняя удачная копия сохраняется на диск (``DRIVE_CACHE_DIR``) и
    используется при ошибке сети или пустом/повреждённом файле — тогда
    ``from_cache=True``, а ``fetched_at`` равен времени её получения.
    """
    resolved_id = str(
        SCHEDULE_SHEET_ID if sheet_id is None else sheet_id or ""
    ).strip()
    if not resolved_id:
        raise ScheduleNotConfigured(SCHEDULE_NOT_CONNECTED_TEXT)
    resolved_name = str(
        SCHEDULE_SHEET_NAME if sheet_name is None else sheet_name or ""
    ).strip()
    directory = Path(cache_dir) if cache_dir is not None else Path(DRIVE_CACHE_DIR)
    clock = monotonic or time_module.monotonic
    cache_key = (resolved_id, resolved_name, str(directory))
    if not force:
        cached = _MEMORY_CACHE.get(cache_key)
        if cached is not None and clock() - cached[0] < SCHEDULE_MEMORY_TTL_SECONDS:
            return cached[1]
    provider = provider if provider is not None else PublicDriveProvider()
    path = directory / SCHEDULE_CACHE_FILENAME
    meta_path = directory / SCHEDULE_META_FILENAME
    fetched_at = now or datetime.now(timezone.utc)
    if fetched_at.tzinfo is None:
        fetched_at = fetched_at.replace(tzinfo=timezone.utc)

    def read(content: bytes) -> ScheduleData:
        return parse_schedule(
            content, sheet_name=resolved_name, source="Расписание"
        )

    error: Exception | None = None
    try:
        downloaded = provider.export_spreadsheet_xlsx(resolved_id)
        parsed = read(downloaded.content)
    except Exception as exc:  # сеть (DriveError), формат файла, пустой файл
        error = exc
    else:
        parsed = replace(
            parsed,
            fetched_at=fetched_at,
            from_cache=False,
            cache_path=str(path),
        )
        try:
            write_bytes_atomic(path, downloaded.content)
            _write_meta(meta_path, resolved_id, fetched_at)
        except OSError as exc:
            logger.warning("Не удалось сохранить копию расписания: %s", exc)
            parsed = replace(
                parsed,
                warnings=(
                    *parsed.warnings,
                    f"Не удалось сохранить копию расписания: {exc}",
                ),
            )
        _MEMORY_CACHE[cache_key] = (clock(), parsed)
        return parsed

    if path.is_file():
        try:
            cached_data = read(path.read_bytes())
        except Exception as cached_error:
            raise ScheduleUnavailable(
                f"Не удалось получить расписание: {error}; сохранённая копия "
                f"повреждена: {cached_error}."
            ) from error
        cached_at = _meta_fetched_at(path, meta_path)
        notice = (
            f"Не удалось получить расписание из таблицы ({error}). "
            f"Используется сохранённая копия от {format_local_moment(cached_at)}."
        )
        logger.warning(notice)
        return replace(
            cached_data,
            fetched_at=cached_at,
            from_cache=True,
            cache_path=str(path),
            warnings=(*cached_data.warnings, notice),
        )
    raise ScheduleUnavailable(f"Не удалось получить расписание: {error}.") from error


def _name_stem(value: object) -> str:
    compact = _normalize(value).replace(" ", "").replace("-", "")
    while len(compact) > 3 and compact[-1] in "аяоеуыиюэйь":
        compact = compact[:-1]
    return compact


def master_matches(query: object, name: object) -> bool:
    """Имя мастера без учёта регистра и склонений: «у Карины», «Карину»."""
    name_stem = _name_stem(name)
    if len(name_stem) < 3:
        return False
    words = re.findall(r"[а-яa-z0-9-]+", _normalize(query))
    for word in words:
        stem = _name_stem(word)
        if len(stem) < 3:
            continue
        if (
            stem == name_stem
            or name_stem.startswith(stem)
            or stem.startswith(name_stem)
        ):
            return True
    return False


def find_master(text: object, masters: Iterable[str]) -> str | None:
    """Мастер из таблицы, упомянутый во фразе («когда свободна Карина»)."""
    normalized = _normalize(text)
    best: tuple[int, str] | None = None
    for name in masters:
        stem = _name_stem(name)
        if len(stem) < 3:
            continue
        position = normalized.find(stem)
        if position < 0:
            continue
        if best is None or position < best[0]:
            best = (position, str(name))
    return best[1] if best is not None else None


_WINDOW_WORD = re.compile(
    r"(?<![а-яa-z])(?:окн|окош)[а-я]*|(?<![а-яa-z])окон(?![а-я])"
)


def is_schedule_question(text: object) -> bool:
    """True для вопроса о свободных окнах мастеров.

    Маркеры: «окно/окна/окошки», «свободн» + «запись»/«время», «когда свободн»,
    «есть ли запись».
    """
    normalized = _normalize(text)
    if not normalized:
        return False
    if _WINDOW_WORD.search(normalized):
        return True
    if "когда" in normalized and "свободн" in normalized:
        return True
    if "запись" in normalized and ("есть" in normalized or "свободн" in normalized):
        return True
    if "свободн" in normalized and "врем" in normalized:
        return True
    return False


def _now_local(now: datetime | None) -> datetime:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo(PROJECT_TIMEZONE))


def get_free_windows(
    day: date,
    branch: str | None,
    master: str | None = None,
    min_minutes: int | None = None,
    now: datetime | None = None,
    *,
    data: ScheduleData | None = None,
) -> tuple[MasterWindows, ...]:
    """Свободные окна мастеров филиала на дату (список по мастерам).

    Для сегодняшней даты (Europe/Moscow) окна, закончившиеся до текущего
    времени, скрываются, а идущее окно обрезается до текущего времени.
    ``min_minutes`` отбрасывает короткие окна (бот скрывает короче 30 минут).
    """
    if not branch:
        return ()
    schedule = data if data is not None else load_schedule()
    local_now = _now_local(now)
    now_minutes = local_now.hour * 60 + local_now.minute
    is_today = day == local_now.date()
    result: list[MasterWindows] = []
    for record in schedule.rows:
        if record.branch != str(branch).strip() or record.date != day:
            continue
        if master and not master_matches(master, record.master):
            continue
        windows: list[FreeWindow] = []
        ordered = sorted(
            record.free_windows,
            key=lambda item: (item.start_minute, item.end_minute),
        )
        for window in ordered:
            start_minute = window.start_minute
            end_minute = window.end_minute
            declared: int | None = window.declared_minutes
            if is_today:
                if end_minute <= now_minutes:
                    continue
                if start_minute < now_minutes:
                    # Начало окна округляется вверх до ближайших 5 минут:
                    # 17:49 → 17:50 (пункт 5а).
                    start_minute = ((now_minutes + 4) // 5) * 5
                    declared = None
                    if start_minute >= end_minute:
                        continue
            clipped = FreeWindow(start_minute, end_minute, declared)
            if min_minutes is not None and clipped.minutes < min_minutes:
                continue
            windows.append(clipped)
        result.append(
            MasterWindows(
                master=record.master,
                windows=tuple(windows),
                position=record.position,
            )
        )
    return tuple(result)


def format_schedule_messages(
    day: date,
    location_title: str,
    masters: Sequence[MasterWindows],
    *,
    limit: int = SCHEDULE_MESSAGE_LIMIT,
) -> list[str]:
    """Ответ бота: «Свободные окна на ДД.ММ (день, локация):» и строки мастеров.

    Длинный ответ делится по мастерам с повтором заголовка: строка окна
    никогда не разрезается посередине.
    """
    visible = [item for item in masters if item.windows]
    if not visible:
        return [SCHEDULE_NO_WINDOWS_TEXT]
    weekday = WEEKDAY_NAMES[day.weekday()].lower()
    header = f"Свободные окна на {day:%d.%m} ({weekday}, {location_title}):"
    lines = [
        f"{item.master}: " + ", ".join(window.label() for window in item.windows)
        for item in visible
    ]
    messages: list[str] = []
    current = [header]
    for line in lines:
        candidate = "\n".join((*current, line))
        if len(candidate) > limit and len(current) > 1:
            messages.append("\n".join(current))
            current = [header, line]
        else:
            current.append(line)
    messages.append("\n".join(current))
    return messages


def format_schedule_sync(data: ScheduleData) -> str:
    """Отчёт ``schedule-sync``: что скачано и где лежит копия."""
    lines = [
        f"Расписание мастеров: лист «{data.sheet_title}»",
        f"Строк: {len(data.rows)}",
        f"Копия: {data.cache_path or '—'}",
    ]
    if data.fetched_at is not None:
        lines.append(f"Получено: {format_local_moment(data.fetched_at)}")
    if data.from_cache:
        lines.append("Использована сохранённая копия (таблица недоступна).")
    dates = sorted({row.date for row in data.rows})
    if dates:
        lines.append(f"Даты: {dates[0]:%d.%m.%Y} — {dates[-1]:%d.%m.%Y}")
    if data.warnings:
        lines.append("Предупреждения:")
        lines.extend(f"  ! {warning}" for warning in data.warnings)
    return "\n".join(lines)


def inspect_schedule(
    *,
    sheet_id: str | None = None,
    sheet_name: str | None = None,
    provider: PublicDriveProvider | None = None,
    cache_dir: Path | str | None = None,
    knowledge_path: Path | str | None = None,
    now: datetime | None = None,
) -> ScheduleInspection:
    """Структура таблицы расписания и словарь локация → филиал (schedule-inspect)."""
    resolved_id = str(
        SCHEDULE_SHEET_ID if sheet_id is None else sheet_id or ""
    ).strip()
    if not resolved_id:
        raise ScheduleNotConfigured(SCHEDULE_NOT_CONNECTED_TEXT)
    data = load_schedule(
        sheet_id=resolved_id,
        sheet_name=sheet_name if sheet_name is not None else SCHEDULE_SHEET_NAME,
        provider=provider,
        cache_dir=cache_dir,
        now=now,
        force=True,
    )
    mapping = load_branch_mapping(knowledge_path)
    dates = sorted({row.date for row in data.rows})
    return ScheduleInspection(
        sheet_id=resolved_id,
        sheets=data.sheet_names,
        sheet_title=data.sheet_title,
        headers=data.headers,
        row_count=len(data.rows),
        first_date=dates[0] if dates else None,
        last_date=dates[-1] if dates else None,
        branches=tuple(sorted({row.branch for row in data.rows})),
        masters=tuple(sorted({row.master for row in data.rows})),
        warnings=data.warnings,
        branch_mapping=dict(mapping.mapping),
        branch_warnings=mapping.warnings,
        from_cache=data.from_cache,
        fetched_at=data.fetched_at,
    )


def format_schedule_inspection(inspection: ScheduleInspection) -> str:
    """Текстовый отчёт ``schedule-inspect``."""
    lines = [
        f"Таблица расписания: {inspection.sheet_id}",
        f"Листы ({len(inspection.sheets)}): " + " | ".join(inspection.sheets),
        f"Выбран лист: «{inspection.sheet_title}»",
    ]
    headers = [title for title in inspection.headers if title]
    lines.append(f"Заголовки ({len(headers)}): " + " | ".join(headers))
    lines.append(f"Строк расписания: {inspection.row_count}")
    if inspection.first_date and inspection.last_date:
        lines.append(
            f"Диапазон дат: {inspection.first_date:%d.%m.%Y} — "
            f"{inspection.last_date:%d.%m.%Y}"
        )
    else:
        lines.append("Диапазон дат: нет строк")
    lines.append("Филиалы: " + (", ".join(inspection.branches) or "—"))
    lines.append("Мастера: " + (", ".join(inspection.masters) or "—"))
    if inspection.branch_mapping:
        pairs = ", ".join(
            f"{location} → {branch}"
            for location, branch in sorted(inspection.branch_mapping.items())
        )
    else:
        pairs = "—"
    lines.append(f"Локация → филиал: {pairs}")
    if inspection.fetched_at is not None:
        lines.append(
            f"Получено: {format_local_moment(inspection.fetched_at)}"
            + (" (сохранённая копия)" if inspection.from_cache else "")
        )
    warnings = (*inspection.warnings, *inspection.branch_warnings)
    if warnings:
        lines.append("Предупреждения:")
        lines.extend(f"  ! {warning}" for warning in warnings)
    return "\n".join(lines)

"""Справочник YClients из папки экспорта настроек (запуск 12Б).

Папка задаётся ``YCLIENTS_EXPORT_DIR`` (вне репозитория, путь с кириллицей и
пробелами читается через ``pathlib``). Файлы из папки не копируются в проект:
читаются только имена/структура и справочные значения.

Что берём:

* ``yclients_<company_id>_staff_services_price.xlsx`` — лист «Сотрудники»:
  ``ID сотрудника``, ``ФИО``, ``Должность / специализация``. Это позволяет
  подставить имя и должность, если ``book_staff`` вернул только id;
  необязательные колонки «Активен» и «Доступен для онлайн-записи» (запуск
  12Б-2) читаются только как признак-сужение: сотрудник с «нет» не
  опрашивается, но новые сотрудники из файла не добавляются;
* ``config/branches/<company_id>.yaml`` — только ID филиалов (адрес и ссылку
  записи профиль локации уже даёт сам);
* ``config/locations.yaml`` (необязательный файл) — явное соответствие
  ``LOCATION_ID: company_id``, если владелец его положит в экспорт.

Ежедневные отчёты ``Отчёт_<company_id>_<date>.xlsx`` не читаются: в них есть
персональные данные клиентов, для слотов они не нужны. ``.env`` папки экспорта
не открывается; если в нём или в других файлах встречаются поля, похожие на
токены/пароли, справочник сообщает об этом предупреждением (без значений).

Кеш в памяти: справочник загружается один раз на папку (перечитывается при
изменении папки), значения имён никуда не логируются.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook

from .. import config

logger = logging.getLogger(__name__)

STAFF_FILE_PATTERN = re.compile(r"^yclients_(\d+)_staff_services_price\.xlsx$")
STAFF_SHEET_NAME = "Сотрудники"
STAFF_ID_HEADER = "id сотрудника"
STAFF_NAME_HEADER = "фио"
STAFF_POSITION_HEADER = "должность"
# Необязательные колонки-сужение (запуск 12Б-2): активен / доступен онлайн.
STAFF_ACTIVE_HEADER = "активен"
STAFF_ONLINE_HEADER = "доступен для онлайн-записи"
LOCATIONS_FILE_NAME = "locations.yaml"
SUSPICIOUS_KEYS = ("token", "secret", "password", "passwd", "пароль")
_TRUE_TEXTS = {"да", "true", "1", "yes", "активен", "активна", "on", "включен", "включён"}
_FALSE_TEXTS = {"нет", "false", "0", "no", "уволен", "уволена", "скрыт", "off", "выключен", "выключён"}


@dataclass(frozen=True)
class ExportReference:
    """Справочные данные экспорта YClients (без персональных контактов)."""

    directory: str = ""
    company_ids: tuple[str, ...] = ()
    # (company_id, staff_id) → (имя, должность)
    staff: dict[tuple[str, int], tuple[str, str]] = field(default_factory=dict)
    # (company_id, staff_id) → (активен, доступен для онлайн-записи); None — нет данных
    staff_flags: dict[tuple[str, int], tuple[bool | None, bool | None]] = field(
        default_factory=dict
    )
    # LOCATION_ID → company_id из необязательного config/locations.yaml
    location_companies: dict[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    loaded: bool = False

    @property
    def staff_count(self) -> int:
        return len(self.staff)

    def staff_for(self, company_id: str, staff_id: int | str) -> tuple[str, str] | None:
        """Имя и должность сотрудника из экспорта (None — нет в справочнике)."""
        try:
            key = (str(company_id).strip(), int(staff_id))
        except (TypeError, ValueError):
            return None
        return self.staff.get(key)

    def flags_for(
        self, company_id: str, staff_id: int | str
    ) -> tuple[bool | None, bool | None] | None:
        """Признаки сотрудника из экспорта: (активен, доступен онлайн-записи)."""
        try:
            key = (str(company_id).strip(), int(staff_id))
        except (TypeError, ValueError):
            return None
        return self.staff_flags.get(key)

    def company_for_location(self, location_id: str) -> str:
        """company_id локации из экспортного соответствия (пусто — не задано)."""
        code = str(location_id or "").strip().upper()
        if not code:
            return ""
        return self.location_companies.get(code, "")


def _normalize_header(value: object) -> str:
    """Заголовок колонки без регистра и лишних пробелов."""
    text = str(value if value is not None else "").replace("\u00a0", " ")
    return " ".join(text.lower().replace("ё", "е").split())


def _cell_flag(value: object) -> bool | None:
    """Признак из ячейки xlsx: да/true/1 → True, нет/false/0 → False, пусто → None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if not text:
        return None
    if text in _TRUE_TEXTS:
        return True
    if text in _FALSE_TEXTS:
        return False
    return None


def _read_staff_sheet(
    path: Path,
) -> dict[int, tuple[str, str, bool | None, bool | None]]:
    """Сотрудники из xlsx экспорта: ``staff_id → (имя, должность, активен, онлайн)``.

    Строки, где нет id или имени, пропускаются. Контакты (телефон, email) не
    читаются вообще: для слотов они не нужны. Колонки «Активен» и «Доступен
    для онлайн-записи» необязательны и используются только как сужение.
    """
    result: dict[int, tuple[str, str, bool | None, bool | None]] = {}
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = None
        if STAFF_SHEET_NAME in workbook.sheetnames:
            sheet = workbook[STAFF_SHEET_NAME]
        else:
            for candidate in workbook.worksheets:
                headers = next(candidate.iter_rows(values_only=True), ())
                titles = [_normalize_header(cell) for cell in headers]
                if STAFF_ID_HEADER in titles and STAFF_NAME_HEADER in titles:
                    sheet = candidate
                    break
        if sheet is None:
            return result
        rows = sheet.iter_rows(values_only=True)
        header = next(rows, ())
        titles = [_normalize_header(cell) for cell in header]
        try:
            id_index = titles.index(STAFF_ID_HEADER)
            name_index = titles.index(STAFF_NAME_HEADER)
        except ValueError:
            return result
        position_index = next(
            (
                index
                for index, title in enumerate(titles)
                if title.startswith(STAFF_POSITION_HEADER)
            ),
            None,
        )
        active_index = next(
            (
                index
                for index, title in enumerate(titles)
                if title == STAFF_ACTIVE_HEADER
            ),
            None,
        )
        online_index = next(
            (
                index
                for index, title in enumerate(titles)
                if title.startswith(STAFF_ONLINE_HEADER)
            ),
            None,
        )
        for row in rows:
            if id_index >= len(row) or name_index >= len(row):
                continue
            raw_id = row[id_index]
            if raw_id is None or isinstance(raw_id, bool):
                continue
            try:
                staff_id = int(str(raw_id).strip())
            except (TypeError, ValueError):
                continue
            name = " ".join(str(row[name_index] or "").split())
            if not name:
                continue
            position = ""
            if position_index is not None and position_index < len(row):
                position = " ".join(str(row[position_index] or "").split())
            active = (
                _cell_flag(row[active_index])
                if active_index is not None and active_index < len(row)
                else None
            )
            online = (
                _cell_flag(row[online_index])
                if online_index is not None and online_index < len(row)
                else None
            )
            result[staff_id] = (name, position, active, online)
    finally:
        workbook.close()
    return result


def _read_branch_company_ids(directory: Path) -> set[str]:
    """ID филиалов из имён ``config/branches/<company_id>.yaml``."""
    branches = directory / "config" / "branches"
    if not branches.is_dir():
        return set()
    return {
        item.stem.strip()
        for item in branches.glob("*.yaml")
        if item.stem.strip().isdigit()
    }


def _read_location_companies(directory: Path) -> tuple[dict[str, str], tuple[str, ...]]:
    """Необязательное соответствие ``LOCATION_ID: company_id`` из экспорта."""
    path = directory / "config" / LOCATIONS_FILE_NAME
    if not path.is_file():
        return {}, ()
    try:
        import yaml

        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:  # битый файл не должен ронять бота
        return {}, (f"Файл {LOCATIONS_FILE_NAME} в экспорте не прочитан ({exc}).",)
    if not isinstance(payload, dict):
        return {}, (f"Файл {LOCATIONS_FILE_NAME} в экспорте не похож на словарь.",)
    mapping: dict[str, str] = {}
    for key, value in payload.items():
        code = str(key or "").strip().upper()
        company = str(value if not isinstance(value, dict) else "").strip()
        if code and company.isdigit():
            mapping[code] = company
    return mapping, ()


def _find_suspicious_files(directory: Path) -> tuple[str, ...]:
    """Поля, похожие на токены/пароли, в json/yaml экспорта (без значений)."""
    warnings: list[str] = []
    if (directory / ".env").is_file():
        warnings.append(
            "В папке экспорта есть .env — файл не читается и в работу не берётся."
        )
    for pattern in ("*.json", "config/*.json", "config/*.yaml", "config/*/*.yaml"):
        for path in directory.glob(pattern):
            if path.name.lower().startswith(".env"):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore").lower()
            except OSError:
                continue
            if any(marker in text for marker in SUSPICIOUS_KEYS):
                warnings.append(
                    f"Файл {path.name} в экспорте содержит поля, похожие на "
                    "секреты: значения не читаются, автоматически не используются."
                )
    return tuple(dict.fromkeys(warnings))


_CACHE: dict[str, tuple[float, ExportReference]] = {}


def clear_export_cache() -> None:
    """Сбрасывает кеш справочника экспорта (тесты, смена папки)."""
    _CACHE.clear()


def _directory_stamp(directory: Path) -> float:
    """Метка папки для кеша: время изменения каталога (0 — недоступна)."""
    try:
        return directory.stat().st_mtime
    except OSError:
        return 0.0


def load_export_reference(
    directory: Path | str | None = None,
    *,
    force: bool = False,
) -> ExportReference:
    """Читает справочник экспорта YClients (кеш в памяти, без ПДн в логах).

    ``directory=None`` — путь из ``YCLIENTS_EXPORT_DIR``. Если папка не задана
    или недоступна, возвращается ``loaded=False``: бот работает без справочника
    (company_id из настроек, сотрудники из ответа API).
    """
    folder = Path(directory) if directory is not None else config.yclients_export_dir()
    if folder is None:
        return ExportReference(
            warnings=("YCLIENTS_EXPORT_DIR не задан — работаем без справочника.",)
        )
    try:
        available = folder.is_dir()
    except OSError:
        available = False
    if not available:
        notice = f"Папка экспорта YClients недоступна: {folder}."
        logger.warning(notice)
        return ExportReference(directory=str(folder), warnings=(notice,))

    key = str(folder)
    stamp = _directory_stamp(folder)
    cached = _CACHE.get(key)
    if cached is not None and not force and cached[0] == stamp:
        return cached[1]

    warnings: list[str] = []
    staff: dict[tuple[str, int], tuple[str, str]] = {}
    staff_flags: dict[tuple[str, int], tuple[bool | None, bool | None]] = {}
    company_ids: set[str] = set()
    try:
        for path in sorted(folder.glob("yclients_*_staff_services_price.xlsx")):
            match = STAFF_FILE_PATTERN.match(path.name)
            if match is None:
                continue
            company_id = match.group(1)
            company_ids.add(company_id)
            try:
                rows = _read_staff_sheet(path)
            except Exception as exc:  # битый xlsx не должен ронять бота
                warnings.append(
                    f"Файл сотрудников экспорта для филиала {company_id} не "
                    f"прочитан ({exc.__class__.__name__})."
                )
                continue
            for staff_id, value in rows.items():
                name, position, active, online = value
                staff[(company_id, staff_id)] = (name, position)
                if active is not None or online is not None:
                    staff_flags[(company_id, staff_id)] = (active, online)
    except OSError as exc:
        warnings.append(f"Папка экспорта YClients прочитана частично ({exc}).")

    company_ids.update(_read_branch_company_ids(folder))
    locations, location_warnings = _read_location_companies(folder)
    warnings.extend(location_warnings)
    warnings.extend(_find_suspicious_files(folder))

    reference = ExportReference(
        directory=str(folder),
        company_ids=tuple(sorted(company_ids)),
        staff=staff,
        staff_flags=staff_flags,
        location_companies=locations,
        warnings=tuple(dict.fromkeys(warnings)),
        loaded=True,
    )
    _CACHE[key] = (stamp, reference)
    logger.info(
        "Справочник YClients из экспорта: филиалов %s, сотрудников %s.",
        len(reference.company_ids),
        reference.staff_count,
    )
    return reference


def warm_export_cache() -> str:
    """Загружает справочник при старте и возвращает строку для консоли.

    Персональные данные и пути файлов в строку не попадают: только счётчики.
    """
    try:
        reference = load_export_reference()
    except Exception as exc:  # справочник не должен мешать запуску бота
        logger.warning("Справочник YClients из экспорта не загружен.", exc_info=True)
        return f"YClients: справочник экспорта не загружен ({exc.__class__.__name__})."
    if not reference.loaded:
        return "YClients: справочник экспорта не используется (папка не задана)."
    return (
        "YClients: справочник экспорта загружен — филиалов "
        f"{len(reference.company_ids)}, сотрудников {reference.staff_count}."
    )

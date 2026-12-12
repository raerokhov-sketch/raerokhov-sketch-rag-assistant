"""Сопоставление названий точек из базы знаний с кодами локаций.

Коды и их названия берутся из ``policies/quality_gate.yaml`` (``locations``)
и из данных листа ``01_Профиль бизнеса`` (колонки ``Название`` и
``Синонимы``). Бизнес-названий в коде нет: если политика недоступна,
колонка локаций не используется и возвращается предупреждение.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..config import PROJECT_ROOT

DEFAULT_POLICY_DIR = Path(
    os.getenv("POLICIES_DIR", str(PROJECT_ROOT / "policies"))
)
COMMON_POLICY_FILE = "quality_gate.yaml"
NAME_COLUMN = "Название"
SYNONYMS_COLUMN = "Синонимы"
_LOCATION_COLUMN = "location_id"
_VALUE_SEPARATORS = re.compile(r"[;,\n/|]+")


def normalize_alias(value: object) -> str:
    """Приводит название точки к сравнимому виду."""
    text = str(value or "").lower().replace("ё", "е").replace("\u00a0", " ")
    text = text.replace("—", "-").replace("–", "-")
    return " ".join(text.split())


@dataclass(frozen=True)
class LocationIndex:
    """Алиасы названий точек и их отображаемые названия."""

    aliases: Mapping[str, str]
    labels: Mapping[str, str]
    warnings: tuple[str, ...] = ()

    def resolve(self, raw: object) -> tuple[list[str], list[str]]:
        """Возвращает коды точек и нераспознанные фрагменты значения."""
        value = " ".join(str(raw or "").split())
        if not value:
            return [], []
        codes: list[str] = []
        unknown: list[str] = []
        for token in (part.strip() for part in _VALUE_SEPARATORS.split(value)):
            if not token:
                continue
            matched = self._matches(token)
            if not matched:
                unknown.append(token)
                continue
            codes.extend(code for code in matched if code not in codes)
        return codes, unknown

    def _matches(self, token: str) -> list[str]:
        """Коды, найденные в токене: точное название или вхождение названий."""
        key = normalize_alias(token)
        if not key:
            return []
        direct = self.aliases.get(key)
        if direct:
            return [direct]
        # Значение без разделителя («Лукьяново и Скрипово»): ищем все
        # названия точек, входящие в токен, начиная с самых длинных.
        found: list[str] = []
        for alias in sorted(self.aliases, key=len, reverse=True):
            if alias and alias in key:
                code = self.aliases[alias]
                if code not in found:
                    found.append(code)
        return found


def load_location_index(policy_dir: Path | str | None = None) -> LocationIndex:
    """Читает коды и названия точек из общей политики."""
    directory = Path(policy_dir) if policy_dir else DEFAULT_POLICY_DIR
    path = directory / COMMON_POLICY_FILE
    if not path.is_file():
        return LocationIndex(
            aliases={},
            labels={},
            warnings=(
                f"Политика локаций не найдена ({path.name}): "
                "колонка «Локации» не используется.",
            ),
        )
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        return LocationIndex(
            aliases={},
            labels={},
            warnings=(f"Не удалось прочитать политику локаций: {exc}",),
        )

    aliases: dict[str, str] = {}
    labels: dict[str, str] = {}
    locations = data.get("locations") if isinstance(data, Mapping) else None
    for raw_code, config in (locations or {}).items():
        code = str(raw_code or "").strip()
        if not code:
            continue
        names: Sequence[object] = ()
        if isinstance(config, Mapping):
            names = config.get("names") or ()
        elif isinstance(config, (list, tuple)):
            names = config
        clean_names = [str(name).strip() for name in names if str(name).strip()]
        labels[code] = clean_names[0] if clean_names else code
        for name in (code, *clean_names):
            key = normalize_alias(name)
            if key:
                aliases.setdefault(key, code)
    return LocationIndex(aliases=aliases, labels=labels)


def extend_with_rows(
    index: LocationIndex,
    rows: Sequence[Mapping[str, str]],
) -> LocationIndex:
    """Дополняет индекс названиями и синонимами из листа профиля."""
    aliases = dict(index.aliases)
    labels = dict(index.labels)
    for row in rows:
        code = str(row.get(_LOCATION_COLUMN, "")).strip()
        if not code:
            continue
        name = str(row.get(NAME_COLUMN, "")).strip()
        if name:
            # Название из листа профиля важнее названия из политики: данные —
            # источник истины, политика остаётся запасным вариантом.
            labels[code] = name
            key = normalize_alias(name)
            if key:
                aliases.setdefault(key, code)
        synonyms = str(row.get(SYNONYMS_COLUMN, "")).strip()
        for token in (part.strip() for part in _VALUE_SEPARATORS.split(synonyms)):
            key = normalize_alias(token)
            if key:
                aliases.setdefault(key, code)
    return LocationIndex(aliases=aliases, labels=labels, warnings=index.warnings)

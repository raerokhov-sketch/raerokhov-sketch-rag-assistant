"""Сохранение отчётов Content Quality Gate в JSON."""

import json
import os
from pathlib import Path

from ..config import PROJECT_ROOT
from .quality_models import ValidationReport

VALIDATION_REPORTS_DIR = Path(
    os.getenv(
        "VALIDATION_REPORTS_DIR",
        str(PROJECT_ROOT / "output" / "validation_reports"),
    )
)


def save_validation_report(
    report: ValidationReport,
    publication_id: str,
    *,
    directory: Path = VALIDATION_REPORTS_DIR,
) -> Path:
    """Атомарно сохраняет отчёт в ``output/validation_reports``."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(
        char if char.isalnum() or char in {"-", "_", "."} else "_"
        for char in (publication_id or "draft")
    )
    path = directory / f"{safe_id}.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)
    return path

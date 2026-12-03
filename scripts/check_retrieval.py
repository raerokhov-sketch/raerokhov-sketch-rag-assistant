"""Проверка, что поиск находит данные по контрольным вопросам (без ingest)."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from rag_assistant.retrieval import search_documents  # noqa: E402

QUESTIONS = (
    "Что есть из разливных напитков?",
    "Есть ли живые раки?",
    "Какие акции действуют в Лукьяново?",
)


def main() -> None:
    lines: list[str] = []
    for question in QUESTIONS:
        lines.append("=" * 70)
        lines.append(f"Вопрос: {question}")
        for chunk in search_documents(question):
            preview = chunk.text.replace("\n", " | ")
            lines.append(f"  {chunk.distance:.3f} [{chunk.source}] {preview[:160]}")
    report = "\n".join(lines)
    print(report)
    (PROJECT_ROOT / "storage" / "retrieval_probe.txt").write_text(
        report, encoding="utf-8"
    )


if __name__ == "__main__":
    main()

"""Показывает чанки из вывода chunking, относящиеся к проверочным вопросам.

Запуск:
    python -m rag_assistant chunking > выгрузка
    python scripts/show_chunks_for_questions.py storage/chunking_out.txt
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

QUESTIONS = (
    (
        "До скольки работает салон и как записаться?",
        ("10:00–22:00", "n1411846", "tochkamenzhinskogo"),
    ),
    (
        "Какие наживки есть для рыбалки?",
        ("Опарыш", "Прикормка", "Червь", "Дендробена"),
    ),
    ("Есть ли живые раки?", ("Раки живые",)),
    (
        "Какие акции действуют в Лукьяново?",
        ("Акции отсутствуют",),
    ),
)


def parse_chunks(text: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    source = ""
    buffer: list[str] = []
    collecting = False
    for line in text.splitlines():
        header = re.match(r"=== Документ: (.+?) ===", line)
        if header:
            source = header.group(1)
            continue
        if line.startswith("--- Чанк "):
            if buffer:
                entries.append((source, "\n".join(buffer).strip()))
            buffer = []
            collecting = True
            continue
        if collecting:
            buffer.append(line)
    if buffer:
        entries.append((source, "\n".join(buffer).strip()))
    return entries


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else PROJECT_ROOT / "storage" / "chunking_out.txt"
    text = path.read_text(encoding="utf-8")
    chunks = [chunk for chunk in parse_chunks(text) if chunk[1]]

    blocks: list[str] = []
    for question, keywords in QUESTIONS:
        blocks.append("=" * 70)
        blocks.append(f"Вопрос: {question}")
        blocks.append("=" * 70)
        found = [
            (source, chunk)
            for source, chunk in chunks
            if any(keyword.lower() in chunk.lower() for keyword in keywords)
        ]
        if not found:
            blocks.append("Подходящих чанков не найдено.")
            continue
        for source, chunk in found[:2]:
            preview = chunk if len(chunk) <= 500 else chunk[:500].rstrip() + "…"
            blocks.append(f"[{source}]")
            blocks.append(preview)
            blocks.append("-" * 70)

    report = "\n".join(blocks)
    print(report)
    (PROJECT_ROOT / "storage" / "chunks_for_questions.txt").write_text(
        report, encoding="utf-8"
    )


if __name__ == "__main__":
    main()

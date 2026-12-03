"""Конвертация .docx в Markdown без изменения текста документа.

Сохраняются заголовки по стилям Word, маркированные списки, таблицы и
жёсткие переносы строк. Запуск:

    python scripts/docx_to_md.py data/raw/google/brief_new.docx data/raw/google/brief_new.md
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = PROJECT_ROOT / "data" / "raw" / "google" / "brief_new.docx"
DEFAULT_TARGET = PROJECT_ROOT / "data" / "raw" / "google" / "brief_new.md"

# Уровень Markdown-заголовка для стилей Word. Title и Heading 1 разводятся по
# разным уровням, чтобы название документа осталось заголовком первого уровня.
HEADING_LEVELS = {
    "Title": 1,
    "Heading 1": 2,
    "Heading 2": 3,
    "Heading 3": 4,
    "Heading 4": 5,
    "Heading 5": 6,
    "Heading 6": 6,
}

# Google Docs выгружает маркированные списки символом «·» в обычном абзаце.
LIST_ITEM_RE = re.compile(r"^(?P<indent>[ \t]*)[·•]\s+(?P<body>.*)$", re.DOTALL)
FALSE_FLAGS = {"0", "false", "none", "off"}


def _run_text(run) -> str:
    """Текст одного run с учётом табуляций и жёстких переносов."""
    parts: list[str] = []
    for child in run.iterchildren():
        if child.tag == qn("w:t"):
            parts.append(child.text or "")
        elif child.tag == qn("w:tab"):
            parts.append("\t")
        elif child.tag in (qn("w:br"), qn("w:cr")):
            parts.append("\n")
    return "".join(parts)


def _run_flag(run, tag: str) -> bool:
    """Включён ли флаг форматирования (``w:b`` или ``w:i``) у run."""
    rpr = run.find(qn("w:rPr"))
    if rpr is None:
        return False
    flag = rpr.find(qn(tag))
    if flag is None:
        return False
    value = flag.get(qn("w:val"))
    return value is None or value.lower() not in FALSE_FLAGS


def _apply_markup(text: str, bold: bool, italic: bool) -> str:
    """Оборачивает текст в Markdown-разметку, не трогая крайние пробелы."""
    if not text.strip() or not (bold or italic):
        return text
    leading = text[: len(text) - len(text.lstrip())]
    trailing = text[len(text.rstrip()) :]
    core = text.strip()
    if italic:
        core = f"*{core}*"
    if bold:
        core = f"**{core}**"
    return f"{leading}{core}{trailing}"


def _render_hyperlink(element, document) -> str:
    """Ссылка в виде ``[текст](url)``; пустой текст остаётся как есть."""
    text = "".join(node.text or "" for node in element.iter(qn("w:t")))
    relationship_id = element.get(qn("r:id"))
    target = None
    if relationship_id and relationship_id in document.part.rels:
        target = document.part.rels[relationship_id].target_ref
    if not target or not text.strip():
        return text
    return f"[{text}]({target})"


def _render_inline(paragraph_element, document, formatting: bool = True) -> str:
    """Собирает текст абзаца: run'ы, ссылки и переносы строк."""
    parts: list[str] = []
    for child in paragraph_element.iterchildren():
        if child.tag == qn("w:r"):
            text = _run_text(child)
            if formatting:
                text = _apply_markup(
                    text, _run_flag(child, "w:b"), _run_flag(child, "w:i")
                )
            parts.append(text)
        elif child.tag == qn("w:hyperlink"):
            parts.append(_render_hyperlink(child, document))
    return "".join(parts)


def _as_list_item(text: str) -> str:
    """Превращает абзац с маркером «·» в элемент Markdown-списка."""
    match = LIST_ITEM_RE.match(text)
    if not match:
        return text
    level = len(match.group("indent").expandtabs(4)) // 2
    return f"{'  ' * level}- {match.group('body')}"


def _render_paragraph(paragraph_element, document) -> str:
    """Markdown-представление абзаца: заголовок, список или обычный текст."""
    paragraph = Paragraph(paragraph_element, document)
    style_name = paragraph.style.name if paragraph.style is not None else ""
    level = HEADING_LEVELS.get(style_name)
    if level is not None:
        text = _render_inline(paragraph_element, document, formatting=False)
        return f"{'#' * level} {text.replace(chr(10), ' ').strip()}"
    return _as_list_item(_render_inline(paragraph_element, document))


def _render_cell(cell_element, document) -> str:
    """Текст ячейки: абзацы склеиваются переносом, как в исходной таблице."""
    lines: list[str] = []
    for paragraph_element in cell_element.findall(qn("w:p")):
        text = _render_paragraph(paragraph_element, document).strip()
        if text:
            lines.append(text.replace("\n", "<br>"))
    return "<br>".join(lines).replace("|", r"\|")


def _render_table(table_element, document) -> str:
    """Таблица в формате Markdown; первая строка — заголовок."""
    rows: list[list[str]] = []
    for row_element in table_element.findall(qn("w:tr")):
        cells = [
            _render_cell(cell_element, document)
            for cell_element in row_element.findall(qn("w:tc"))
        ]
        rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    lines = [
        "| " + " | ".join(rows[0]) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows[1:])
    return "\n".join(lines)


def convert_docx(source: Path, target: Path) -> str:
    """Конвертирует документ и сохраняет Markdown рядом с исходником."""
    document = Document(str(source))
    blocks: list[str] = []
    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            text = _render_paragraph(child, document)
            if text.strip():
                blocks.append(text.replace("\n", "  \n"))
        elif child.tag == qn("w:tbl"):
            table = _render_table(child, document)
            if table:
                blocks.append(table)
    markdown = "\n\n".join(blocks).rstrip() + "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(markdown, encoding="utf-8")
    return markdown


def main() -> None:
    parser = argparse.ArgumentParser(description="Конвертация .docx в Markdown.")
    parser.add_argument("source", nargs="?", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("target", nargs="?", type=Path, default=DEFAULT_TARGET)
    args = parser.parse_args()

    if not args.source.is_file():
        raise SystemExit(f"Файл не найден: {args.source}")
    markdown = convert_docx(args.source, args.target)
    print(f"Готово: {args.target} ({len(markdown.splitlines())} строк)")


if __name__ == "__main__":
    main()


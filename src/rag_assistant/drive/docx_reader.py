"""Извлечение текста и таблиц из .docx без сетевых вызовов."""

import io


class DocxParseError(RuntimeError):
    """Не удалось разобрать .docx."""


def docx_to_text(content: bytes) -> str:
    """Возвращает текст документа: абзацы и строки таблиц.

    Таблицы сохраняются построчно через разделитель ``|``, потому что в брифе
    и системном промпте в них лежат частоты публикаций, часы работы и стоп-слова.
    """
    if not content:
        raise DocxParseError("Пустой .docx нельзя разобрать.")
    try:
        from docx import Document

        document = Document(io.BytesIO(content))
    except Exception as exc:  # python-docx бросает разные типы ошибок
        raise DocxParseError(
            "Не удалось разобрать .docx. Файл повреждён или это не документ Word."
        ) from exc

    blocks: list[str] = []
    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if text:
            blocks.append(text)
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                blocks.append(" | ".join(cells))
    return "\n\n".join(blocks)

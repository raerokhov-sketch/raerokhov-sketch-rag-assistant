"""Разбор JSON из ответов LLM с починкой невалидных escape-последовательностей."""

import json
import re

# Допустимые однобуквенные JSON-escape после обратного слэша.
_VALID_ESCAPE_CHARS = frozenset('"\\/bfnrtu')
_HEX4 = re.compile(r"[0-9a-fA-F]{4}")


def repair_invalid_escapes(payload: str) -> str:
    """Экранирует одиночные «\\», не входящие в допустимые JSON-escape.

    Модель отдаёт названия вроде «Креветка Магадан в\\м 70/90» без
    экранирования, и ``json.loads`` падает с «Invalid \\escape». Валидные
    последовательности (``\\n``, ``\\"``, ``\\\\``, ``\\uXXXX``) не меняются.
    """
    text = str(payload)
    result: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char != "\\":
            result.append(char)
            index += 1
            continue
        next_char = text[index + 1 : index + 2]
        if next_char == "u":
            digits = text[index + 2 : index + 6]
            if _HEX4.fullmatch(digits):
                result.append(text[index : index + 6])
                index += 6
            else:
                result.append("\\\\")
                index += 1
            continue
        if next_char and next_char in _VALID_ESCAPE_CHARS:
            result.append(text[index : index + 2])
            index += 2
            continue
        result.append("\\\\")
        index += 1
    return "".join(result)


def loads_lenient(payload: str) -> object:
    """``json.loads`` с повтором разбора после починки невалидных escape."""
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return json.loads(repair_invalid_escapes(payload))

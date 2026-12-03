"""Загрузка системного промпта из файла вместо жёсткого кода."""

import hashlib
from pathlib import Path

from ..config import DRIVE_CACHE_DIR, PROMPT_VERSION

SYSTEM_PROMPT_NAME = "system_prompt.md"
BRIEF_NAME = "brief.md"


class PromptNotAvailable(RuntimeError):
    """Системный промпт ещё не скачан."""


def system_prompt_path() -> Path:
    return DRIVE_CACHE_DIR / SYSTEM_PROMPT_NAME


def brief_path() -> Path:
    return DRIVE_CACHE_DIR / BRIEF_NAME


def load_system_prompt() -> str:
    """Читает системный промпт из файла, полученного синхронизацией Drive."""
    path = system_prompt_path()
    if not path.is_file() or not path.read_text(encoding="utf-8").strip():
        raise PromptNotAvailable(
            "Системный промпт не найден. Выполните "
            "`python -m rag_assistant knowledge-sync`, чтобы скачать его из Google Docs."
        )
    return path.read_text(encoding="utf-8")


def load_brief_excerpt(limit: int = 4000) -> str:
    """Возвращает начало брифа: контакты, аудиторию и ограничения."""
    path = brief_path()
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8")
    return text[:limit]


def prompt_version(prompt: str | None = None) -> str:
    """Версия промпта для namespace кеша ответов."""
    source = prompt if prompt is not None else load_system_prompt()
    digest = hashlib.sha256(f"{PROMPT_VERSION}:{source}".encode("utf-8")).hexdigest()
    return digest[:12]

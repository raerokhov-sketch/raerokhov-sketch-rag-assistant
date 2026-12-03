"""Состояние диалога с ботом (в памяти процесса)."""

from dataclasses import dataclass

MODES = ("plan", "ideas", "quick", "draft", "check", "post")
MODE_TITLES = {
    "plan": "Контент-план",
    "ideas": "Идеи по плану",
    "quick": "Быстрый запрос",
    "draft": "Черновик поста",
    "check": "Проверка текста",
    "post": "Готовый пост",
}
DRAFT_VARIANTS = 3


@dataclass
class Session:
    """Текущее состояние диалога для одного чата."""

    mode: str | None = None
    location_id: str | None = None
    awaiting_text: bool = False

    def reset(self) -> None:
        self.mode = None
        self.location_id = None
        self.awaiting_text = False


class SessionStore:
    """Хранит сессии в памяти: бот не пишет состояние на диск."""

    def __init__(self) -> None:
        self._sessions: dict[int, Session] = {}

    def get(self, chat_id: int) -> Session:
        return self._sessions.setdefault(chat_id, Session())

    def reset(self, chat_id: int) -> Session:
        session = self.get(chat_id)
        session.reset()
        return session

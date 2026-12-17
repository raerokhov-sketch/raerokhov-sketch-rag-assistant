"""Состояние шага визуала: по chat_id, с pub_id, временем создания и TTL.

Хранилище живёт на объекте бота и не сбрасывается `Session.reset()` и показом
меню — поэтому кнопки визуала не «теряют» активное состояние между апдейтами.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Callable

VISUAL_STATE_TTL = timedelta(minutes=30)
VISUAL_STAGE_QUESTION = "question"
VISUAL_STAGE_DRAFT = "draft"
VISUAL_ACTIONS = ("post", "draft", "free_slots", "current")


@dataclass(frozen=True)
class VisualPending:
    """Активное (или истёкшее) состояние шага визуала для одного чата."""

    action: str = "post"
    stage: str = VISUAL_STAGE_QUESTION
    location_id: str = ""
    request_text: str = ""
    publication_id: str = ""
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    def is_expired(
        self,
        now: datetime | None = None,
        ttl: timedelta = VISUAL_STATE_TTL,
    ) -> bool:
        moment = now or datetime.now(timezone.utc)
        return (moment - self.created_at) > ttl

    def refreshed(self, *, publication_id: str = "") -> "VisualPending":
        """Продлевает состояние (новое created_at) и привязывает к черновику."""
        return replace(
            self,
            publication_id=publication_id or self.publication_id,
            created_at=datetime.now(timezone.utc),
        )


class VisualStateStore:
    """Хранит состояние визуала по chat_id; TTL проверяет вызывающая сторона."""

    def __init__(
        self,
        *,
        ttl: timedelta = VISUAL_STATE_TTL,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._ttl = ttl
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._pending: dict[int, VisualPending] = {}

    @property
    def ttl(self) -> timedelta:
        return self._ttl

    def now(self) -> datetime:
        return self._clock()

    def set(self, chat_id: int, pending: VisualPending) -> VisualPending:
        self._pending[int(chat_id)] = pending
        return pending

    def get(self, chat_id: int) -> VisualPending | None:
        return self._pending.get(int(chat_id))

    def take(self, chat_id: int) -> VisualPending | None:
        return self._pending.pop(int(chat_id), None)

    def clear(self, chat_id: int) -> None:
        self._pending.pop(int(chat_id), None)

    def is_expired(self, pending: VisualPending) -> bool:
        return pending.is_expired(self._clock(), self._ttl)

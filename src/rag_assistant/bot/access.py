"""Проверка доступа к боту по списку Telegram user id (закрыт по умолчанию).

Проверка выполняется на транспортном слое (``bot/app.py``) до разбора апдейта,
распознавания речи и обращений к модели. Пустой список означает «не отвечаем
никому»; для чужих апдейтов в лог пишется только числовой id отправителя и тип
апдейта, без текста, не чаще одной записи в минуту на один id.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

ALLOWED_VAR_NAME = "ALLOWED_TELEGRAM_USER_IDS"
# Не чаще одной записи в минуту на один id отправителя.
ACCESS_LOG_INTERVAL_SECONDS = 60.0
EMPTY_LIST_WARNING = (
    f"{ALLOWED_VAR_NAME} не задан: бот не отвечает никому"
)
ACCESS_COUNT_TEXT = "{var}: разрешённых id — {count}"

_DIGITS = re.compile(r"\d+")
# Типы апдейтов Bot API, которые умеет называть лог.
UPDATE_KINDS = (
    "message",
    "edited_message",
    "channel_post",
    "edited_channel_post",
    "callback_query",
    "inline_query",
    "chosen_inline_result",
    "shipping_query",
    "pre_checkout_query",
    "poll",
    "poll_answer",
    "my_chat_member",
    "chat_member",
    "chat_join_request",
    "message_reaction",
    "message_reaction_count",
    "business_connection",
    "business_message",
    "edited_business_message",
    "deleted_business_messages",
)


def _short_value(value: str) -> str:
    """Короткая безопасная форма некорректного значения для предупреждения."""
    text = str(value or "")
    if not text:
        return "пусто"
    if len(text) <= 2:
        return "***"
    return f"{text[:2]}…"


def parse_allowed_user_ids(
    raw: object, *, variable: str = ALLOWED_VAR_NAME
) -> tuple[tuple[int, ...], tuple[str, ...]]:
    """Разбирает список id через запятую: возвращает ``(ids, warnings)``.

    Некорректные значения (не числа, пустые элементы, пробелы вместо чисел)
    игнорируются с предупреждением. Если валидных id не осталось, результат
    равен пустому списку — бот молчит.
    """
    text = str(raw or "")
    if not text.strip():
        return (), ()
    ids: list[int] = []
    warnings: list[str] = []
    for index, item in enumerate(text.split(","), start=1):
        value = item.strip()
        if not value:
            warnings.append(
                f"{variable}: пустой элемент №{index} в списке id игнорируется."
            )
            continue
        if not _DIGITS.fullmatch(value) or int(value) <= 0:
            warnings.append(
                f"{variable}: значение «{_short_value(value)}» не является "
                "числовым Telegram id и игнорируется."
            )
            continue
        number = int(value)
        if number not in ids:
            ids.append(number)
    return tuple(ids), tuple(warnings)


def update_sender_id(update: dict) -> int | None:
    """Числовой id отправителя апдейта или ``None``."""
    if not isinstance(update, dict):
        return None
    for value in update.values():
        if not isinstance(value, dict):
            continue
        sender = value.get("from")
        if not isinstance(sender, dict):
            continue
        identifier = sender.get("id")
        if identifier is None:
            continue
        try:
            return int(identifier)
        except (TypeError, ValueError):
            return None
    return None


def update_kind(update: dict) -> str:
    """Тип апдейта (``message``, ``callback_query`` и т. п.)."""
    if not isinstance(update, dict):
        return "unknown"
    for key in UPDATE_KINDS:
        if key in update:
            return key
    return "unknown"


def startup_messages(allowed_ids: tuple[int, ...] | list[int] | set[int]) -> tuple[str, ...]:
    """Строки стартового лога: предупреждение о пустом списке и количество id."""
    count = len(tuple(allowed_ids or ()))
    lines: list[str] = []
    if count == 0:
        lines.append(f"{EMPTY_LIST_WARNING}.")
    lines.append(ACCESS_COUNT_TEXT.format(var=ALLOWED_VAR_NAME, count=count))
    return tuple(lines)


@dataclass
class AccessGuard:
    """Фильтр апдейтов по списку разрешённых id с ограничением записей в лог."""

    allowed_ids: tuple[int, ...] = ()
    clock: Callable[[], float] = time.monotonic
    log_interval: float = ACCESS_LOG_INTERVAL_SECONDS
    _last_logged: dict[int, float] = field(default_factory=dict, repr=False)

    @classmethod
    def from_raw(
        cls,
        raw: object,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> tuple["AccessGuard", tuple[str, ...]]:
        """Создаёт фильтр из строки настроек; возвращает ещё и предупреждения."""
        ids, warnings = parse_allowed_user_ids(raw)
        return cls(allowed_ids=ids, clock=clock), warnings

    @property
    def is_empty(self) -> bool:
        return not self.allowed_ids

    def allows(self, update: dict) -> bool:
        """Пустой список запрещает всё; иначе — только id из списка."""
        if not self.allowed_ids:
            return False
        sender = update_sender_id(update)
        return sender is not None and sender in self.allowed_ids

    def log_denied(self, update: dict) -> None:
        """Пишет в лог только id и тип апдейта, не чаще раза в минуту на id."""
        sender = update_sender_id(update)
        if sender is not None:
            now = self.clock()
            last = self._last_logged.get(sender)
            if last is not None and now - last < self.log_interval:
                return
            self._last_logged[sender] = now
        logger.warning(
            "Апдейт отклонён проверкой доступа: id=%s, тип=%s",
            sender if sender is not None else "неизвестен",
            update_kind(update),
        )

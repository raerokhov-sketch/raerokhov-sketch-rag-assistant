"""Логика Telegram-бота: режимы, вызов ассистента, ответы.

Бот не публикует контент, не пишет в Google Sheets и не генерирует изображения.
"""

from dataclasses import dataclass
from datetime import date

from ..knowledge.locations import LOCATION_NAMES
from . import keyboards
from .client import split_message
from .session import DRAFT_VARIANTS, MODE_TITLES, MODES, SessionStore

STATUS_READY = "Готов к проверке"
STATUS_FIX = "Требует правки"
STATUS_PREFIX = "Статус:"
ACCESS_DENIED_TEXT = (
    "Доступ ограничен: бот работает только для владельца и контент-менеджера."
)
MODE_HINTS = {
    "ideas": "Пришлите готовый план текстом или «-», чтобы взять темы из базы.",
    "quick": "Опишите бизнес-задачу: что и для какой аудитории нужно.",
    "draft": "Опишите идею поста.",
    "check": "Пришлите текст поста на проверку.",
    "post": "Пришлите основу поста: факты, услугу или товар.",
}
MENU_TEXT = (
    "Контент-ассистент. Выберите режим:\n"
    "1. Контент-план\n2. Идеи по плану\n3. Быстрый запрос\n"
    "4. Черновик поста\n5. Проверка текста\n6. Готовый пост\n\n"
    "Бот не публикует контент: результат всегда в статусе "
    "«Готов к проверке» или «Требует правки»."
)
NO_PLAN_TEXT = (
    "Для этой локации пока нет сохранённого контент-плана, поэтому идеи "
    "по плану построить не из чего.\n\n"
    "Предлагаю режим «Быстрый запрос»: опишите бизнес-задачу — пришлю "
    "4–5 идей по базе знаний."
)


@dataclass(frozen=True)
class OutgoingMessage:
    """Сообщение, которое нужно отправить в Telegram."""

    chat_id: int
    text: str
    reply_markup: dict | None = None


def _default_assistant():
    from ..content.assistant import ContentAssistant

    return ContentAssistant()


def _location_title(location_id: str | None) -> str:
    return LOCATION_NAMES.get(location_id or "", location_id or "не выбрана")


def format_reply(reply) -> str:
    """Добавляет статус и контекст к ответу ассистента."""
    text = reply.render().strip()
    if STATUS_PREFIX not in text:
        text = f"{text}\n\n{STATUS_PREFIX} {reply.status}"
    header = (
        f"Локация: {_location_title(reply.location_id)}\n"
        f"Режим: {MODE_TITLES.get(reply.mode, reply.mode)}\n"
    )
    return f"{header}\n{text}"


class TelegramBot:
    """Обрабатывает обновления Telegram и возвращает ответы для отправки."""

    def __init__(
        self,
        assistant=None,
        *,
        assistant_factory=None,
        allowed_user_ids=(),
        sessions: SessionStore | None = None,
    ) -> None:
        self._assistant = assistant
        self._assistant_factory = assistant_factory or _default_assistant
        self._allowed = set(allowed_user_ids)
        self._sessions = sessions if sessions is not None else SessionStore()

    # --- публичный вход ---------------------------------------------------

    def handle(self, update: dict) -> list[OutgoingMessage]:
        """Преобразует обновление Telegram в список ответов."""
        callback = update.get("callback_query")
        if isinstance(callback, dict):
            return self._handle_callback(callback)
        message = update.get("message")
        if isinstance(message, dict):
            return self._handle_message(message)
        return []

    # --- внутренняя логика ------------------------------------------------

    @property
    def assistant(self):
        if self._assistant is None:
            self._assistant = self._assistant_factory()
        return self._assistant

    def _is_allowed(self, user: dict | None) -> bool:
        if not self._allowed:
            return True
        return (user or {}).get("id") in self._allowed

    def _handle_message(self, message: dict) -> list[OutgoingMessage]:
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return []
        if not self._is_allowed(message.get("from")):
            return [OutgoingMessage(int(chat_id), ACCESS_DENIED_TEXT)]

        text = str(message.get("text") or "").strip()
        if not text:
            return [
                OutgoingMessage(
                    int(chat_id),
                    "Поддерживаются только текстовые запросы.",
                    keyboards.main_menu(),
                )
            ]

        command = text.split()[0].lower()
        if command in {"/start", "/menu", "/help"}:
            self._sessions.reset(int(chat_id))
            return [
                OutgoingMessage(int(chat_id), MENU_TEXT, keyboards.main_menu())
            ]
        if command in {"/cancel", "/reset"}:
            self._sessions.reset(int(chat_id))
            return [
                OutgoingMessage(
                    int(chat_id),
                    "Диалог сброшен. Выберите режим.",
                    keyboards.main_menu(),
                )
            ]

        session = self._sessions.get(int(chat_id))
        if session.awaiting_text and session.mode and session.location_id:
            return self._dispatch(int(chat_id), session.mode, session.location_id, text)

        return [
            OutgoingMessage(
                int(chat_id),
                "Сначала выберите режим и локацию.",
                keyboards.main_menu(),
            )
        ]


    def _handle_callback(self, callback: dict) -> list[OutgoingMessage]:
        chat_id = ((callback.get("message") or {}).get("chat") or {}).get("id")
        if chat_id is None:
            return []
        if not self._is_allowed(callback.get("from")):
            return [OutgoingMessage(int(chat_id), ACCESS_DENIED_TEXT)]

        data = str(callback.get("data") or "")
        session = self._sessions.get(int(chat_id))

        if data == "menu":
            session.reset()
            return [OutgoingMessage(int(chat_id), MENU_TEXT, keyboards.main_menu())]

        if data.startswith("mode:"):
            mode = data.split(":", 1)[1]
            if mode not in MODES:
                return [OutgoingMessage(int(chat_id), "Неизвестный режим.")]
            session.mode = mode
            session.location_id = None
            session.awaiting_text = False
            return [
                OutgoingMessage(
                    int(chat_id),
                    f"Режим: {MODE_TITLES[mode]}. Выберите локацию:",
                    keyboards.locations_menu(),
                )
            ]

        if data.startswith("loc:"):
            location_id = data.split(":", 1)[1]
            if session.mode is None:
                return [OutgoingMessage(int(chat_id), MENU_TEXT, keyboards.main_menu())]
            session.location_id = location_id
            if session.mode == "plan":
                return [
                    OutgoingMessage(
                        int(chat_id),
                        f"Локация: {_location_title(location_id)}. "
                        "Выберите период плана:",
                        keyboards.periods_menu(),
                    )
                ]
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    int(chat_id),
                    f"Локация: {_location_title(location_id)}.\n"
                    f"{MODE_HINTS.get(session.mode, 'Пришлите запрос текстом.')}",
                )
            ]

        if data.startswith("period:"):
            days = int(data.split(":", 1)[1] or 7)
            if session.mode != "plan" or not session.location_id:
                return [OutgoingMessage(int(chat_id), MENU_TEXT, keyboards.main_menu())]
            return self._run(
                int(chat_id),
                lambda: self.assistant.plan(session.location_id, date.today(), days),
                session,
            )

        return [
            OutgoingMessage(
                int(chat_id), "Неизвестная команда.", keyboards.main_menu()
            )
        ]

    def _has_plan(self, location_id: str) -> bool:
        """Проверяет, есть ли сохранённый план для локации в локальном реестре."""
        registry = getattr(self.assistant, "registry", None)
        if registry is None:
            return False
        try:
            return any(
                plan.get("location_id") == location_id
                for plan in registry.plans(limit=50)
            )
        except Exception:
            return False

    def _dispatch(
        self,
        chat_id: int,
        mode: str,
        location_id: str,
        text: str,
    ) -> list[OutgoingMessage]:
        if mode == "ideas":
            stripped = text.strip()
            if stripped in {"-", "—", ""} and not self._has_plan(location_id):
                return [
                    OutgoingMessage(
                        chat_id, NO_PLAN_TEXT, keyboards.no_plan_menu()
                    )
                ]
            source_plan = None if stripped in {"-", "—", ""} else text
            call = lambda: self.assistant.ideas(location_id, source_plan=source_plan)
        elif mode == "quick":
            call = lambda: self.assistant.quick(location_id, text)
        elif mode == "draft":
            call = lambda: self.assistant.draft(location_id, text, DRAFT_VARIANTS)
        elif mode == "check":
            call = lambda: self.assistant.check(location_id, text)
        elif mode == "post":
            call = lambda: self.assistant.post(location_id, text)
        elif mode == "plan":
            call = lambda: self.assistant.plan(location_id, date.today(), 7)
        else:
            return [
                OutgoingMessage(chat_id, "Неизвестный режим.", keyboards.main_menu())
            ]
        return self._run(chat_id, call, self._sessions.get(chat_id))

    def _run(self, chat_id: int, call, session) -> list[OutgoingMessage]:
        try:
            reply = call()
        except Exception as exc:  # сеть, модель, база знаний
            return [
                OutgoingMessage(
                    chat_id,
                    f"{STATUS_FIX}: не удалось получить ответ.\n{exc}",
                    keyboards.after_reply_menu(),
                )
            ]

        session.reset()
        parts = split_message(format_reply(reply))
        messages = [OutgoingMessage(chat_id, part) for part in parts]
        messages[-1] = OutgoingMessage(
            chat_id, messages[-1].text, keyboards.after_reply_menu()
        )
        return messages


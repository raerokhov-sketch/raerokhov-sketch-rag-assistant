"""Логика Telegram-бота: режимы, вызов ассистента, ответы.

Бот не публикует контент, не пишет в Google Sheets и не генерирует изображения.
"""

from dataclasses import dataclass, replace
from datetime import date, timedelta
import re

from ..knowledge.locations import LOCATION_NAMES
from ..content.facts import assess_request_coverage, collect_facts
from ..content.drafts import (
    POST_DRAFTS_DIR,
    POST_SOURCE_MODE_IDEA,
    POST_SOURCE_MODE_PLAN,
)
from ..content.policies import (
    foreign_niche_markers,
    load_content_policy,
    load_platform_rule,
    niche_for_location,
    supply_confirmation_markers_for_location,
    supply_note_triggers_for_location,
)
from ..content.plan_editor import (
    PlanEditError,
    PlanNoChangeError,
    apply_plan_edit,
    validate_plan_drafts,
)
from ..content.plan_parser import parse_plan_reply
from ..content.post_generator import (
    PostGenerationError,
    generate_post,
    load_recent_publications,
)
from ..content.post_prompt import supply_note_required
from ..content.post_source import (
    POST_SOURCE_IDEA,
    POST_SOURCE_UNSUPPORTED,
    build_idea_row,
    detect_post_request,
    next_row,
    project_today,
    rows_for_date,
)
from ..content.post_style import load_post_style
from ..content.quality_gate import validate_post_draft
from ..content.sheet_writer import approve_post
from ..content.quality_models import QualityGateError
from ..content.quality_reports import save_validation_report
from ..sheets.errors import PlanDateConflictError, SheetsError
from . import keyboards
from .client import split_message
from .session import DRAFT_VARIANTS, MODE_TITLES, MODES, SessionStore

STATUS_READY = "Готов к проверке"
STATUS_FIX = "Требует правки"
STATUS_PREFIX = "Статус:"
MAX_PLAN_REGENERATIONS = 5
MAX_PREVIOUS_TOPICS_IN_SESSION = 10
SAVE_PLAN_COMMANDS = {"сохрани план", "сохранить план", "save plan"}
CANCEL_PLAN_COMMANDS = {"отмена плана", "отмени план", "cancel plan"}
# Общеязыковые маркеры: фраза означает «сделай план заново», а не правку.
PLAN_REGENERATION_MARKERS = (
    "перегенерируй",
    "перегенерировать",
    "переделай",
    "переделаем",
    "переделать",
    "сделай новый",
    "сделай новую",
    "сделай другой",
    "другой вариант",
    "новый вариант",
    "мне не нравится",
    "не нравится",
    "не то",
    "заново",
    "новый план",
    "другой план",
)
# Явные слотовые команды: это правка, даже если есть маркер регенерации.
PLAN_SLOT_EDIT_MARKERS = ("пункт", "местами", "акци", "замени", "придумай")
PLAN_WISH_NOISE = {"план", "плана", "пожалуйста", "давай", "его", "этот", "эту"}
ACCESS_DENIED_TEXT = (
    "Доступ ограничен: бот работает только для владельца и контент-менеджера."
)
MODE_HINTS = {
    "ideas": "Пришлите готовый план текстом или «-», чтобы взять темы из базы.",
    "quick": "Опишите бизнес-задачу: что и для какой аудитории нужно.",
    "draft": "Опишите идею поста.",
    "check": "Пришлите текст поста на проверку.",
    "post": (
        "Пришлите идею или дату плана: «по плану», «на завтра», "
        "«на 11 декабря», «следующий пост». Без текста будет план на сегодня."
    ),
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


POST_PUB_ID_HINT = (
    "Публикации по pub-… не собираю: напишите идею или дату плана — "
    "например, «на завтра»."
)
POST_NO_PLAN_TEXT = (
    "На эту дату строки плана нет. Пришлите идею поста текстом "
    "или сформируйте план в режиме «Контент-план»."
)
POST_APPROVED_TEXT = (
    "На эту дату пост уже утверждён (строка {plan_id}). "
    "Пришлите идею или выберите другую дату."
)
POST_MULTIPLE_TEXT = "На эту дату несколько строк плана. Выберите нужную:"
POST_READ_ERROR = (
    "Не удалось прочитать лист 12: {error}. Пришлите идею поста текстом."
)
POST_IDEA_FOREIGN_TEXT = (
    "Идея похожа на другую нишу (маркеры: {markers}). "
    "Подтвердите: отправьте «подтверждаю» или пришлите другую идею."
)
POST_IDEA_DECLINE_TEXT = (
    "Хорошо. Пришлите другую идею или дату плана — например, «на завтра»."
)
POST_IDEA_CONFIRM_PREFIXES = ("подтвержд",)
POST_IDEA_CONFIRM_WORDS = {"да", "верно", "все верно", "ок", "хорошо"}
POST_IDEA_DECLINE_WORDS = {"нет", "отмена", "не надо", "другая идея"}
POST_CONFIRM_WORDS = {
    "утверждаю",
    "утвердить",
    "подтверждаю",
    "approve",
    "да",
}
POST_CONFIRM_PREFIXES = ("утвержд", "подтвержд")
# Просьбы подтвердить наличие после превью: фактов наличия в индексе нет.
POST_STOCK_PHRASES = (
    "все товары в наличии",
    "все в наличии",
    "в наличии",
    "подтверждаю наличие",
    "подтвердить наличие",
)
POST_STOCK_UNSUPPORTED_TEXT = (
    "Не могу подтвердить наличие: колонка «Наличие» не входит в "
    "проиндексированные факты, а политика требует формулировку "
    "«Наличие уточняйте перед поездкой». Черновик не изменён."
)
POST_CONFIRM_HINT_TEXT = (
    "Черновик готов. Отправьте «утверждаю», чтобы записать его в лист 11, "
    "или воспользуйтесь кнопками «Перегенерировать»/«Отмена»."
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


def _default_plan_edit_llm():
    """LLM для правки плана: ленивый OpenAI-клиент из .env."""

    def chat(system: str, user: str, temperature: float) -> str:
        from ..config import CHAT_MODEL, create_openai_client

        response = create_openai_client().chat.completions.create(
            model=CHAT_MODEL,
            temperature=temperature,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        return response.choices[0].message.content or ""

    return chat


def _default_writer():
    from ..config import (
        GOOGLE_SERVICE_ACCOUNT_JSON,
        GOOGLE_SHEET_PLANS,
        GOOGLE_SHEET_PUBLICATIONS,
        GOOGLE_SHEETS_RETRIES,
        GOOGLE_SHEETS_TIMEOUT,
        GOOGLE_SPREADSHEET_ID,
    )
    from ..sheets.client import GoogleSheetsClient
    from ..sheets.writer import SheetsWriter

    client = GoogleSheetsClient(
        service_account_json=GOOGLE_SERVICE_ACCOUNT_JSON,
        spreadsheet_id=GOOGLE_SPREADSHEET_ID,
        retries=GOOGLE_SHEETS_RETRIES,
        timeout=GOOGLE_SHEETS_TIMEOUT,
    )
    return SheetsWriter(
        client,
        plans_sheet=GOOGLE_SHEET_PLANS,
        publications_sheet=GOOGLE_SHEET_PUBLICATIONS,
    )


def _location_title(location_id: str | None) -> str:
    return LOCATION_NAMES.get(location_id or "", location_id or "не выбрана")


def format_reply(reply, *, include_issues: bool = True) -> str:
    """Добавляет статус и контекст к ответу ассистента."""
    if include_issues:
        text = reply.render().strip()
    else:
        text = f"{reply.text.strip()}\n\n{STATUS_PREFIX} {reply.status}"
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
        writer_factory=None,
        post_generator_factory=None,
        facts_factory=None,
        plan_edit_llm_factory=None,
        allowed_user_ids=(),
        sessions: SessionStore | None = None,
    ) -> None:
        self._assistant = assistant
        self._assistant_factory = assistant_factory or _default_assistant
        self._writer_factory = writer_factory
        self._post_generator_factory = post_generator_factory or (lambda: generate_post)
        self._facts_factory = facts_factory or collect_facts
        self._plan_edit_llm_factory = plan_edit_llm_factory
        self._allowed = set(allowed_user_ids)
        self._sessions = sessions if sessions is not None else SessionStore()

    def _get_writer(self):
        if self._writer_factory is None:
            return _default_writer()
        return self._writer_factory()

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
        session = self._sessions.get(int(chat_id))
        if not text:
            if (
                session.awaiting_text
                and session.mode == "post"
                and session.location_id
            ):
                return self._handle_post_request(
                    int(chat_id), session, session.location_id, ""
                )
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

        lowered = " ".join(text.lower().replace("ё", "е").split())
        if lowered in SAVE_PLAN_COMMANDS:
            return self._save_pending_plan(int(chat_id), session)
        if lowered in CANCEL_PLAN_COMMANDS:
            return self._cancel_pending_plan(int(chat_id), session)
        if session.awaiting_plan_edit or (
            session.mode == "plan" and session.pending_plans
        ):
            return self._edit_pending_plan(int(chat_id), session, text)
        if (
            session.awaiting_post_confirmation
            and session.pending_post
            and session.mode == "post"
        ):
            return self._handle_post_confirmation_text(int(chat_id), session, text)
        if (
            session.awaiting_post_idea_confirmation
            and session.mode == "post"
            and session.location_id
        ):
            return self._resolve_post_idea_confirmation(
                int(chat_id), session, text
            )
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
            if session.location_id and session.location_id != location_id:
                self._reset_plan_history(session)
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
            if session.mode == "draft":
                return self._start_draft_mode(int(chat_id), session, location_id)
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
            new_key = (session.location_id, date.today(), days)
            if (
                session.previous_plan_key is not None
                and session.previous_plan_key != new_key
            ):
                self._reset_plan_history(session)
            return self._run_plan(int(chat_id), session, days, plan_key=new_key)

        if data == "plan:save":
            return self._save_pending_plan(int(chat_id), session)
        if data == "plan:cancel":
            return self._cancel_pending_plan(chat_id, session)
        if data == "plan:regen":
            if not session.mode or not session.location_id:
                return [OutgoingMessage(chat_id, "Выберите режим и локацию заново.")]
            return self._run_plan(
                int(chat_id), session, self._pending_plan_days(session), is_regen=True
            )
        if data == "plan:edit":
            if not session.pending_plans:
                return [OutgoingMessage(chat_id, "Нет плана для правки.")]
            session.awaiting_plan_edit = True
            return [
                OutgoingMessage(
                    chat_id,
                    "Опишите правку плана: например «Поменяй местами 3 и 4» "
                    "или «Убери акцию в пункте 5».",
                    keyboards.plan_retry_actions(),
                )
            ]
        if data in {
            "plan:conflict_replace",
            "plan:conflict_skip",
            "plan:conflict_cancel",
        }:
            action = data.split(":", 1)[1]
            if action.startswith("conflict_"):
                action = action[len("conflict_") :]
            return self._resolve_plan_conflicts(int(chat_id), session, action)

        if data.startswith("gp:"):
            return self._generate_plan_post(
                int(chat_id), session, data.split(":", 1)[1]
            )
        if data == "post:approve":
            return self._approve_pending_post(int(chat_id), session)
        if data == "post:regen":
            if not session.pending_post_plan:
                return [OutgoingMessage(int(chat_id), "Нет плана для перегенерации.")]
            plan_row = session.pending_post_plan
            if plan_row.get("plan_id"):
                return self._generate_plan_post(
                    int(chat_id), session, plan_row.get("plan_id", "")
                )
            return self._generate_ready_post(
                int(chat_id),
                session,
                plan_row,
                catalog_miss=session.pending_post_catalog_miss,
                idea_source=True,
            )
        if data == "post:cancel":
            session.reset()
            return [
                OutgoingMessage(
                    int(chat_id),
                    "Черновик отменён. В таблицу ничего не записано.",
                    keyboards.main_menu(),
                )
            ]

        return [
            OutgoingMessage(
                int(chat_id), "Неизвестная команда.", keyboards.main_menu()
            )
        ]

    def _start_draft_mode(
        self, chat_id: int, session, location_id: str
    ) -> list[OutgoingMessage]:
        """Показывает draft-планы локации; иначе старый режим идеи."""
        try:
            writer = self._writer_factory() if self._writer_factory else None
            rows = (
                [
                    row
                    for row in writer.read_plans()
                    if str(row.get("status", "")).strip().lower() == "draft"
                    and row.get("location_id") == location_id
                ]
                if writer is not None
                else []
            )
        except Exception:
            rows = []
        if not rows:
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    f"Нет draft-планов для «{_location_title(location_id)}». "
                    "Опишите идею поста текстом.",
                    keyboards.after_reply_menu(),
                )
            ]
        session.awaiting_text = False
        session.pending_post = None
        session.pending_post_plan = None
        session.pending_post_report = None
        session.awaiting_post_confirmation = False
        return [
            OutgoingMessage(
                chat_id,
                f"Локация: {_location_title(location_id)}. "
                "Выберите строку контент-плана:",
                keyboards.plan_choices(rows),
            )
        ]

    def _safe_plans(self, writer) -> list[dict]:
        try:
            return list(writer.read_plans())
        except Exception:
            return []

    def _recent_publications(self, writer, location_id: str) -> list[dict]:
        try:
            return load_recent_publications(writer, location_id, days=30)
        except Exception:
            return []

    def _handle_post_request(self, chat_id: int, session, location_id: str, text: str):
        request = detect_post_request(text, today=self._today())
        if request.kind == POST_SOURCE_UNSUPPORTED:
            return [
                OutgoingMessage(
                    chat_id, POST_PUB_ID_HINT, keyboards.after_reply_menu()
                )
            ]
        if self._writer_factory is None:
            return self._run(
                chat_id,
                lambda: self.assistant.post(location_id, request.idea or text),
                session,
            )
        if request.kind == POST_SOURCE_IDEA:
            return self._start_idea_post(
                chat_id, session, location_id, request.idea
            )
        return self._start_plan_post(chat_id, session, location_id, request)

    def _today(self):
        return project_today()

    def _start_plan_post(self, chat_id: int, session, location_id: str, request):
        try:
            writer = self._writer_factory()
            rows = list(writer.read_plans())
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    POST_READ_ERROR.format(error=exc),
                    keyboards.after_reply_menu(),
                )
            ]
        if request.follow_next:
            row = next_row(rows, location_id, self._today())
            candidates = [row] if row is not None else []
        else:
            target = request.date or self._today()
            candidates = rows_for_date(rows, location_id, target)
        if not candidates:
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id, POST_NO_PLAN_TEXT, keyboards.no_plan_menu()
                )
            ]
        if len(candidates) != 1:
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    POST_MULTIPLE_TEXT,
                    keyboards.plan_choices(candidates),
                )
            ]
        row = dict(candidates[0])
        status = str(row.get("status", "")).strip().lower()
        if status not in {"", "draft"}:
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    POST_APPROVED_TEXT.format(
                        plan_id=row.get("plan_id", "")
                    ),
                    keyboards.after_reply_menu(),
                )
            ]
        if not status:
            row["status"] = "draft"
        return self._generate_ready_post(chat_id, session, row, writer=writer)

    def _start_idea_post(self, chat_id: int, session, location_id: str, idea: str):
        idea = " ".join(str(idea or "").split())
        if not idea:
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id, POST_NO_PLAN_TEXT, keyboards.no_plan_menu()
                )
            ]
        try:
            foreign = foreign_niche_markers(idea, location_id)
        except Exception:
            foreign = ()
        if foreign:
            session.pending_post_idea = idea
            session.awaiting_post_idea_confirmation = True
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    POST_IDEA_FOREIGN_TEXT.format(
                        markers=", ".join(foreign[:5])
                    ),
                    keyboards.after_reply_menu(),
                )
            ]
        return self._generate_idea_post(
            chat_id, session, location_id, idea
        )

    def _resolve_post_idea_confirmation(
        self, chat_id: int, session, text: str
    ):
        normalized = " ".join(text.lower().replace("ё", "е").split())
        idea = session.pending_post_idea or ""
        confirmed = normalized in POST_IDEA_CONFIRM_WORDS or any(
            normalized.startswith(prefix)
            for prefix in POST_IDEA_CONFIRM_PREFIXES
        )
        if confirmed and idea:
            session.awaiting_post_idea_confirmation = False
            session.pending_post_idea = None
            return self._generate_idea_post(
                chat_id, session, session.location_id, idea
            )
        if normalized in POST_IDEA_DECLINE_WORDS:
            session.awaiting_post_idea_confirmation = False
            session.pending_post_idea = None
            session.awaiting_text = True
            return [
                OutgoingMessage(
                    chat_id,
                    POST_IDEA_DECLINE_TEXT,
                    keyboards.after_reply_menu(),
                )
            ]
        session.awaiting_post_idea_confirmation = False
        session.pending_post_idea = None
        return self._handle_post_request(
            chat_id, session, session.location_id, text
        )

    def _handle_post_confirmation_text(self, chat_id: int, session, text: str):
        """Текст после превью: подтверждение, вежливый отказ по наличию, подсказка."""
        normalized = " ".join(text.lower().replace("ё", "е").split())
        report = session.pending_post_report
        allow_approve = getattr(report, "decision", "") == "approve"
        confirmed = normalized in POST_CONFIRM_WORDS or normalized.startswith(
            POST_CONFIRM_PREFIXES
        )
        if confirmed:
            return self._approve_pending_post(chat_id, session)
        if any(phrase in normalized for phrase in POST_STOCK_PHRASES):
            return [
                OutgoingMessage(
                    chat_id,
                    POST_STOCK_UNSUPPORTED_TEXT,
                    keyboards.post_actions(allow_approve=allow_approve),
                )
            ]
        return [
            OutgoingMessage(
                chat_id,
                POST_CONFIRM_HINT_TEXT,
                keyboards.post_actions(allow_approve=allow_approve),
            )
        ]

    def _generate_idea_post(
        self, chat_id: int, session, location_id: str, idea: str
    ):
        facts_factory = self._facts_factory or collect_facts
        facts = facts_factory(location_id, platform="Telegram")
        try:
            coverage = assess_request_coverage(
                idea, location_id, collection=self._collection()
            )
            catalog_miss = not coverage.covered
        except Exception:
            catalog_miss = True
        plan_row = build_idea_row(
            location_id,
            idea,
            date_value=self._today(),
            format_name=self._default_post_format(location_id),
        )
        return self._generate_ready_post(
            chat_id,
            session,
            plan_row,
            facts=facts,
            catalog_miss=catalog_miss,
            idea_source=True,
        )

    def _collection(self):
        return getattr(self._assistant, "_collection", None)

    def _default_post_format(self, location_id: str):
        try:
            policy = load_content_policy(niche_for_location(location_id))
            rule = load_platform_rule(policy, "Telegram")
            return rule.allowed_formats[0] if rule.allowed_formats else ""
        except Exception:
            return ""

    def _generate_plan_post(
        self, chat_id: int, session, plan_id: str
    ):
        writer = None
        try:
            writer = self._writer_factory()
            plan_row = writer.find_plan_row(plan_id)
            if plan_row is None:
                return [OutgoingMessage(chat_id, f"План {plan_id} не найден.")]
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось подготовить черновик: {exc}",
                    keyboards.main_menu(),
                )
            ]
        return self._generate_ready_post(
            chat_id, session, plan_row, writer=writer
        )

    def _generate_ready_post(
        self,
        chat_id: int,
        session,
        plan_row,
        *,
        writer=None,
        facts=None,
        catalog_miss: bool = False,
        idea_source: bool = False,
    ):
        try:
            if writer is None:
                writer = self._writer_factory()
            location_id = str(plan_row.get("location_id", ""))
            facts_factory = self._facts_factory or collect_facts
            facts = facts or facts_factory(location_id, platform="Telegram")
            try:
                style = load_post_style(
                    getattr(writer, "client", None),
                    location_id=location_id,
                    allowed_cta=tuple(facts.all_cta()),
                )
                style_text = style.text
                style_warnings = style.warnings
            except Exception:
                style_text = ""
                style_warnings = ()
            triggers = supply_note_triggers_for_location(location_id)
            require_supply = supply_note_required(
                plan_row, facts, triggers
            )
            generator = self._post_generator_factory()
            recent = self._recent_publications(writer, location_id)
            draft = generator(
                plan_row,
                platform="Telegram",
                facts=facts,
                today=self._today(),
                style_examples=style_text,
                style_warnings=style_warnings,
                recent_publications=recent,
                catalog_miss=catalog_miss,
                require_supply_note=require_supply,
                source_mode=(POST_SOURCE_MODE_IDEA if idea_source else POST_SOURCE_MODE_PLAN),
            )
            if idea_source:
                draft = replace(draft, source_mode=POST_SOURCE_MODE_IDEA)
            report = validate_post_draft(
                draft,
                plan_row=plan_row,
                facts=facts,
                today=self._today(),
                recent_publications=recent,
                require_supply_note=require_supply,
                no_claims_as_warning=catalog_miss,
            )
            report_path = save_validation_report(
                report, draft.publication_id
            )
        except PostGenerationError as exc:
            rows = [
                row
                for row in (self._safe_plans(writer) if writer else [])
                if row.get("plan_id") == plan_row.get("plan_id", "")
            ]
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось сгенерировать пост: {exc}",
                    keyboards.plan_choices(rows)
                    if rows
                    else keyboards.after_reply_menu(),
                )
            ]
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось подготовить черновик: {exc}",
                    keyboards.main_menu(),
                )
            ]
        session.pending_post = draft
        session.pending_post_plan = plan_row
        session.pending_post_report = report
        session.pending_post_path = (
            POST_DRAFTS_DIR / f"{draft.publication_id}.json"
        )
        session.pending_post_supply = require_supply
        session.pending_post_catalog_miss = catalog_miss
        session.awaiting_post_confirmation = True
        session.awaiting_post_idea_confirmation = False
        session.pending_post_idea = None
        return [
            OutgoingMessage(
                chat_id,
                self._format_post_preview(draft, report, report_path),
                keyboards.post_actions(
                    allow_approve=report.decision == "approve"
                ),
            )
        ]

    def _format_post_preview(self, draft, report, report_path):
        lines = [
            "Черновик поста",
            f"Дата: {draft.date}",
            f"Заголовок: {draft.title}",
            "",
            draft.text,
            "",
            f"CTA: {draft.cta}",
            f"Хештеги: {draft.hashtags or '—'}",
            f"Визуал: {draft.visual_description or '—'}",
        ]
        if draft.notes:
            technical = [
                line.strip()
                for line in str(draft.notes).splitlines()
                if line.strip().startswith("!")
            ]
            if technical:
                lines.extend(["", "Что проверить:"])
                lines.extend(
                    f"- {line.lstrip('!').strip()}" for line in technical
                )
        status = STATUS_READY if report.decision == "approve" else STATUS_FIX
        lines.extend(
            [
                "",
                f"Статус: {status}",
                f"CQG: {report.decision} · score {report.score:.1f}",
            ]
        )
        problems = [
            issue
            for issue in report.issues
            if issue.severity in {"error", "warning"}
        ]
        if problems:
            lines.append("Замечания:")
            lines.extend(
                f"- [{issue.severity}] {issue.message}"
                for issue in problems[:10]
            )
        lines.append(f"Отчёт: {report_path}")
        return "\n".join(lines)

    def _approve_pending_post(
        self, chat_id: int, session
    ) -> list[OutgoingMessage]:
        if not session.pending_post or not session.pending_post_report:
            return [
                OutgoingMessage(
                    chat_id,
                    "Нет черновика для утверждения.",
                    keyboards.main_menu(),
                )
            ]
        report = session.pending_post_report
        if report.decision != "approve":
            return [
                OutgoingMessage(
                    chat_id,
                    "Утверждение невозможно: CQG "
                    f"{report.decision}. В лист 11 ничего не записано.\n"
                    + "\n".join(
                        f"- [{issue.severity}] {issue.message}"
                        for issue in report.issues[:10]
                    ),
                    keyboards.post_actions(allow_approve=False),
                )
            ]
        try:
            writer = self._writer_factory()
            plan_row = session.pending_post_plan or {}
            facts_factory = self._facts_factory or collect_facts
            facts = facts_factory(
                plan_row.get("location_id", ""), platform="Telegram"
            )
            record = approve_post(
                session.pending_post,
                writer,
                facts=facts,
                plan_row=plan_row or None,
                recent_publications=self._recent_publications(
                    writer, str(plan_row.get("location_id", ""))
                ),
                require_supply_note=session.pending_post_supply,
                no_claims_as_warning=session.pending_post_catalog_miss,
            )
        except QualityGateError as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"CQG: {exc.report.decision}. В лист 11 ничего не записано.",
                    keyboards.post_actions(allow_approve=False),
                )
            ]
        except SheetsError as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось утвердить пост: {exc}",
                    keyboards.post_actions(),
                )
            ]
        session.reset()
        return [
            OutgoingMessage(
                chat_id,
                f"Пост утверждён: {record['publication_id']}. "
                "Лист 11 обновлён, лист 12 связан. "
                "В соцсети ничего не публикуется; published_at пуст.",
                keyboards.main_menu(),
            )
        ]

    def _reset_plan_history(self, session) -> None:
        """Забывает темы прошлого плана: смена локации или периода."""
        session.previous_plan_topics = ()
        session.previous_plan_key = None
        session.plan_regen_count = 0

    def _cancel_pending_plan(self, chat_id: int, session) -> list[OutgoingMessage]:
        """Отменяет сохранение, но помнит темы и счётчик перегенераций."""
        topics = session.previous_plan_topics
        plan_key = session.previous_plan_key
        regen_count = session.plan_regen_count
        session.reset()
        session.previous_plan_topics = topics
        session.previous_plan_key = plan_key
        session.plan_regen_count = regen_count
        return [
            OutgoingMessage(
                chat_id,
                "Сохранение отменено. В таблицу ничего не записано.",
                keyboards.main_menu(),
            )
        ]

    def _pending_plan_days(self, session) -> int:
        if session.pending_period_start and session.pending_period_end:
            return max(
                1,
                (session.pending_period_end - session.pending_period_start).days + 1,
            )
        return 7

    def _plan_regen_request(self, instruction: str) -> tuple[bool, str]:
        """Фраза просит перегенерировать план? Возвращает флаг и пожелание."""
        normalized = " ".join(
            str(instruction or "").lower().replace("ё", "е").split()
        )
        if not any(
            marker in normalized for marker in PLAN_REGENERATION_MARKERS
        ):
            return False, ""
        if any(marker in normalized for marker in PLAN_SLOT_EDIT_MARKERS):
            return False, ""
        wish = normalized
        for marker in sorted(
            PLAN_REGENERATION_MARKERS, key=len, reverse=True
        ):
            wish = wish.replace(marker, " ")
        wish = re.sub(r"[^0-9a-zа-я]+", " ", wish)
        words = [
            word
            for word in wish.split()
            if word not in PLAN_WISH_NOISE
        ]
        return True, " ".join(words).strip()

    def _run_plan(
        self,
        chat_id: int,
        session,
        days: int,
        *,
        is_regen: bool = False,
        plan_key: tuple | None = None,
        extra_instruction: str = "",
    ) -> list[OutgoingMessage]:
        """Показывает план и предлагает сохранить его в лист 12."""
        start = date.today()
        session.pending_period_start = start
        session.pending_period_end = start + timedelta(days=days - 1)
        current_key = plan_key or (session.location_id, start, days)
        same_request = session.previous_plan_key == current_key
        if (
            is_regen
            and same_request
            and session.plan_regen_count >= MAX_PLAN_REGENERATIONS
        ):
            return [
                OutgoingMessage(
                    chat_id,
                    "Лимит перегенераций исчерпан, измените период или отмените план",
                    keyboards.plan_retry_actions(),
                )
            ]
        previous_topics: tuple[str, ...] = ()
        regen_nonce = 0
        if same_request:
            previous_topics = tuple(session.previous_plan_topics)
            # Перегенерация всегда идёт мимо кеша: nonce 1, 2, 3, ...
            regen_nonce = session.plan_regen_count + 1 if is_regen else 0
        try:
            reply = self.assistant.plan(
                session.location_id,
                start,
                days,
                previous_topics=previous_topics,
                regen_nonce=regen_nonce,
                extra_instruction=extra_instruction,
            )
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"{STATUS_FIX}: не удалось получить план.\n{exc}",
                    keyboards.plan_retry_actions(),
                )
            ]

        fact_issues = [
            issue
            for issue in reply.issues
            if issue.code in {"no_facts", "location_facts_missing"}
        ]
        critical_issues = [issue for issue in reply.issues if issue.critical]
        warning_issues = [issue for issue in reply.issues if issue.severity == "warning"]

        drafts = list(getattr(reply, "plan_drafts", ()) or ())
        parse_error = ""
        if not drafts:
            try:
                drafts = parse_plan_reply(
                    reply.text,
                    location_id=session.location_id,
                    start=start,
                    days=days,
                )
            except Exception as exc:
                parse_error = str(exc)

        session.pending_period_start = start
        session.pending_period_end = start + timedelta(days=days - 1)
        session.pending_plans = tuple(drafts)
        topics = tuple(
            " ".join(str(draft.topic).split())
            for draft in drafts
            if str(draft.topic).strip()
        )[:MAX_PREVIOUS_TOPICS_IN_SESSION]
        session.previous_plan_topics = topics
        session.previous_plan_key = current_key
        session.plan_regen_count = (
            session.plan_regen_count + 1 if same_request else 0
        )

        text = (
            self._format_plan_drafts(drafts)
            if drafts
            else format_reply(reply, include_issues=False)
        )

        if critical_issues:
            text += (
                "\n\nПлан не записан: есть критические замечания. "
                "Исправьте план или перегенерируйте."
            )
            if fact_issues:
                text += (
                    "\nСохранение недоступно: в базе знаний нет профиля локации "
                    "или подтверждённых фактов."
                )
            text += "\n\nКритические замечания:\n" + "\n".join(
                self._issue_line(issue) for issue in critical_issues[:10]
            )
            if warning_issues:
                text += "\n\nПредупреждения:\n" + "\n".join(
                    self._issue_line(issue) for issue in warning_issues[:10]
                )
            session.awaiting_plan_confirmation = False
            session.awaiting_plan_edit = False
            session.pending_conflicts = ()
            session.pending_plan_issues = tuple(critical_issues) + tuple(
                warning_issues
            )
            return [
                OutgoingMessage(
                    chat_id, text, keyboards.plan_retry_actions()
                )
            ]

        if not drafts:
            text += (
                "\n\nПлан не записан: не удалось разобрать план. "
                f"{parse_error}".rstrip()
            )
            session.awaiting_plan_confirmation = False
            session.awaiting_plan_edit = False
            session.pending_conflicts = ()
            session.pending_plan_issues = tuple(warning_issues)
            return [
                OutgoingMessage(
                    chat_id, text, keyboards.plan_retry_actions()
                )
            ]

        session.awaiting_plan_confirmation = True
        session.awaiting_plan_edit = False
        session.pending_conflicts = ()
        session.pending_plan_issues = tuple(warning_issues)
        text += (
            f"\n\nГотово к сохранению: {len(drafts)} строк. "
            "Нажмите «Сохранить план» или напишите «сохрани план»."
        )
        if warning_issues:
            text += "\n\nПредупреждения:\n" + "\n".join(
                self._issue_line(issue) for issue in warning_issues[:10]
            )
        keyboard = keyboards.plan_actions()

        parts = split_message(text)
        messages = [OutgoingMessage(chat_id, part) for part in parts]
        messages[-1] = OutgoingMessage(chat_id, messages[-1].text, keyboard)
        return messages

    def _issue_line(self, issue) -> str:
        fragment = getattr(issue, "fragment", "") or getattr(issue, "evidence", "")
        line = f"- {issue.code}: {issue.message}"
        if fragment:
            line += f" — фраза: «{fragment}»"
        return line

    def _format_plan_drafts(self, drafts) -> str:
        lines = ["Контент-план:"]
        for index, draft in enumerate(drafts, start=1):
            topic = " ".join(str(draft.topic).split()) or "—"
            idea = " ".join(str(draft.idea).split())
            line = (
                f"{index}. {draft.date} · {draft.day_of_week} · "
                f"{draft.format} · {topic}"
            )
            if idea:
                line += f" — {idea}"
            free_slots = " ".join(str(getattr(draft, "free_slots", "")).split())
            if free_slots:
                line += f" (свободные окошки: {free_slots})"
            lines.append(line)
        return "\n".join(lines)

    def _edit_pending_plan(
        self, chat_id: int, session, instruction: str
    ) -> list[OutgoingMessage]:
        if not session.pending_plans:
            return [
                OutgoingMessage(chat_id, "Нет плана для правки.", keyboards.main_menu())
            ]
        is_regen, wish = self._plan_regen_request(instruction)
        if is_regen:
            if not session.mode or not session.location_id:
                return [
                    OutgoingMessage(chat_id, "Выберите режим и локацию заново.")
                ]
            return self._run_plan(
                chat_id,
                session,
                self._pending_plan_days(session),
                is_regen=True,
                extra_instruction=wish,
            )
        llm = (
            self._plan_edit_llm_factory()
            if self._plan_edit_llm_factory is not None
            else None
        )
        start = session.pending_period_start or date.today()
        end = session.pending_period_end or start
        days = max(1, (end - start).days + 1)
        facts = None
        try:
            facts_factory = self._facts_factory or collect_facts
            facts = facts_factory(
                session.location_id or "", platform="Telegram"
            )
        except Exception:
            facts = None
        try:
            edited = apply_plan_edit(
                session.pending_plans,
                instruction,
                llm=llm,
                facts=facts,
                location_id=session.location_id or "",
            )
        except PlanNoChangeError as exc:
            session.awaiting_plan_edit = False
            keyboard = (
                keyboards.plan_actions()
                if session.awaiting_plan_confirmation
                else keyboards.plan_retry_actions()
            )
            return [OutgoingMessage(chat_id, str(exc), keyboard)]
        except PlanEditError as exc:
            session.awaiting_plan_edit = True
            return [
                OutgoingMessage(
                    chat_id,
                    f"Правка не применена: {exc}",
                    keyboards.plan_retry_actions(),
                )
            ]

        issues = validate_plan_drafts(
            edited,
            location_id=session.location_id or "",
            start=start,
            days=days,
            facts=facts,
            stock_markers=supply_confirmation_markers_for_location(
                session.location_id or ""
            ),
        )
        critical = [issue for issue in issues if issue.critical]
        warnings = [issue for issue in issues if issue.severity == "warning"]
        session.pending_plans = tuple(edited)
        session.pending_plan_issues = tuple(issues)
        session.pending_conflicts = ()
        session.awaiting_plan_edit = False
        session.previous_plan_topics = tuple(
            " ".join(str(draft.topic).split())
            for draft in edited
            if str(draft.topic).strip()
        )[:MAX_PREVIOUS_TOPICS_IN_SESSION]
        text = self._format_plan_drafts(edited)
        if critical:
            session.awaiting_plan_confirmation = False
            text += "\n\nПлан не записан: есть критические замечания.\n"
            text += "\n".join(self._issue_line(issue) for issue in critical[:10])
            if warnings:
                text += "\n\nПредупреждения:\n" + "\n".join(
                    self._issue_line(issue) for issue in warnings[:10]
                )
            return [
                OutgoingMessage(
                    chat_id, text, keyboards.plan_retry_actions()
                )
            ]
        session.awaiting_plan_confirmation = True
        text += "\n\nПравка применена. Готово к сохранению."
        if warnings:
            text += "\n\nПредупреждения:\n" + "\n".join(
                self._issue_line(issue) for issue in warnings[:10]
            )
        return [OutgoingMessage(chat_id, text, keyboards.plan_actions())]

    def _save_pending_plan(
        self, chat_id: int, session
    ) -> list[OutgoingMessage]:
        if not session.pending_plans or not session.awaiting_plan_confirmation:
            return [
                OutgoingMessage(
                    chat_id,
                    "Нет плана для сохранения. Сначала сформируйте контент-план.",
                    keyboards.main_menu(),
                )
            ]
        try:
            writer = self._writer_factory()
            outcome = writer.append_plans(session.pending_plans)
        except PlanDateConflictError as exc:
            session.pending_conflicts = tuple(exc.conflicts)
            dates = ", ".join(
                f"{item.date} / {item.location_id}" for item in exc.conflicts
            )
            return [
                OutgoingMessage(
                    chat_id,
                    "На эти даты уже есть план с другим plan_id:\n"
                    + dates
                    + "\nВыберите: заменить, пропустить или отменить.",
                    keyboards.plan_conflict_actions(),
                )
            ]
        except SheetsError as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось сохранить план: {exc}\n"
                    "План остался в сессии — можно повторить.",
                    keyboards.plan_actions(),
                )
            ]
        except Exception as exc:
            return [
                OutgoingMessage(
                    chat_id,
                    f"Не удалось сохранить план: {exc}",
                    keyboards.plan_actions(),
                )
            ]

        session.reset()
        return [
            OutgoingMessage(
                chat_id,
                f"План сохранён в лист 12. Создано: {len(outcome.created)}, "
                f"пропущено дублей: {len(outcome.skipped)}, "
                f"проверено чтением: {'да' if outcome.verified else 'нет'}.",
                keyboards.main_menu(),
            )
        ]

    def _resolve_plan_conflicts(
        self, chat_id: int, session, action: str
    ) -> list[OutgoingMessage]:
        if action == "cancel":
            return self._cancel_pending_plan(chat_id, session)
        if not session.pending_conflicts:
            return self._save_pending_plan(chat_id, session)

        if action == "replace":
            try:
                writer = self._writer_factory()
                writer.delete_plans(
                    [item.existing_plan_id for item in session.pending_conflicts]
                )
            except Exception as exc:
                return [
                    OutgoingMessage(
                        chat_id,
                        f"Не удалось заменить конфликтные даты: {exc}",
                        keyboards.plan_conflict_actions(),
                    )
                ]
            session.pending_conflicts = ()
            return self._save_pending_plan(chat_id, session)

        if action == "skip":
            blocked = {
                (item.location_id, item.date)
                for item in session.pending_conflicts
            }
            drafts = [
                draft
                for draft in session.pending_plans
                if (draft.location_id, draft.date) not in blocked
            ]
            if not drafts:
                session.reset()
                return [
                    OutgoingMessage(
                        chat_id,
                        "Все строки плана конфликтуют с существующими. "
                        "Ничего не записано.",
                        keyboards.main_menu(),
                    )
                ]
            try:
                writer = self._writer_factory()
                outcome = writer.append_plans(drafts)
            except Exception as exc:
                return [
                    OutgoingMessage(
                        chat_id,
                        f"Не удалось сохранить план: {exc}",
                        keyboards.plan_conflict_actions(),
                    )
                ]
            session.reset()
            return [
                OutgoingMessage(
                    chat_id,
                    "Сохранено без конфликтных дат. Создано: "
                    f"{len(outcome.created)}, пропущено: {len(outcome.skipped)}.",
                    keyboards.main_menu(),
                )
            ]

        return [
            OutgoingMessage(
                chat_id,
                "Неизвестное действие.",
                keyboards.main_menu(),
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
            return self._handle_post_request(
                chat_id, self._sessions.get(chat_id), location_id, text
            )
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


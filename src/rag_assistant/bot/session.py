"""Состояние диалога с ботом (в памяти процесса)."""

from dataclasses import dataclass, field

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
    pending_plans: tuple = ()
    pending_period_start: object | None = None
    pending_period_end: object | None = None
    awaiting_plan_confirmation: bool = False
    awaiting_plan_edit: bool = False
    pending_plan_issues: tuple = ()
    pending_conflicts: tuple = ()
    previous_plan_topics: tuple[str, ...] = ()
    previous_plan_key: tuple | None = None
    plan_regen_count: int = 0
    pending_post: object | None = None
    pending_story: object | None = None
    pending_story_id: str = ""
    pending_report_path: object | None = None
    pending_post_plan: dict | None = None
    pending_post_report: object | None = None
    pending_post_path: object | None = None
    # Снимок окон расписания последнего черновика «Свободных окошек»:
    # (ScheduleSlots, tomorrow_slots, дата) — нужен, чтобы перерисовать карточку
    # на фирменном фоне без повторного чтения таблицы.
    slots_context: object | None = None
    # Явно названные даты «Свободных окошек» (по одной ScheduleSlots на дату):
    # карточка и пост строятся из одних и тех же секций; пусто — прежняя пара
    # «сегодня + завтра утром» из slots_context.
    slots_days: tuple = ()
    # Минуты закрытия из часов работы локации (None — правило не применялось).
    slots_close_minutes: int | None = None
    # Запрос «Свободных окошек», отложенный из-за устаревшего файла расписания:
    # пост по устаревшим окнам формируется только по явному подтверждению.
    pending_stale_slots: dict | None = None
    # Контакты карточки окошек (адрес, телефон, Telegram, запись, часы) из
    # профиля локации: строки готовит обработчик, когда факты уже под рукой.
    slots_contacts: tuple[str, ...] = ()
    post_format: str = "post"
    awaiting_post_confirmation: bool = False
    pending_post_idea: str | None = None
    awaiting_post_idea_confirmation: bool = False
    pending_clarification: dict | None = None
    pending_post_supply: bool = False
    pending_post_catalog_miss: bool = False
    visual_mode: str | None = None
    awaiting_visual_answer: bool = False
    # «Стиль» у картинки окошек: ждём одну фразу с пожеланием по оформлению.
    awaiting_visual_style: bool = False
    pending_visual_request: str | None = None
    pending_visual_action: str | None = None
    pending_visual_location: str | None = None
    visual_template_found: bool = False
    visual_generated: bool = False
    # Макет из медиабанка уже с брендом: второй логотип не накладываем.
    visual_template_branded: bool = False
    # «Утверждаю, нужно сформировать визуал»: после визуала сразу утвердить.
    pending_visual_approve: bool = False
    user_visual_paths: list = field(default_factory=list)
    # Исходные изображения визуала ДО наложения бренда (для сторис и повторного
    # брендирования): бренд поста в сторис не попадает, логотип не дублируется.
    visual_original_paths: list = field(default_factory=list)
    # Последний утверждённый пост: визуал к нему можно выбрать и после смены
    # режима/локации; сбрасывается только новым утверждением или после
    # применения визуала (и по TTL 24 часа).
    last_approved: dict | None = None
    # Запрос, ожидающий выбора локации (режим уже определён по фразе).
    deferred_request: str | None = None
    # «Визуал уже выбран (…). Изменить?» — ждём «Изменить»/«Оставить».
    awaiting_visual_change_confirm: bool = False
    # «Новый пост на эту дату»: разрешаем строку, которая уже утверждена.
    allow_approved_date: bool = False
    # Второй пост на утверждённую дату: спрашиваем подтверждение перед листом 11.
    second_post_pending: bool = False
    second_post_existing_publication: str = ""
    awaiting_second_post_confirm: bool = False
    second_post_confirmed: bool = False

    def reset(self) -> None:
        self.mode = None
        self.location_id = None
        self.awaiting_text = False
        self.pending_plans = ()
        self.pending_period_start = None
        self.pending_period_end = None
        self.awaiting_plan_confirmation = False
        self.awaiting_plan_edit = False
        self.pending_plan_issues = ()
        self.pending_conflicts = ()
        self.previous_plan_topics = ()
        self.previous_plan_key = None
        self.plan_regen_count = 0
        self.pending_post = None
        self.pending_story = None
        self.pending_story_id = ""
        self.pending_report_path = None
        self.pending_post_plan = None
        self.pending_post_report = None
        self.pending_post_path = None
        self.slots_context = None
        self.slots_days = ()
        self.slots_close_minutes = None
        self.pending_stale_slots = None
        self.slots_contacts = ()
        self.post_format = "post"
        self.awaiting_post_confirmation = False
        self.pending_post_idea = None
        self.awaiting_post_idea_confirmation = False
        self.pending_clarification = None
        self.pending_post_supply = False
        self.pending_post_catalog_miss = False
        self.visual_mode = None
        self.awaiting_visual_answer = False
        self.awaiting_visual_style = False
        self.pending_visual_request = None
        self.pending_visual_action = None
        self.pending_visual_location = None
        self.visual_template_found = False
        self.visual_generated = False
        self.visual_template_branded = False
        self.pending_visual_approve = False
        self.user_visual_paths = []
        self.visual_original_paths = []
        # last_approved намеренно не сбрасывается: он живёт до нового
        # утверждения, применения визуала или истечения TTL (24 часа).
        self.deferred_request = None
        self.awaiting_visual_change_confirm = False
        self.allow_approved_date = False
        self.second_post_pending = False
        self.second_post_existing_publication = ""
        self.awaiting_second_post_confirm = False
        self.second_post_confirmed = False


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

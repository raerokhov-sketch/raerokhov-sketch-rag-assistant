"""Загрузка настроек проекта из .env."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")
RAW_DATA_DIR = PROJECT_ROOT / "data" / "raw"
DEMO_DATA_DIR = RAW_DATA_DIR / "demo"
# hnswlib на Windows не открывает файлы индекса по путям с кириллицей
# (например, C:\Users\Роман Ерохов\...), поэтому по умолчанию ChromaDB
# хранится в ASCII-каталоге вне профиля пользователя. Путь переопределяется
# переменной окружения CHROMA_PATH в .env; значение должно быть ASCII-путём.
DEFAULT_CHROMA_DIR = r"C:\ai_content\chroma"
CHROMA_DIR = Path(
    os.getenv("CHROMA_PATH", "").strip() or DEFAULT_CHROMA_DIR
).expanduser()
CHROMA_COLLECTION = "documents"
KNOWLEDGE_COLLECTION = "knowledge"
KNOWLEDGE_DIR = PROJECT_ROOT / "storage" / "knowledge"
SCHEMA_VERSION = 2
# Папки внутри data/raw, которые не участвуют в индексации демо-документов.
EXCLUDED_RAW_DIRS = frozenset({"demo"})

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_BASE_URL = os.getenv(
    "OPENAI_BASE_URL",
    "https://api.proxyapi.ru/openai/v1",
).strip()
CHAT_MODEL = os.getenv("CHAT_MODEL", "gpt-4o-mini").strip()
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "text-embedding-3-small").strip()
CHAT_TEMPERATURE = float(os.getenv("CHAT_TEMPERATURE", "0"))
IMAGE_MODEL = os.getenv("IMAGE_MODEL", "gpt-image-2").strip() or "gpt-image-2"
TRANSCRIBE_MODEL = os.getenv("TRANSCRIBE_MODEL", "whisper-1").strip() or "whisper-1"
# Подсказка для Whisper: словарь названий и частых фраз локаций.
DEFAULT_TRANSCRIBE_PROMPT = (
    "Точка Красоты, Бабушкинская, Беляево, Миклухо-Маклая, Менжинского, "
    "Жидкий хлеб, Лукьяново, Скрипово, свободные окошки, "
    "раки, разливное пиво, маникюр, пост на завтра, утверждаю"
)
TRANSCRIBE_PROMPT = (
    os.getenv("TRANSCRIBE_PROMPT", DEFAULT_TRANSCRIBE_PROMPT).strip()
    or DEFAULT_TRANSCRIBE_PROMPT
)
# Обязательный вопрос о визуале перед подготовкой поста/черновиков в боте.
VISUAL_GATE = os.getenv("VISUAL_GATE", "true").strip().lower() in {"1", "true", "yes"}
# Политика «реклама алкоголя в публичных текстах»: soft / block / warn.
# Пусто — фильтрация отключена (прежнее поведение). Источник истины для
# рантайма — content.alcohol.policy_mode(); константа нужна для наглядности.
ALCOHOL_POLICY = os.getenv("ALCOHOL_POLICY", "").strip().lower()
PROJECT_TIMEZONE = os.getenv("PROJECT_TIMEZONE", "Europe/Moscow").strip() or "Europe/Moscow"

DRIVE_PROVIDER = os.getenv("DRIVE_PROVIDER", "public").strip() or "public"
KNOWLEDGE_SHEET_ID = os.getenv("KNOWLEDGE_SHEET_ID", "").strip()
BRIEF_DOC_ID = os.getenv("BRIEF_DOC_ID", "").strip()
PROMPT_DOC_ID = os.getenv("PROMPT_DOC_ID", "").strip()
MEDIA_FOLDER_ID = os.getenv("MEDIA_FOLDER_ID", "").strip()
DRIVE_SYNC_ON_START = os.getenv("DRIVE_SYNC_ON_START", "false").strip().lower() in {
    "1",
    "true",
    "yes",
}
DRIVE_CACHE_DIR = PROJECT_ROOT / os.getenv(
    "DRIVE_CACHE_DIR",
    "data/raw/google",
).strip().replace("/", os.sep)

# Расписание мастеров (свободные окна). ID публичной таблицы Google Sheets
# (нативная таблица, экспортируется в xlsx только на чтение). Пусто — фича
# отключена: команды и бот сообщают, что расписание не подключено.
# SCHEDULE_SHEET_NAME — имя листа в книге; пусто — первый лист.
SCHEDULE_SHEET_ID = os.getenv("SCHEDULE_SHEET_ID", "").strip()
SCHEDULE_SHEET_NAME = os.getenv("SCHEDULE_SHEET_NAME", "").strip()
# Пост «Свободные окошки»: показывать имена мастеров (только имя, без
# фамилии). false — общий список времён начала окон без имён.
SLOTS_POST_SHOW_MASTERS = os.getenv(
    "SLOTS_POST_SHOW_MASTERS", "true"
).strip().lower() in {"1", "true", "yes"}
# Показ свободных окон временами НАЧАЛА записи: шаг вариантов внутри
# свободного интервала, минимальная длительность услуги (последнее начало =
# конец интервала минус эта величина) и лимиты вариантов в группе должности и
# во всём посте. Значения по умолчанию — 180/60/4/8.
SLOTS_STEP_MINUTES = int(os.getenv("SLOTS_STEP_MINUTES", "180") or "180")
SLOTS_MIN_SERVICE_MINUTES = int(
    os.getenv("SLOTS_MIN_SERVICE_MINUTES", "60") or "60"
)
# Запуск 12Б-6: минимальное свободное окно после времени начала записи
# (стрижка 30 минут — норма) и отступ от текущего времени для сегодняшней
# даты (начала не раньше «сейчас по МСК + 60 минут»). Значения по умолчанию —
# 30 и 60; для других дат отступ не применяется.
DEFAULT_SLOTS_MIN_GAP_MINUTES = 30
DEFAULT_SLOTS_LEAD_MINUTES = 60
SLOTS_MIN_GAP_MINUTES = int(
    os.getenv("SLOTS_MIN_GAP_MINUTES", str(DEFAULT_SLOTS_MIN_GAP_MINUTES))
    or str(DEFAULT_SLOTS_MIN_GAP_MINUTES)
)
SLOTS_LEAD_MINUTES = int(
    os.getenv("SLOTS_LEAD_MINUTES", str(DEFAULT_SLOTS_LEAD_MINUTES))
    or str(DEFAULT_SLOTS_LEAD_MINUTES)
)
SLOTS_MAX_WINDOWS = int(os.getenv("SLOTS_MAX_WINDOWS", "4") or "4")
SLOTS_MAX_WINDOWS_TOTAL = int(
    os.getenv("SLOTS_MAX_WINDOWS_TOTAL", "8") or "8"
)
# Текст поста «Свободные окошки»: отдельный лимит времён на секцию (день).
# Карточка остаётся на SLOTS_MAX_WINDOWS_TOTAL (8) и показывает подмножество
# времён текста, поэтому текст может нести больше времён: по умолчанию 16.
SLOTS_TEXT_MAX_WINDOWS_TOTAL = int(
    os.getenv("SLOTS_TEXT_MAX_WINDOWS_TOTAL", "16") or "16"
)
# Фон карточки «Свободные окошки» (запуск 12А): после генерации фон проверяется
# вопросом к chat-модели с поддержкой изображений («есть ли буквы/цифры?»).
# SLOTS_BG_TEXT_CHECK=false отключает проверку; SLOTS_BG_MAX_RETRIES — сколько
# раз перегенерировать фон, если текст найден (0 — без повторов).
SLOTS_BG_TEXT_CHECK = os.getenv(
    "SLOTS_BG_TEXT_CHECK", "true"
).strip().lower() in {"1", "true", "yes"}
SLOTS_BG_MAX_RETRIES = max(0, int(os.getenv("SLOTS_BG_MAX_RETRIES", "1") or "1"))
# Карточка «Свободные окошки» (запуск 12В). Режимы:
# ai    — модель рисует карточку со списком окон по дословным строкам, бот
#         добавляет только бренд (плашка + логотип), панель не накладывается;
# plain — карточка целиком рисуется Pillow по данным слотов, без модели;
# photo — фон от модели плюс панель бота (поведение запуска 12А).
SLOTS_CARD_MODE = os.getenv("SLOTS_CARD_MODE", "ai").strip().lower() or "ai"
if SLOTS_CARD_MODE not in {"ai", "plain", "photo"}:
    SLOTS_CARD_MODE = "ai"
# Проверка цифр на AI-карточке: сколько раз перегенерировать при расхождении
# времён/имён и что делать, если проверка недоступна:
# warn — показать карточку со строкой «Сверьте время…», plain — точная карточка.
SLOTS_AI_MAX_RETRIES = max(0, int(os.getenv("SLOTS_AI_MAX_RETRIES", "2") or "2"))
SLOTS_AI_ON_UNVERIFIED = (
    os.getenv("SLOTS_AI_ON_UNVERIFIED", "warn").strip().lower() or "warn"
)
if SLOTS_AI_ON_UNVERIFIED not in {"warn", "plain"}:
    SLOTS_AI_ON_UNVERIFIED = "warn"

# Источник свободных окон (запуск 12Б): YClients API только на чтение (GET) или
# файл расписания (Google Таблица/Диск, прежний путь). Режимы:
# yclients_then_file — сначала YClients, при отсутствии данных файл;
# yclients — только API (без файла); file — только файл (сети нет).
# Значение читается при каждом вызове (``slots_source``), чтобы тесты и рантайм
# видели окружение одинаково. В коде ID и токенов нет: они задаются в .env.
SLOTS_SOURCE_MODES = ("yclients_then_file", "yclients", "file")
DEFAULT_SLOTS_SOURCE = "yclients_then_file"
# Адрес API YClients (не секрет, поэтому константа). Переопределение через
# YCLIENTS_API_BASE нужно только для прокси/тестового стенда.
YCLIENTS_API_BASE = "https://api.yclients.com/api/v1"
YCLIENTS_COMPANY_ID_PREFIX = "YCLIENTS_COMPANY_ID_"
YCLIENTS_SERVICE_IDS_PREFIX = "YCLIENTS_SERVICE_IDS_"
# Кеш ответов YClients в памяти и запас свежести слотов: данные старее
# кеша + запас не показываются клиентам без обновления.
DEFAULT_SLOTS_YCLIENTS_CACHE_SECONDS = 300
SLOTS_STALE_MARGIN_SECONDS = 60
# Запуск 12Б-2: book_staff возвращает всех сотрудников филиала (включая
# уволенных и скрытых), поэтому book_times запрашивается только у активных и
# доступных для онлайн-записи (YCLIENTS_ONLY_BOOKABLE=true). false — опрашивать
# всех активных. Число запросов book_times за один сбор слотов ограничено
# YCLIENTS_MAX_STAFF_REQUESTS, общий бюджет времени — YCLIENTS_TOTAL_TIMEOUT_SECONDS,
# пауза между запросами — YCLIENTS_REQUEST_PAUSE_SECONDS. При исчерпании лимита
# или бюджета сбор считается неполным: бот берёт файл расписания.
DEFAULT_YCLIENTS_ONLY_BOOKABLE = True
DEFAULT_YCLIENTS_MAX_STAFF_REQUESTS = 40
DEFAULT_YCLIENTS_TOTAL_TIMEOUT_SECONDS = 20.0
DEFAULT_YCLIENTS_REQUEST_PAUSE_SECONDS = 0.35
# Максимальный возраст файла расписания (часы): старее — слоты не показываются
# клиентам без явного подтверждения владельца.
DEFAULT_SCHEDULE_MAX_AGE_HOURS = 6.0

# Сторис карточки «Свободные окошки» (запуск 14). Картинка сама не кликается:
# бот сохраняет прямоугольные области строк телефона, Telegram и онлайн-записи
# (доли 0..1 от размера картинки) и ссылки, чтобы администратор поставил на эти
# строки стикеры «Ссылка» в редакторе сторис (нужен Premium), а будущая
# автопубликация возьмёт области из черновика.
# STORY_LINK_LOCATIONS — ID локаций через запятую, для которых области
# сохраняются (значения задаются в .env, в коде их нет). Пусто — области не
# сохраняются; строки «Свободные окна сформированы на ЧЧ:ММ МСК» и
# «Актуальность уточняйте у администратора» рисуются на карточке окошек всегда.
STORY_LINK_LOCATIONS = os.getenv("STORY_LINK_LOCATIONS", "").strip()
# Схема ссылки телефона в области-стикере: tel — tel:+7XXXXXXXXXX, tme —
# https://t.me/+7XXXXXXXXXX, none — область телефона не сохраняется (строка
# остаётся текстом). Телефон берётся только из профиля локации, отдельной
# настройки номера нет. Поддержку схемы tel:/t.me/+… в стикере «Ссылка» сторис
# нужно проверить вручную в приложении Telegram.
STORY_PHONE_LINK_MODES = frozenset({"tel", "tme", "none"})
STORY_PHONE_LINK_MODE = (
    os.getenv("STORY_PHONE_LINK_MODE", "tel").strip().lower() or "tel"
)
if STORY_PHONE_LINK_MODE not in STORY_PHONE_LINK_MODES:
    STORY_PHONE_LINK_MODE = "tel"
# Аккаунт сторис локации (@username салона) и необязательные переопределения
# ссылок живут в переменных с ID в имени: STORY_ACCOUNT_<LOCATION_ID>,
# STORY_LINK_BOOKING_<LOCATION_ID>, STORY_LINK_TELEGRAM_<LOCATION_ID>. Имена
# зависят от локации, поэтому читаются функциями ниже, а не константами.
STORY_ACCOUNT_PREFIX = "STORY_ACCOUNT_"
STORY_LINK_PREFIXES = {
    "booking": "STORY_LINK_BOOKING_",
    "telegram": "STORY_LINK_TELEGRAM_",
}

GOOGLE_SERVICE_ACCOUNT_JSON = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
GOOGLE_SPREADSHEET_ID = os.getenv("GOOGLE_SPREADSHEET_ID", "").strip()
GOOGLE_SHEET_PLANS = os.getenv("GOOGLE_SHEET_PLANS", "12_Контент-планы").strip()
GOOGLE_SHEET_PUBLICATIONS = os.getenv(
    "GOOGLE_SHEET_PUBLICATIONS", "11_Реестр публикаций"
).strip()
GOOGLE_SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
GOOGLE_SHEETS_TIMEOUT = float(os.getenv("GOOGLE_SHEETS_TIMEOUT", "30"))
GOOGLE_SHEETS_RETRIES = int(os.getenv("GOOGLE_SHEETS_RETRIES", "3"))

PROMPTS_DIR = PROJECT_ROOT / "prompts"
PROMPT_VERSION = "3"

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_ALLOWED_USER_IDS = tuple(
    int(value)
    for value in os.getenv("TELEGRAM_ALLOWED_USER_IDS", "").replace(" ", "").split(",")
    if value.isdigit()
)
# Доступ к боту: список разрешённых Telegram user id через запятую. Пусто —
# бот не отвечает никому (закрыт по умолчанию). Значение разбирает
# bot/access.py: некорректные элементы игнорируются с предупреждением.
ALLOWED_TELEGRAM_USER_IDS = os.getenv("ALLOWED_TELEGRAM_USER_IDS", "").strip()
TELEGRAM_POLL_TIMEOUT = int(os.getenv("TELEGRAM_POLL_TIMEOUT", "25"))
# Публикация утверждённых постов в Telegram-канал: сухой прогон по умолчанию.
# Боевая отправка включается только явным PUBLISH_DRY_RUN=false.
PUBLISH_DRY_RUN = os.getenv("PUBLISH_DRY_RUN", "true").strip().lower() not in {
    "false",
    "0",
    "no",
    "off",
}


def story_link_locations() -> tuple[str, ...]:
    """ID локаций, для которых на карточке окошек сохраняются активные области.

    Читается из окружения при каждом вызове (как ``content.alcohol``), поэтому
    тесты и рантайм видят одно и то же значение без перезагрузки модуля.
    """
    raw = os.getenv("STORY_LINK_LOCATIONS", "").strip()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def story_link_enabled(location_id: str) -> bool:
    """True, если для локации сохраняются активные области сторис."""
    code = str(location_id or "").strip().upper()
    if not code:
        return False
    return any(code == item.upper() for item in story_link_locations())


def story_account(location_id: str) -> str:
    """Аккаунт сторис локации из ``STORY_ACCOUNT_<LOCATION_ID>`` (пусто — нет)."""
    code = str(location_id or "").strip().upper()
    if not code:
        return ""
    return os.getenv(f"{STORY_ACCOUNT_PREFIX}{code}", "").strip()


def story_link_override(location_id: str, kind: str) -> str:
    """Переопределение ссылки из ``STORY_LINK_<KIND>_<LOCATION_ID>`` (или "")."""
    code = str(location_id or "").strip().upper()
    prefix = STORY_LINK_PREFIXES.get(str(kind or "").strip().lower())
    if not code or not prefix:
        return ""
    return os.getenv(f"{prefix}{code}", "").strip()


def story_phone_link_mode() -> str:
    """Схема ссылки телефона: ``tel`` (по умолчанию), ``tme`` или ``none``."""
    value = os.getenv("STORY_PHONE_LINK_MODE", STORY_PHONE_LINK_MODE)
    value = str(value or "").strip().lower()
    return value if value in STORY_PHONE_LINK_MODES else "tel"


def slots_source() -> str:
    """Источник свободных окон: ``yclients_then_file``, ``yclients`` или ``file``.

    Значение по умолчанию — ``yclients_then_file`` (сначала API, затем файл
    расписания). Неизвестное значение тоже даёт режим по умолчанию.
    """
    value = str(os.getenv("SLOTS_SOURCE", "") or "").strip().lower()
    return value if value in SLOTS_SOURCE_MODES else DEFAULT_SLOTS_SOURCE


def yclients_partner_token() -> str:
    """Partner-токен YClients из окружения (никогда не логируется)."""
    return os.getenv("YCLIENTS_PARTNER_TOKEN", "").strip()


def yclients_user_token() -> str:
    """User-токен YClients (необязательный) из окружения."""
    return os.getenv("YCLIENTS_USER_TOKEN", "").strip()


def yclients_api_base() -> str:
    """Базовый адрес API YClients (переопределяется ``YCLIENTS_API_BASE``)."""
    value = os.getenv("YCLIENTS_API_BASE", "").strip()
    return (value or YCLIENTS_API_BASE).rstrip("/")


def _location_env_codes(location_id: str) -> tuple[str, ...]:
    """Коды локации для имён переменных: код и его канонический вид.

    Исторический ``TK`` — та же точка, что ``TK_BB``, поэтому ID для неё в .env
    задаётся один раз: ``YCLIENTS_COMPANY_ID_TK_BB``.
    """
    from .knowledge.locations import canonical_location_id

    raw = str(location_id or "").strip().upper()
    if not raw:
        return ()
    canonical = canonical_location_id(raw).upper()
    return tuple(dict.fromkeys((canonical, raw)))


def yclients_company_id(location_id: str) -> str:
    """ID филиала YClients для локации бота (пусто — не задан).

    Берётся из ``YCLIENTS_COMPANY_ID_<LOCATION_ID>``; для ``TK`` используется
    значение ``TK_BB`` (одна точка). Значение нужно; в коде ID нет.
    """
    for code in _location_env_codes(location_id):
        value = os.getenv(f"{YCLIENTS_COMPANY_ID_PREFIX}{code}", "").strip()
        if value:
            return value
    return ""


def yclients_service_ids(location_id: str) -> tuple[int, ...]:
    """ID услуг для фильтра ``book_times`` (пусто — запрос без фильтра)."""
    raw = ""
    for code in _location_env_codes(location_id):
        raw = os.getenv(f"{YCLIENTS_SERVICE_IDS_PREFIX}{code}", "").strip()
        if raw:
            break
    values: list[int] = []
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        item = part.strip()
        if item.isdigit() and int(item) > 0 and int(item) not in values:
            values.append(int(item))
    return tuple(values)


def yclients_export_dir() -> Path | None:
    """Папка экспорта настроек YClients (``YCLIENTS_EXPORT_DIR``); иначе None.

    Путь может содержать кириллицу и пробелы — читается через ``pathlib``.
    Недоступная папка не ошибка: работаем без справочника.
    """
    raw = os.getenv("YCLIENTS_EXPORT_DIR", "").strip()
    if not raw:
        return None
    try:
        return Path(raw).expanduser()
    except (TypeError, ValueError):  # некорректный путь — без справочника
        return None


def slots_yclients_cache_seconds() -> int:
    """TTL кеша ответов YClients в памяти (по умолчанию 300 секунд)."""
    raw = os.getenv("SLOTS_YCLIENTS_CACHE_SECONDS", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_SLOTS_YCLIENTS_CACHE_SECONDS
    except ValueError:
        value = DEFAULT_SLOTS_YCLIENTS_CACHE_SECONDS
    return max(0, value)


def yclients_only_bookable() -> bool:
    """Опросятся только сотрудники, доступные для онлайн-записи (по умолчанию)."""
    raw = os.getenv("YCLIENTS_ONLY_BOOKABLE", "").strip().lower()
    if not raw:
        return DEFAULT_YCLIENTS_ONLY_BOOKABLE
    return raw not in {"0", "false", "no", "нет", "off"}


def yclients_max_staff_requests() -> int:
    """Максимум запросов ``book_times`` за один сбор слотов (по умолчанию 40)."""
    raw = os.getenv("YCLIENTS_MAX_STAFF_REQUESTS", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_YCLIENTS_MAX_STAFF_REQUESTS
    except ValueError:
        value = DEFAULT_YCLIENTS_MAX_STAFF_REQUESTS
    return max(0, value)


def yclients_total_timeout_seconds() -> float:
    """Общий бюджет времени на сбор слотов YClients (по умолчанию 20 с)."""
    raw = os.getenv("YCLIENTS_TOTAL_TIMEOUT_SECONDS", "").strip().replace(",", ".")
    try:
        value = float(raw) if raw else DEFAULT_YCLIENTS_TOTAL_TIMEOUT_SECONDS
    except ValueError:
        value = DEFAULT_YCLIENTS_TOTAL_TIMEOUT_SECONDS
    return max(0.0, value)


def yclients_request_pause_seconds() -> float:
    """Пауза между запросами к API YClients (по умолчанию 0.35 с)."""
    raw = os.getenv("YCLIENTS_REQUEST_PAUSE_SECONDS", "").strip().replace(",", ".")
    try:
        value = float(raw) if raw else DEFAULT_YCLIENTS_REQUEST_PAUSE_SECONDS
    except ValueError:
        value = DEFAULT_YCLIENTS_REQUEST_PAUSE_SECONDS
    return max(0.0, value)


def schedule_max_age_hours() -> float:
    """Максимальный возраст файла расписания в часах (по умолчанию 6)."""
    raw = os.getenv("SCHEDULE_MAX_AGE_HOURS", "").strip().replace(",", ".")
    try:
        value = float(raw) if raw else DEFAULT_SCHEDULE_MAX_AGE_HOURS
    except ValueError:
        value = DEFAULT_SCHEDULE_MAX_AGE_HOURS
    return max(0.0, value)


def require_api_key() -> str:
    """Возвращает ключ API или сообщает, как настроить проект."""
    if not OPENAI_API_KEY:
        raise RuntimeError(
            "OPENAI_API_KEY не задан. Укажите его в .env в корне проекта."
        )
    return OPENAI_API_KEY


def create_openai_client():
    """Создаёт OpenAI SDK-клиент с настройками ProxyAPI из .env."""
    from openai import OpenAI

    return OpenAI(
        api_key=require_api_key(),
        base_url=OPENAI_BASE_URL,
    )


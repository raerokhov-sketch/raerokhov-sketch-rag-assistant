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
SLOTS_MAX_WINDOWS = int(os.getenv("SLOTS_MAX_WINDOWS", "4") or "4")
SLOTS_MAX_WINDOWS_TOTAL = int(
    os.getenv("SLOTS_MAX_WINDOWS_TOTAL", "8") or "8"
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


"""Описание листов базы знаний: какие колонки обязательны и как индексировать."""

from dataclasses import dataclass

LOCATION_TK = "TK"
LOCATION_TK_BB = "TK_BB"
LOCATION_TK_BL = "TK_BL"
LOCATION_TK_SHARED = "TK_SHARED"
LOCATION_ZH_L = "ZH_L"
LOCATION_ZH_S = "ZH_S"
LOCATION_ZH_SHARED = "ZH_SHARED"
ALL_LOCATIONS = (
    LOCATION_TK,
    LOCATION_TK_BB,
    LOCATION_TK_BL,
    LOCATION_ZH_L,
    LOCATION_ZH_S,
)

LOCATION_MODES = {"from_column", "fixed", "none"}
INACTIVE_STATUSES = frozenset({"архив", "отклонено", "не использовать", "удалено"})


@dataclass(frozen=True)
class SheetSpec:
    """Правила чтения и индексации одного листа."""

    key: str
    title_hint: str
    required_columns: tuple[str, ...]
    name_column: str
    location_mode: str
    fixed_location: str | None = None
    status_column: str | None = None
    id_column: str | None = None
    category_column: str | None = None
    subcategory_column: str | None = None
    niche_column: str | None = None
    niche_default: str | None = None
    platform_column: str | None = None
    exclude_from_text: tuple[str, ...] = ()
    aggregate_columns: tuple[str, ...] = ()
    active_statuses: tuple[str, ...] = ()
    split_multiple_locations: bool = False
    locations_column: str | None = None
    max_group_rows: int = 12
    index_for_knowledge: bool = True

    def __post_init__(self) -> None:
        if self.location_mode not in LOCATION_MODES:
            raise ValueError(f"Неизвестный режим локации: {self.location_mode}")
        if self.location_mode == "fixed" and not self.fixed_location:
            raise ValueError("Для fixed-локации нужно указать fixed_location.")
        if self.locations_column and self.location_mode == "none":
            raise ValueError(
                "Колонка локаций несовместима с location_mode='none'."
            )


SHEET_SPECS: tuple[SheetSpec, ...] = (
    SheetSpec(
        key="profile",
        title_hint="Профиль бизнеса",
        required_columns=("location_id", "Название", "Адрес"),
        name_column="Название",
        location_mode="from_column",
        status_column="Статус",
    ),
    SheetSpec(
        key="topics",
        title_hint="Темы и рубрики",
        required_columns=("ID", "Тема"),
        name_column="Тема",
        location_mode="from_column",
        status_column="Статус",
        id_column="ID",
        category_column="Рубрика",
        niche_column="Ниша",
        aggregate_columns=("Рубрика",),
    ),
    SheetSpec(
        key="hashtags",
        title_hint="Банк хештегов",
        required_columns=("Хештег",),
        name_column="Хештег",
        location_mode="none",
        status_column="Статус",
        category_column="Платформа",
        subcategory_column="Тип",
        niche_column="Ниша",
        platform_column="Платформа",
        aggregate_columns=("Платформа", "Тип"),
    ),
    SheetSpec(
        key="cta",
        title_hint="CTA и вопросы",
        required_columns=("Текст",),
        name_column="Текст",
        location_mode="from_column",
        status_column=None,
        category_column="Тип",
        niche_column="Ниша",
        split_multiple_locations=True,
    ),
    SheetSpec(
        key="promotions",
        title_hint="Акции и новости",
        required_columns=("Название",),
        name_column="Название",
        location_mode="from_column",
        status_column="Статус",
        split_multiple_locations=True,
    ),
    SheetSpec(
        key="price",
        title_hint="Прайс Точки красоты",
        required_columns=("Название группы/услуги", "Мастер"),
        name_column="Название группы/услуги",
        location_mode="fixed",
        # Прайс салона единый для Бабушкинской и Беляево.
        fixed_location=LOCATION_TK_SHARED,
        status_column="Статус",
        category_column="Зал",
        subcategory_column="Группа услуг",
        niche_default="Салон красоты",
        aggregate_columns=("Зал", "Группа услуг"),
        active_statuses=("активна",),
    ),
    SheetSpec(
        key="products",
        title_hint="Товары Жидкого Хлеба",
        required_columns=("Наименование", "Розничная цена"),
        name_column="Наименование",
        location_mode="fixed",
        fixed_location=LOCATION_ZH_SHARED,
        status_column=None,
        id_column="Код",
        category_column="Направление ТГ",
        niche_default="Магазин напитков",
        exclude_from_text=("Когда и с чем лучше употреблять",),
        aggregate_columns=("Направление ТГ",),
        # «Локации» из листа 10: позиция индексируется для указанных точек.
        # Пустое значение трактуется как общий ассортимент (fixed_location).
        locations_column="Локации",
    ),
    SheetSpec(
        key="templates",
        title_hint="Шаблоны постов",
        required_columns=("ID", "Формат", "Структура"),
        name_column="Структура",
        location_mode="none",
        status_column="Статус",
        id_column="ID",
        category_column="Формат",
        niche_column="Ниша",
        aggregate_columns=("Формат",),
        active_statuses=("активно", "активен"),
    ),
    SheetSpec(
        key="examples",
        title_hint="Примеры постов",
        required_columns=("ID", "Текст"),
        name_column="Текст",
        location_mode="from_column",
        status_column="Статус",
        id_column="ID",
        category_column="Формат",
        niche_column="Ниша",
        aggregate_columns=("Формат",),
        active_statuses=("активен", "активно"),
    ),
    SheetSpec(
        key="publications",
        title_hint="Реестр публикаций",
        required_columns=("publication_id", "date", "location_id"),
        name_column="topic",
        location_mode="from_column",
        status_column="status",
        id_column="publication_id",
        platform_column="platform",
        split_multiple_locations=True,
        aggregate_columns=(),
        # Операционная таблица публикаций: не источник знаний для RAG.
        index_for_knowledge=False,
    ),
    SheetSpec(
        key="plans",
        title_hint="Контент-планы",
        required_columns=("plan_id", "date", "topic"),
        name_column="topic",
        location_mode="from_column",
        status_column="status",
        id_column="plan_id",
        category_column="format",
        split_multiple_locations=True,
        aggregate_columns=("plan_id",),
    ),
)

# Листы, которые пока не содержат данных. Их можно включить позже,
# добавив описание в SHEET_SPECS: архитектура индексатора не изменится.
PENDING_SHEET_HINTS: tuple[str, ...] = ()


def find_spec(sheet_title: str) -> SheetSpec | None:
    """Ищет описание листа по подстроке в названии (без учёта регистра и ё/е)."""
    normalized_title = normalize_title(sheet_title)
    for spec in SHEET_SPECS:
        if normalize_title(spec.title_hint) in normalized_title:
            return spec
    return None


def normalize_title(title: str) -> str:
    """Нормализует название листа для сопоставления."""
    return (
        title.replace("ё", "е")
        .replace("Ё", "Е")
        .replace("_", " ")
        .replace("\u00a0", " ")
        .lower()
        .strip()
    )


def is_pending_sheet(sheet_title: str) -> bool:
    """True, если лист зарезервирован под будущие данные."""
    normalized_title = normalize_title(sheet_title)
    return any(
        normalize_title(hint) in normalized_title for hint in PENDING_SHEET_HINTS
    )

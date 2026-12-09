"""Ошибки Google Sheets с понятными сообщениями для пользователя."""

from dataclasses import dataclass


class SheetsError(RuntimeError):
    """Общая ошибка работы с Google Sheets."""


class SheetsConfigError(SheetsError):
    """Не заданы переменные окружения или нет библиотек Google."""


class SheetsPermissionError(SheetsError):
    """Сервисный аккаунт не имеет прав на таблицу."""


class SheetsNotFoundError(SheetsError):
    """Таблица не найдена или ID указан неверно."""


class SheetNotFoundError(SheetsError):
    """Нужный лист отсутствует (например, переименован)."""

    def __init__(self, sheet: str, available: list[str]) -> None:
        self.sheet = sheet
        self.available = list(available)
        super().__init__(
            f"Лист «{sheet}» не найден. В таблице есть: "
            + (", ".join(self.available) if self.available else "нет листов")
        )


class SheetHeaderError(SheetsError):
    """Заголовки листа не совпадают с ожидаемыми."""

    def __init__(
        self,
        sheet: str,
        expected: list[str] | tuple[str, ...],
        actual: list[str] | tuple[str, ...],
    ) -> None:
        self.sheet = sheet
        self.expected = list(expected)
        self.actual = list(actual)
        missing = [name for name in self.expected if name not in self.actual]
        extra = [name for name in self.actual if name not in self.expected]
        self.missing = missing
        self.extra = extra
        message = (
            f"Лист «{sheet}»: заголовки не совпадают.\n"
            f"Ожидалось: {self.expected}\n"
            f"Фактически: {self.actual}"
        )
        if missing:
            message += f"\nНе хватает: {missing}"
        if extra:
            message += f"\nЛишние: {extra}"
        super().__init__(message)


class SheetsUnavailableError(SheetsError):
    """Сеть или Google временно недоступны."""


class SheetsConflictError(SheetsError):
    """Конфликт данных: запись без перезаписи невозможна."""


@dataclass(frozen=True)
class PlanDateConflict:
    """Конфликт: на дату уже есть план с другим plan_id."""

    location_id: str
    date: str
    existing_plan_id: str
    new_plan_id: str


class PlanDateConflictError(SheetsConflictError):
    """На одну локацию и дату уже есть строка с другим plan_id."""

    def __init__(self, conflicts: list[PlanDateConflict]) -> None:
        self.conflicts = list(conflicts)
        details = "; ".join(
            f"{item.date} / {item.location_id}: "
            f"уже {item.existing_plan_id}, новый {item.new_plan_id}"
            for item in self.conflicts
        )
        super().__init__(
            "На выбранные даты уже есть план с другим plan_id. "
            f"Запись отменена. {details}"
        )


class SheetsVerificationError(SheetsError):
    """После записи контрольное чтение не совпало."""


class SheetRowNotFoundError(SheetsError):
    """Строка для обновления не найдена."""


class PlanParseError(SheetsError):
    """Не удалось разобрать план из ответа ассистента."""

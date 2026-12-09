"""SheetsWriter: проверка шапки, идемпотентная запись и контрольное чтение."""

from collections.abc import Sequence
from dataclasses import dataclass

from ..content.drafts import ContentPlanDraft
from .client import SheetsClient
from .errors import (
    PlanDateConflict,
    PlanDateConflictError,
    SheetHeaderError,
    SheetNotFoundError,
    SheetRowNotFoundError,
    SheetsConflictError,
    SheetsVerificationError,
)
from .schema import (
    PLAN_COLUMNS,
    PUBLICATION_COLUMNS,
    column_letter,
)


@dataclass(frozen=True)
class WriteOutcome:
    """Результат записи в лист."""

    sheet: str
    created: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    updated: tuple[str, ...] = ()
    verified: bool = True
    rows_total: int = 0


def _clean_row(row: Sequence[object]) -> list[str]:
    values = [str(value).strip() if value is not None else "" for value in row]
    while values and not values[-1]:
        values.pop()
    return values


class SheetsWriter:
    """Пишет планы и публикации через SheetsClient с проверкой шапки."""

    def __init__(
        self,
        client: SheetsClient,
        *,
        plans_sheet: str = "12_Контент-планы",
        publications_sheet: str = "11_Реестр публикаций",
    ) -> None:
        self._client = client
        self._plans_sheet = plans_sheet
        self._publications_sheet = publications_sheet

    @property
    def plans_sheet(self) -> str:
        return self._plans_sheet

    @property
    def publications_sheet(self) -> str:
        return self._publications_sheet

    @property
    def client(self):
        return self._client

    # --- заголовки и чтение ----------------------------------------------

    def ensure_headers(self, sheet: str, expected: Sequence[str]) -> None:
        available = self._client.list_sheets()
        if sheet not in available:
            raise SheetNotFoundError(sheet, available)
        width = column_letter(len(expected))
        rows = self._client.read_values(sheet, f"A1:{width}1")
        actual = _clean_row(rows[0]) if rows else []
        if tuple(actual) != tuple(expected):
            raise SheetHeaderError(sheet, expected, actual)

    def _read_table(self, sheet: str, columns: Sequence[str]) -> list[dict[str, str]]:
        self.ensure_headers(sheet, columns)
        width = column_letter(len(columns))
        rows = self._client.read_values(sheet, f"A1:{width}")
        data = rows[1:]
        records: list[dict[str, str]] = []
        for row in data:
            if not any(str(value).strip() for value in row):
                continue
            clean = _clean_row(row)
            record = {
                column: clean[index] if index < len(clean) else ""
                for index, column in enumerate(columns)
            }
            records.append(record)
        return records

    def read_plans(self) -> list[dict[str, str]]:
        return self._read_table(self._plans_sheet, PLAN_COLUMNS)

    def read_publications(self) -> list[dict[str, str]]:
        return self._read_table(self._publications_sheet, PUBLICATION_COLUMNS)

    def find_plan_row(
        self, plan_id: str, date: str = "", topic: str = ""
    ) -> dict[str, str] | None:
        for row in self.read_plans():
            if row.get("plan_id") != plan_id:
                continue
            if date and row.get("date") != date:
                continue
            if topic and row.get("topic") != topic:
                continue
            return row
        return None

    def delete_plans(self, plan_ids: Sequence[str]) -> int:
        """Удаляет строки планов по plan_id (для замены конфликтных дат)."""
        wanted = {str(plan_id) for plan_id in plan_ids if plan_id}
        if not wanted:
            return 0
        rows = self.read_plans()
        targets = [
            index + 2
            for index, row in enumerate(rows)
            if row.get("plan_id", "") in wanted
        ]
        for row_number in sorted(targets, reverse=True):
            self._client.delete_rows(self._plans_sheet, row_number, row_number)
        remaining = [
            row
            for row in self.read_plans()
            if row.get("plan_id", "") in wanted
        ]
        if remaining:
            raise SheetsVerificationError(
                "Удаление планов выполнено не полностью: "
                + ", ".join(row.get("plan_id", "") for row in remaining)
            )
        return len(targets)

    # --- запись планов -----------------------------------------------------

    def append_plans(
        self, drafts: Sequence[ContentPlanDraft]
    ) -> WriteOutcome:
        existing = self.read_plans()
        existing_ids = {
            row.get("plan_id", "") for row in existing if row.get("plan_id")
        }
        existing_by_date: dict[tuple[str, str], str] = {}
        for row in existing:
            key = (row.get("location_id", ""), row.get("date", ""))
            if key[0] and key[1]:
                existing_by_date.setdefault(key, row.get("plan_id", ""))

        unique: list[ContentPlanDraft] = []
        seen_ids: set[str] = set()
        skipped: list[str] = []
        conflicts: list[PlanDateConflict] = []
        incoming_by_date: dict[tuple[str, str], str] = {}

        for draft in drafts:
            if not draft.plan_id:
                raise SheetsConflictError("У драфта пустой plan_id.")
            if draft.plan_id in seen_ids:
                if draft.plan_id not in skipped:
                    skipped.append(draft.plan_id)
                continue
            seen_ids.add(draft.plan_id)

            key = (draft.location_id, draft.date)
            existing_id = existing_by_date.get(key, "")
            if existing_id and existing_id != draft.plan_id:
                conflicts.append(
                    PlanDateConflict(
                        location_id=draft.location_id,
                        date=draft.date,
                        existing_plan_id=existing_id,
                        new_plan_id=draft.plan_id,
                    )
                )
                continue
            incoming_id = incoming_by_date.get(key, "")
            if incoming_id and incoming_id != draft.plan_id:
                conflicts.append(
                    PlanDateConflict(
                        location_id=draft.location_id,
                        date=draft.date,
                        existing_plan_id=incoming_id,
                        new_plan_id=draft.plan_id,
                    )
                )
                continue
            incoming_by_date[key] = draft.plan_id

            if draft.plan_id in existing_ids:
                skipped.append(draft.plan_id)
                continue
            unique.append(draft)

        if conflicts:
            raise PlanDateConflictError(conflicts)

        if not unique:
            return WriteOutcome(
                sheet=self._plans_sheet,
                skipped=tuple(skipped),
                verified=True,
                rows_total=len(existing),
            )

        rows = [
            [draft.to_sheet_row().get(column, "") for column in PLAN_COLUMNS]
            for draft in unique
        ]
        self._client.append_rows(self._plans_sheet, rows)

        after = self.read_plans()
        ids_after = [row.get("plan_id", "") for row in after]
        missing = [
            draft.plan_id
            for draft in unique
            if ids_after.count(draft.plan_id) != 1
        ]
        if missing:
            raise SheetsVerificationError(
                "Запись планов выполнена, но контрольное чтение не нашло "
                f"ровно по одной строке: {missing}"
            )
        return WriteOutcome(
            sheet=self._plans_sheet,
            created=tuple(draft.plan_id for draft in unique),
            skipped=tuple(skipped),
            verified=True,
            rows_total=len(after),
        )

    def append_publication(self, record: dict[str, str]) -> WriteOutcome:
        publication_id = str(record.get("publication_id", "")).strip()
        if not publication_id:
            raise SheetsConflictError("У публикации пустой publication_id.")
        content_hash = str(record.get("content_hash", "")).strip()

        existing = self.read_publications()
        for row in existing:
            if row.get("publication_id") != publication_id:
                continue
            if row.get("content_hash", "") == content_hash:
                return WriteOutcome(
                    sheet=self._publications_sheet,
                    skipped=(publication_id,),
                    verified=True,
                    rows_total=len(existing),
                )
            raise SheetsConflictError(
                f"Публикация {publication_id} уже есть с другим content_hash. "
                "Перезапись запрещена."
            )

        rows = [[record.get(column, "") for column in PUBLICATION_COLUMNS]]
        self._client.append_rows(self._publications_sheet, rows)

        after = self.read_publications()
        matches = [
            row
            for row in after
            if row.get("publication_id") == publication_id
        ]
        if len(matches) != 1 or matches[0].get("content_hash", "") != content_hash:
            raise SheetsVerificationError(
                "Запись публикации выполнена, но контрольное чтение не совпало."
            )
        return WriteOutcome(
            sheet=self._publications_sheet,
            created=(publication_id,),
            verified=True,
            rows_total=len(after),
        )

    def update_plan_link(
        self,
        plan_id: str,
        date: str,
        topic: str,
        publication_id: str,
        status: str,
    ) -> bool:
        rows = self.read_plans()
        row_index: int | None = None
        current: dict[str, str] | None = None
        for index, row in enumerate(rows):
            if row.get("plan_id") != plan_id:
                continue
            if date and row.get("date") != date:
                continue
            if topic and row.get("topic") != topic:
                continue
            row_index = index
            current = row
            break
        if row_index is None or current is None:
            raise SheetRowNotFoundError(
                f"Строка плана {plan_id} на {date} не найдена в листе "
                f"«{self._plans_sheet}»."
            )
        if (
            current.get("publication_id", "") == publication_id
            and current.get("status", "") == status
        ):
            return True

        columns = ["status", "publication_id"]
        indexes = sorted(PLAN_COLUMNS.index(column) for column in columns)
        start_column = column_letter(indexes[0] + 1)
        end_column = column_letter(indexes[-1] + 1)
        row_number = row_index + 2
        ordered_columns = [PLAN_COLUMNS[index] for index in indexes]
        values = {"status": status, "publication_id": publication_id}
        self._client.update_values(
            self._plans_sheet,
            f"{start_column}{row_number}:{end_column}{row_number}",
            [[values[column] for column in ordered_columns]],
        )

        updated = self.find_plan_row(plan_id, date, topic)
        if (
            updated is None
            or updated.get("publication_id", "") != publication_id
            or updated.get("status", "") != status
        ):
            raise SheetsVerificationError(
                f"Строка плана {plan_id} обновлена, но контрольное чтение "
                "не совпало."
            )
        return True

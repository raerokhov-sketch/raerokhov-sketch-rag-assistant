"""Расписание мастеров: разбор таблицы, окна, кеш, словарь филиалов (без сети)."""

import io
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

from rag_assistant import schedule
from rag_assistant.drive.models import DownloadedFile
from rag_assistant.drive.public_provider import DriveUnavailable

HEADERS = [
    "Филиал",
    "Дата",
    "Мастер",
    "Рабочие интервалы",
    "Доступно, мин",
    "Занято, мин",
    "Загрузка",
    "Свободные интервалы",
]
EXAMPLE_ROW = [
    "183947",
    "19.12.2026",
    "Карина",
    "10:00–22:00",
    720,
    60,
    "8%",
    "10:00–11:00 (60 мин), 11:30–15:00 (210 мин), 15:30–22:00 (390 мин)",
]
MSK = timezone(timedelta(hours=3))


def _xlsx_bytes(headers, rows, sheet_title: str = "Расписание") -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_title
    if headers:
        sheet.append(list(headers))
    for row in rows:
        sheet.append(list(row))
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


class _FakeProvider:
    """Фейковый провайдер Диска: отдаёт заданные байты или ошибку."""

    def __init__(self, content: bytes = b"", error: Exception | None = None):
        self.content = content
        self.error = error
        self.calls: list[str] = []

    def export_spreadsheet_xlsx(self, file_id: str) -> DownloadedFile:
        self.calls.append(file_id)
        if self.error is not None:
            raise self.error
        return DownloadedFile(
            content=self.content,
            sha256="fake-sha",
            content_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
        )


def _sample_bytes(rows=None, headers=None) -> bytes:
    return _xlsx_bytes(
        headers or HEADERS, rows if rows is not None else [EXAMPLE_ROW]
    )


class ScheduleParsingTests(unittest.TestCase):
    """Разбор строк таблицы расписания."""

    def test_example_row_parses_to_three_windows(self) -> None:
        rows, warnings = schedule.parse_schedule_rows(
            HEADERS, [EXAMPLE_ROW], sheet_title="Расписание"
        )

        self.assertEqual(warnings, ())
        self.assertEqual(len(rows), 1)
        record = rows[0]
        self.assertEqual(record.branch, "183947")
        self.assertEqual(record.date, date(2026, 12, 19))
        self.assertEqual(record.master, "Карина")
        self.assertEqual(record.available_minutes, 720)
        self.assertEqual(record.busy_minutes, 60)
        self.assertAlmostEqual(record.workload or 0.0, 0.08, places=4)
        self.assertEqual(
            [window.label() for window in record.free_windows],
            ["10:00–11:00", "11:30–15:00", "15:30–22:00"],
        )
        total = sum(window.minutes for window in record.free_windows)
        self.assertEqual(total, 660)
        self.assertEqual(total, 720 - 60)

    def test_free_sum_mismatch_warns(self) -> None:
        row = list(EXAMPLE_ROW)
        row[7] = "10:00–11:00 (60 мин)"
        rows, warnings = schedule.parse_schedule_rows(
            HEADERS, [row], sheet_title="Расписание"
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(len(warnings), 1)
        self.assertIn("60", warnings[0])
        self.assertIn("660", warnings[0])
        self.assertIn("строка 2", warnings[0])

    def test_column_order_and_extra_column(self) -> None:
        headers = [
            "Комментарий",
            "Свободные интервалы",
            "Мастер",
            "Филиал",
            "Загрузка",
            "Дата",
            "Занято, мин",
            "Доступно, мин",
        ]
        row = [
            "лишняя колонка",
            EXAMPLE_ROW[7],
            EXAMPLE_ROW[2],
            EXAMPLE_ROW[0],
            EXAMPLE_ROW[6],
            EXAMPLE_ROW[1],
            EXAMPLE_ROW[5],
            EXAMPLE_ROW[4],
        ]
        rows, warnings = schedule.parse_schedule_rows(
            headers, [row], sheet_title="Расписание"
        )

        self.assertEqual(warnings, ())
        record = rows[0]
        self.assertEqual(record.branch, "183947")
        self.assertEqual(record.master, "Карина")
        self.assertEqual(record.date, date(2026, 12, 19))
        self.assertEqual(len(record.free_windows), 3)

    def test_numeric_cell_types(self) -> None:
        row = [
            183947.0,
            datetime(2026, 12, 20),
            "Анна",
            "10:00–18:00",
            480,
            240,
            0.083,
            "10:00–12:00, 13:00–15:00",
        ]
        rows, warnings = schedule.parse_schedule_rows(HEADERS, [row])

        self.assertEqual(warnings, ())
        record = rows[0]
        self.assertEqual(record.branch, "183947")
        self.assertEqual(record.date, date(2026, 12, 20))
        self.assertAlmostEqual(record.workload or 0.0, 0.083, places=4)
        self.assertEqual(
            [window.minutes for window in record.free_windows], [120, 120]
        )

    def test_empty_free_cell_dash_and_no_minutes(self) -> None:
        rows_in = [
            ["183947", "19.12.2026", "Анна", "10:00–11:00", 60, 60, "100%", None],
            [
                "183947",
                "19.12.2026",
                "Карина",
                "10:00–22:00",
                100,
                10,
                "8,3%",
                "10:00-11:00, 11:30–12:00",
            ],
        ]
        records, warnings = schedule.parse_schedule_rows(HEADERS, rows_in)

        self.assertEqual(warnings, ())
        anna, karina = records
        self.assertEqual(anna.free_windows, ())
        self.assertEqual(
            [(window.label(), window.minutes) for window in karina.free_windows],
            [("10:00–11:00", 60), ("11:30–12:00", 30)],
        )
        self.assertAlmostEqual(karina.workload or 0.0, 0.083, places=4)

    def test_unparsed_date_skipped_with_warning_and_empty_rows_ignored(self) -> None:
        rows_in = [
            [None, None, None, None, None, None, None, None],
            ["183947", "не дата", "Карина", "10:00–22:00", 720, 60, "8%", ""],
            EXAMPLE_ROW,
        ]
        records, warnings = schedule.parse_schedule_rows(HEADERS, rows_in)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].master, "Карина")
        self.assertEqual(len(warnings), 1)
        self.assertIn("не дата", warnings[0])
        self.assertIn("строка 3", warnings[0])

    def test_missing_required_columns_raises(self) -> None:
        with self.assertRaises(schedule.ScheduleFormatError):
            schedule.parse_schedule_rows(["Филиал", "Мастер"], [])

    def test_sheet_selection_and_bad_sheet(self) -> None:
        workbook = Workbook()
        first = workbook.active
        first.title = "Первая"
        first.append(["Нет", "заголовков"])
        second = workbook.create_sheet("Расписание")
        second.append(HEADERS)
        second.append(EXAMPLE_ROW)
        buffer = io.BytesIO()
        workbook.save(buffer)
        content = buffer.getvalue()

        data = schedule.parse_schedule(content, sheet_name="Расписание")

        self.assertEqual(data.sheet_title, "Расписание")
        self.assertEqual(data.sheet_names, ("Первая", "Расписание"))
        self.assertEqual(len(data.rows), 1)
        with self.assertRaises(schedule.ScheduleFormatError):
            schedule.parse_schedule(content, sheet_name="Нет такого листа")
        with self.assertRaises(schedule.ScheduleFormatError):
            schedule.parse_schedule(b"", source="Расписание")
        with self.assertRaises(schedule.ScheduleFormatError):
            schedule.parse_schedule(b"not an xlsx file")


class ScheduleGetFreeWindowsTests(unittest.TestCase):
    """Свободные окна: фильтры по филиалу/мастеру, обрезка по текущему времени."""

    def _data(self) -> schedule.ScheduleData:
        rows = [
            EXAMPLE_ROW,
            [
                "183947",
                "19.12.2026",
                "Анна",
                "10:00–16:00",
                200,
                80,
                "40%",
                "12:00–14:00 (120 мин)",
            ],
            [
                "183950",
                "19.12.2026",
                "Карина",
                "10:00–18:00",
                480,
                0,
                "0%",
                "10:00–18:00 (480 мин)",
            ],
            [
                "183947",
                "20.12.2026",
                "Карина",
                "10:00–22:00",
                720,
                0,
                "0%",
                "10:00–22:00 (720 мин)",
            ],
        ]
        return schedule.parse_schedule(_sample_bytes(rows))

    def test_filter_by_branch_and_master(self) -> None:
        data = self._data()
        not_today = datetime(2026, 12, 18, 9, 0, tzinfo=MSK)

        masters = schedule.get_free_windows(
            date(2026, 12, 19), "183947", min_minutes=30, now=not_today, data=data
        )

        self.assertEqual([item.master for item in masters], ["Карина", "Анна"])
        self.assertEqual(
            [window.label() for window in masters[0].windows],
            ["10:00–11:00", "11:30–15:00", "15:30–22:00"],
        )
        self.assertEqual(
            [window.label() for window in masters[1].windows], ["12:00–14:00"]
        )

        only_anna = schedule.get_free_windows(
            date(2026, 12, 19), "183947", master="Анну", now=not_today, data=data
        )
        self.assertEqual([item.master for item in only_anna], ["Анна"])

        only_karina = schedule.get_free_windows(
            date(2026, 12, 19), "183947", master="у Карины", now=not_today, data=data
        )
        self.assertEqual([item.master for item in only_karina], ["Карина"])

        other_branch = schedule.get_free_windows(
            date(2026, 12, 19), "183947", now=not_today, data=data
        )
        self.assertNotIn("10:00–18:00", str(other_branch))
        self.assertEqual(
            schedule.get_free_windows(
                date(2026, 12, 19), "000000", now=not_today, data=data
            ),
            (),
        )

    def test_today_hides_ended_and_clips_current_window(self) -> None:
        data = self._data()
        noon = datetime(2026, 12, 19, 12, 0, tzinfo=MSK)

        masters = schedule.get_free_windows(
            date(2026, 12, 19), "183947", master="Карина", now=noon, data=data
        )

        self.assertEqual(len(masters), 1)
        windows = masters[0].windows
        self.assertEqual(
            [window.label() for window in windows],
            ["12:00–15:00", "15:30–22:00"],
        )
        self.assertEqual([window.minutes for window in windows], [180, 390])

    def test_min_minutes_filters_short_windows(self) -> None:
        rows = [
            [
                "183947",
                "19.12.2026",
                "Карина",
                "10:00–22:00",
                80,
                0,
                "0%",
                "10:00–10:20 (20 мин), 12:00–13:00 (60 мин)",
            ]
        ]
        data = schedule.parse_schedule(_sample_bytes(rows))

        masters = schedule.get_free_windows(
            date(2026, 12, 19),
            "183947",
            min_minutes=30,
            now=datetime(2026, 12, 18, 9, 0, tzinfo=MSK),
            data=data,
        )

        self.assertEqual(
            [window.label() for window in masters[0].windows], ["12:00–13:00"]
        )


class ScheduleFormattingTests(unittest.TestCase):
    """Формат ответа бота и разбиение длинного ответа по мастерам."""

    def test_answer_format(self) -> None:
        data = schedule.parse_schedule(_sample_bytes())
        masters = schedule.get_free_windows(
            date(2026, 12, 19),
            "183947",
            now=datetime(2026, 12, 18, 9, 0, tzinfo=MSK),
            data=data,
        )

        texts = schedule.format_schedule_messages(
            date(2026, 12, 19), "Точка Красоты", masters
        )

        self.assertEqual(
            texts,
            [
                "Свободные окна на 19.12 (суббота, Точка Красоты):\n"
                "Карина: 10:00–11:00, 11:30–15:00, 15:30–22:00"
            ],
        )
        self.assertNotIn("183947", texts[0])

    def test_no_windows_text(self) -> None:
        texts = schedule.format_schedule_messages(
            date(2026, 12, 19),
            "Точка Красоты",
            (schedule.MasterWindows("Карина", ()),),
        )

        self.assertEqual(texts, ["Свободных окон нет."])

    def test_long_answer_splits_by_masters(self) -> None:
        window = schedule.FreeWindow(10 * 60, 11 * 60)
        masters = tuple(
            schedule.MasterWindows(f"Мастер{index:02d}", (window,))
            for index in range(40)
        )
        texts = schedule.format_schedule_messages(
            date(2026, 12, 19), "Точка Красоты", masters, limit=160
        )

        self.assertGreater(len(texts), 1)
        expected_lines = {
            item.master + ": 10:00–11:00" for item in masters
        }
        seen_lines: set[str] = set()
        for text in texts:
            lines = text.splitlines()
            self.assertTrue(lines[0].startswith("Свободные окна на 19.12"))
            for line in lines[1:]:
                self.assertRegex(line, r"^Мастер\d{2}: 10:00–11:00$")
                seen_lines.add(line)
        self.assertEqual(seen_lines, expected_lines)


class ScheduleLoadCacheTests(unittest.TestCase):
    """Загрузка таблицы: кеш памяти 10 минут, копия на диске, отключённая фича."""

    def setUp(self) -> None:
        schedule.clear_schedule_cache()

    def tearDown(self) -> None:
        schedule.clear_schedule_cache()

    def test_memory_cache_ttl_ten_minutes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            cache_dir = Path(temporary)
            provider = _FakeProvider(content=_sample_bytes())
            now = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)
            clock = [0.0]

            first = schedule.load_schedule(
                sheet_id="sheet-1",
                provider=provider,
                cache_dir=cache_dir,
                now=now,
                monotonic=lambda: clock[0],
            )

            self.assertFalse(first.from_cache)
            self.assertEqual(provider.calls, ["sheet-1"])
            self.assertEqual(first.fetched_at, now)
            self.assertTrue((cache_dir / schedule.SCHEDULE_CACHE_FILENAME).is_file())
            self.assertTrue((cache_dir / schedule.SCHEDULE_META_FILENAME).is_file())
            self.assertIn(
                "лист «Расписание»", schedule.format_schedule_sync(first)
            )

            clock[0] = 599.0
            second = schedule.load_schedule(
                sheet_id="sheet-1",
                provider=provider,
                cache_dir=cache_dir,
                monotonic=lambda: clock[0],
            )
            self.assertEqual(len(provider.calls), 1)
            self.assertEqual(len(second.rows), 1)

            clock[0] = 601.0
            schedule.load_schedule(
                sheet_id="sheet-1",
                provider=provider,
                cache_dir=cache_dir,
                now=now,
                monotonic=lambda: clock[0],
            )
            self.assertEqual(len(provider.calls), 2)

    def test_network_error_uses_saved_copy_with_time(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            cache_dir = Path(temporary)
            now = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)  # 12:00 МСК
            schedule.load_schedule(
                sheet_id="sheet-1",
                provider=_FakeProvider(content=_sample_bytes()),
                cache_dir=cache_dir,
                now=now,
            )
            failing = _FakeProvider(error=DriveUnavailable("нет сети"))

            cached = schedule.load_schedule(
                sheet_id="sheet-1",
                provider=failing,
                cache_dir=cache_dir,
                now=now + timedelta(hours=1),
                force=True,
            )

            self.assertTrue(cached.from_cache)
            self.assertEqual(cached.fetched_at, now)
            self.assertEqual(len(cached.rows), 1)
            self.assertIn("сохранённая копия", cached.warnings[-1])
            self.assertIn("19.12 12:00", cached.warnings[-1])
            self.assertEqual(failing.calls, ["sheet-1"])

    def test_broken_download_uses_saved_copy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            cache_dir = Path(temporary)
            now = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)
            schedule.load_schedule(
                sheet_id="sheet-1",
                provider=_FakeProvider(content=_sample_bytes()),
                cache_dir=cache_dir,
                now=now,
            )

            cached = schedule.load_schedule(
                sheet_id="sheet-1",
                provider=_FakeProvider(content=b"broken"),
                cache_dir=cache_dir,
                now=now,
                force=True,
            )

            self.assertTrue(cached.from_cache)
            self.assertEqual(len(cached.rows), 1)

    def test_network_error_without_copy_raises(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(schedule.ScheduleUnavailable):
                schedule.load_schedule(
                    sheet_id="sheet-1",
                    provider=_FakeProvider(error=DriveUnavailable("нет сети")),
                    cache_dir=Path(temporary),
                )

    def test_feature_disabled_without_sheet_id(self) -> None:
        with patch.object(schedule, "SCHEDULE_SHEET_ID", ""):
            self.assertFalse(schedule.is_configured())
            with self.assertRaises(schedule.ScheduleNotConfigured) as ctx:
                schedule.load_schedule(sheet_id="")
            self.assertEqual(str(ctx.exception), "Расписание не подключено.")
        with patch.object(schedule, "SCHEDULE_SHEET_ID", "sheet-1"):
            self.assertTrue(schedule.is_configured())


class BranchMappingTests(unittest.TestCase):
    """Словарь «локация → филиал» из колонки «Филиал YC» базы знаний."""

    def _knowledge(self, directory: Path, sheets: dict) -> Path:
        workbook = Workbook()
        workbook.remove(workbook.active)
        for title, (headers, rows) in sheets.items():
            sheet = workbook.create_sheet(title)
            sheet.append(list(headers))
            for row in rows:
                sheet.append(list(row))
        path = directory / "03_База_знаний.xlsx"
        workbook.save(path)
        return path

    def test_mapping_from_knowledge_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._knowledge(
                Path(temporary),
                {
                    "01_Профиль бизнеса": (
                        ["location_id", "Название", "Филиал YC"],
                        [
                            ["TK", "Точка Красоты", 183947.0],
                            ["ZH_L", "Жидкий хлеб — Лукьяново", None],
                        ],
                    )
                },
            )

            mapping = schedule.load_branch_mapping(path)

            self.assertEqual(mapping.mapping, {"TK": "183947"})
            self.assertTrue(mapping.column_found)
            self.assertEqual(schedule.branch_for_location("TK", path), "183947")
            self.assertIsNone(schedule.branch_for_location("ZH_L", path))
            self.assertIsNone(schedule.branch_for_location("ZH_S", path))

    def test_column_found_on_any_sheet(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._knowledge(
                Path(temporary),
                {
                    "01_Профиль бизнеса": (
                        ["location_id", "Название"],
                        [["TK", "Салон"]],
                    ),
                    "02_Темы и рубрики": (
                        ["ID", "Локации", "Филиал YC"],
                        [["T-01", "Жидкий хлеб — Скрипово", 183950]],
                    ),
                },
            )

            mapping = schedule.load_branch_mapping(path)

            self.assertEqual(mapping.mapping, {"ZH_S": "183950"})

    def test_conflicting_branches_warn_and_not_set(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._knowledge(
                Path(temporary),
                {
                    "01_Профиль бизнеса": (
                        ["location_id", "Филиал YC"],
                        [["TK", "111"], ["TK", 222]],
                    )
                },
            )

            mapping = schedule.load_branch_mapping(path)

            self.assertEqual(mapping.mapping, {})
            self.assertTrue(
                any("несколько филиалов" in item for item in mapping.warnings)
            )

    def test_missing_branch_column_warns(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._knowledge(
                Path(temporary),
                {
                    "01_Профиль бизнеса": (
                        ["location_id", "Название"],
                        [["TK", "Салон"]],
                    )
                },
            )

            mapping = schedule.load_branch_mapping(path)

            self.assertEqual(mapping.mapping, {})
            self.assertFalse(mapping.column_found)
            self.assertTrue(any("Филиал YC" in item for item in mapping.warnings))


class ScheduleInspectTests(unittest.TestCase):
    """``schedule-inspect``: структура таблицы и словарь филиалов."""

    def test_inspect_reports_structure_and_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            knowledge = directory / "03_База_знаний.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "01_Профиль бизнеса"
            sheet.append(["location_id", "Филиал YC"])
            sheet.append(["TK", 183947.0])
            workbook.save(knowledge)
            provider = _FakeProvider(content=_sample_bytes())

            inspection = schedule.inspect_schedule(
                sheet_id="sheet-1",
                provider=provider,
                cache_dir=directory / "cache",
                knowledge_path=knowledge,
                now=datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc),
            )

            text = schedule.format_schedule_inspection(inspection)

            self.assertEqual(inspection.sheet_title, "Расписание")
            self.assertEqual(inspection.row_count, 1)
            self.assertEqual(inspection.first_date, date(2026, 12, 19))
            self.assertEqual(inspection.last_date, date(2026, 12, 19))
            self.assertEqual(inspection.branches, ("183947",))
            self.assertEqual(inspection.masters, ("Карина",))
            self.assertEqual(inspection.branch_mapping, {"TK": "183947"})
            self.assertIn("Листы (1): Расписание", text)
            self.assertIn("Заголовки (8):", text)
            self.assertIn("Филиал", text)
            self.assertIn("Строк расписания: 1", text)
            self.assertIn("Диапазон дат: 19.12.2026 — 19.12.2026", text)
            self.assertIn("Филиалы: 183947", text)
            self.assertIn("Мастера: Карина", text)
            self.assertIn("Локация → филиал: TK → 183947", text)


if __name__ == "__main__":
    unittest.main()

"""Пункт 5а: округление обрезанного начала сегодняшнего окна до 5 минут."""

import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from rag_assistant import schedule

MSK = ZoneInfo("Europe/Moscow")


class ScheduleRoundedStartTests(unittest.TestCase):
    def _data(self, *windows):
        return schedule.ScheduleData(
            sheet_title="Расписание",
            rows=(
                schedule.MasterDay(
                    branch="183947",
                    date=date(2026, 12, 19),
                    master="Карина",
                    work_intervals="10:00–22:00",
                    free_windows=tuple(windows),
                ),
            ),
        )

    def test_today_start_rounds_up_to_five_minutes(self) -> None:
        data = self._data(schedule.FreeWindow(10 * 60, 22 * 60, 720))

        masters = schedule.get_free_windows(
            date(2026, 12, 19),
            "183947",
            min_minutes=30,
            now=datetime(2026, 12, 19, 17, 49, tzinfo=MSK),
            data=data,
        )

        self.assertEqual(len(masters), 1)
        self.assertEqual(
            [window.label() for window in masters[0].windows],
            ["17:50–22:00"],
        )

    def test_rounded_window_shorter_than_min_minutes_is_hidden(self) -> None:
        # now=17:49 → начало 17:50, окно 17:50–17:52 = 2 минуты < 30.
        data = self._data(schedule.FreeWindow(10 * 60, 17 * 60 + 52))

        masters = schedule.get_free_windows(
            date(2026, 12, 19),
            "183947",
            min_minutes=30,
            now=datetime(2026, 12, 19, 17, 49, tzinfo=MSK),
            data=data,
        )

        self.assertEqual(len(masters), 1)
        self.assertEqual(masters[0].windows, ())

    def test_exact_five_minute_start_is_not_shifted(self) -> None:
        data = self._data(schedule.FreeWindow(10 * 60, 22 * 60, 720))

        masters = schedule.get_free_windows(
            date(2026, 12, 19),
            "183947",
            min_minutes=30,
            now=datetime(2026, 12, 19, 17, 45, tzinfo=MSK),
            data=data,
        )

        self.assertEqual(
            [window.label() for window in masters[0].windows],
            ["17:45–22:00"],
        )


if __name__ == "__main__":
    unittest.main()

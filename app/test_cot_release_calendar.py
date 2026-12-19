# ── test_cot_release_calendar.py ── Stdlib-only tests for the CFTC release calendar.
# Run from app/:  python3 -m unittest test_cot_release_calendar -v
# The CFTC went semiweekly with the release of 2026-12-16: Monday positions out Wednesday,
# Wednesday positions out Friday, 15:30 ET. Before it, Tuesday positions out Friday.

import unittest
from datetime import date, datetime

import fetch_cftc as F


def _at(y, m, d, hh=16, mm=0):
    return datetime(y, m, d, hh, mm)


class Calendar(unittest.TestCase):
    def test_december_2026_is_the_republished_semiweekly_month(self):
        dec = sorted(d for d in F._cot_release_dates_for_year(2026) if d.month == 12)
        self.assertEqual([d.day for d in dec], [4, 11, 16, 18, 23, 30])

    def test_2027_holds_the_cftc_schedule(self):
        days = F._cot_release_dates_for_year(2027)
        self.assertEqual(len(days), 104)
        odd = sorted(d for d in days if d.weekday() not in (2, 4))
        self.assertEqual(odd, [date(2027, 1, 4), date(2027, 6, 21), date(2027, 11, 15),
                               date(2027, 11, 29), date(2027, 12, 27)])

    def test_an_unlisted_year_falls_back_to_wednesday_and_friday(self):
        days = F._cot_release_dates_for_year(2031)
        self.assertTrue(days)
        self.assertEqual({d.weekday() for d in days}, {2, 4})


class PositionsDate(unittest.TestCase):
    def test_weekly_schedule_maps_to_tuesday(self):
        self.assertEqual(F._cot_report_date_for_release(date(2026, 12, 11)), date(2026, 12, 8))
        # Veterans Day 2026: the Friday release went out on Monday, still Tuesday positions.
        self.assertEqual(F._cot_report_date_for_release(date(2026, 11, 16)), date(2026, 11, 10))

    def test_semiweekly_wednesday_and_friday(self):
        self.assertEqual(F._cot_report_date_for_release(date(2026, 12, 16)), date(2026, 12, 14))
        self.assertEqual(F._cot_report_date_for_release(date(2026, 12, 18)), date(2026, 12, 16))
        self.assertEqual(F._cot_report_date_for_release(date(2026, 12, 23)), date(2026, 12, 21))

    def test_a_holiday_delayed_monday_release_carries_the_wednesday_before(self):
        self.assertEqual(F._cot_report_date_for_release(date(2027, 1, 4)), date(2026, 12, 30))
        self.assertEqual(F._cot_report_date_for_release(date(2027, 11, 29)), date(2027, 11, 24))


class LatestRelease(unittest.TestCase):
    def test_wednesday_release_opens_at_the_release_time(self):
        self.assertEqual(F._latest_released_cot_report(_at(2026, 12, 23, 15, 0)),
                         (date(2026, 12, 18), date(2026, 12, 16)))
        self.assertEqual(F._latest_released_cot_report(_at(2026, 12, 23, 16, 0)),
                         (date(2026, 12, 23), date(2026, 12, 21)))

    def test_next_release_after_christmas(self):
        self.assertEqual(F._next_cot_release(_at(2026, 12, 24)), date(2026, 12, 30))
        self.assertEqual(F._next_cot_release(_at(2026, 12, 30, 17, 0)), date(2027, 1, 4))


class HistoryDepth(unittest.TestCase):
    def _rows(self, dates):
        return {"X": [{"date": d.isoformat(), "cot_net": 1} for d in dates]}

    def test_weekly_history_keeps_260_reports(self):
        start = date(2020, 1, 7)
        dates = [date.fromordinal(start.toordinal() + 7 * i) for i in range(300)]
        out = F._finish_cot_result(self._rows(dates), "test")
        self.assertEqual(len(out["X"]), 260)

    def test_semiweekly_history_keeps_five_years_not_260_reports(self):
        start = date(2020, 1, 6)
        dates = []
        for i in range(300):
            monday = date.fromordinal(start.toordinal() + 7 * i)
            dates += [monday, date.fromordinal(monday.toordinal() + 2)]
        out = F._finish_cot_result(self._rows(dates), "test")
        first = date.fromisoformat(out["X"][0]["date"])
        last = date.fromisoformat(out["X"][-1]["date"])
        self.assertGreater(len(out["X"]), 500)
        self.assertGreaterEqual((last - first).days, 259 * 7 - 2)


if __name__ == "__main__":
    unittest.main()

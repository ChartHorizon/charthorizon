# ── test_cot_hedge_prev.py ── Stdlib-only tests for the "previous" hedging-program reading.
# Run from app/:  python3 -m unittest test_cot_hedge_prev -v
# The CFTC went semiweekly on 2026-12-16 (Monday positions out Wednesday, Wednesday positions
# out Friday), and the Hedgers' Ledger went with it: one issue per release. `cot_hedge_prev` feeds
# that Ledger's turns, so "previous" means ONE REPORT back, the report the previous issue read.
# (For the single issue of 2026-12-19 it meant a week back, while the Ledger was still weekly.)

import unittest

import screener


def _series(points):
    return [{"date": d, "cot_net": v} for d, v in points]


# Six months sliding lower, then a jump above the midpoint in Monday's report that holds on
# Wednesday.
_SLIDE = [(f"2026-{m:02d}-{d:02d}", -i) for i, (m, d) in enumerate(
    [(6, 23), (7, 7), (7, 21), (8, 4), (8, 18), (9, 1), (9, 15), (9, 29), (10, 13),
     (10, 27), (11, 10), (11, 24), (12, 8)])]


class PreviousReport(unittest.TestCase):
    def test_monday_report_compares_with_the_wednesday_before(self):
        # The Wednesday-release issue reads Monday's positions against the previous Friday
        # release (the Wednesday before): the jump is a turn in THAT issue.
        s = _series(_SLIDE + [("2026-12-14", 500)])
        self.assertEqual(screener._screener_cot_hedge_signal(s), "bullish")
        self.assertEqual(screener._screener_cot_hedge_signal(s[:-1]), "bearish")

    def test_the_friday_issue_does_not_report_mondays_turn_again(self):
        s = _series(_SLIDE + [("2026-12-14", 500), ("2026-12-16", 510)])
        self.assertEqual(screener._screener_cot_hedge_signal(s), "bullish")
        self.assertEqual(screener._screener_cot_hedge_signal(s[:-1]), "bullish")


if __name__ == "__main__":
    unittest.main()

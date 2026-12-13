# ── test_screener_score.py ── Stdlib-only unit tests for the screener alignment rule.
# Run from app/:  python3 -m unittest test_screener_score -v
# No network: screener_score is pure; the summary fixtures are an empty market and
# hand-built seasonal curves.

import unittest
from unittest import mock

import screener


class SignalDirection(unittest.TestCase):
    def test_bullish_and_premium_are_positive(self):
        self.assertEqual(screener._signal_dir("bullish"), 1)
        self.assertEqual(screener._signal_dir("premium"), 1)

    def test_bearish_and_discount_are_negative(self):
        self.assertEqual(screener._signal_dir("bearish"), -1)
        self.assertEqual(screener._signal_dir("discount"), -1)

    def test_neutral_missing_and_unknown_are_zero(self):
        for value in ("neutral", None, "", "wat"):
            self.assertEqual(screener._signal_dir(value), 0, value)


class ScreenerScore(unittest.TestCase):
    def test_full_bullish_alignment_is_plus_three(self):
        self.assertEqual(screener.screener_score(
            {"seasonal": "bullish", "cot_hedge": "bullish", "structure": "premium"}), 3)

    def test_full_bearish_alignment_is_minus_three(self):
        self.assertEqual(screener.screener_score(
            {"seasonal": "bearish", "cot_hedge": "bearish", "structure": "discount"}), -3)

    def test_missing_structure_counts_as_neutral(self):
        # Yahoo drops quotes for thin deferred months, so structure can be absent.
        self.assertEqual(screener.screener_score(
            {"seasonal": "bullish", "cot_hedge": "bullish"}), 2)

    def test_plain_cot_is_ignored(self):
        # A row that still carries the removed signal (a pre-change screener.json)
        # must not have it counted.
        self.assertEqual(screener.screener_score(
            {"seasonal": "bullish", "cot": "bearish", "cot_hedge": "bullish",
             "structure": "premium"}), 3)

    def test_abs_two_means_two_aligned_and_one_neutral(self):
        # The whole design rests on this: with THREE signals, |score| == 2 can only be
        # produced by two agreeing votes plus one neutral -- an opposing vote can never
        # get past |score| == 1. Asserted exhaustively over all 27 combinations.
        for seasonal in ("bullish", "bearish", "neutral"):
            for hedge in ("bullish", "bearish", "neutral"):
                for structure in ("premium", "discount", None):
                    row = {"seasonal": seasonal, "cot_hedge": hedge, "structure": structure}
                    dirs = [screener._signal_dir(row[k]) for k in screener.SCORE_SIGNALS]
                    score = screener.screener_score(row)
                    if abs(score) == 2:
                        self.assertEqual(dirs.count(0), 1, row)
                        self.assertNotIn(-1 if score > 0 else 1, dirs, row)


class SummaryRow(unittest.TestCase):
    """build_screener_summary over one empty market: every signal resolves to None,
    which is the cheapest fixture that still exercises the row shape."""

    def _row(self):
        by_cat = {"Grains": {"corn": {
            "display_name": "Corn",
            "continuous_contract": {"history": [], "seasonal_history": []},
            "contracts": [],
            "cot_series": [],
            "calendar_spread_series": [],
        }}}
        return screener.build_screener_summary(by_cat)[0]

    def test_row_carries_a_score(self):
        self.assertEqual(self._row()["score"], 0)

    def test_row_no_longer_carries_the_plain_cot_signal(self):
        self.assertNotIn("cot", self._row())


def _ramp_curves(start=100, days=40, points=20.0):
    """Four identical 365-day curves, flat at 100 except one linear rise: one bullish season."""
    curve, level = [], 100.0
    for d in range(365):
        curve.append(level)
        if start <= d < start + days:
            level += points / days
    return [list(curve) for _ in range(4)]


class SeasonalDays(unittest.TestCase):
    """`seasonal_days` is the gated 365-day sequence the Seasonals tab's timeline projects onto
    real dates. It must be exactly the sequence the Seasonal badge reads, or a bar would sit
    where the badge is neutral."""

    def _row(self, curves):
        by_cat = {"Grains": {"corn": {
            "display_name": "Corn",
            "continuous_contract": {"history": [], "seasonal_history": []},
            "contracts": [], "cot_series": [], "calendar_spread_series": [],
        }}}
        return screener.build_screener_summary(by_cat, seasonal_curves={"corn": curves})[0]

    def test_the_days_are_the_gated_sequence(self):
        curves = _ramp_curves()
        days = self._row(curves)["seasonal_days"]
        expected = "".join({1: "+", -1: "-"}.get(v, "0")
                           for v in screener._seasonal_gated_sequence(curves))
        self.assertEqual(days, expected)
        self.assertEqual(len(days), 365)
        self.assertIn("+", days)

    def test_no_usable_seasonal_has_no_days(self):
        self.assertIsNone(self._row([])["seasonal_days"])

    def test_the_sequence_is_built_once_per_market(self):
        with mock.patch.object(screener, "_seasonal_gated_sequence",
                               wraps=screener._seasonal_gated_sequence) as built:
            self._row(_ramp_curves())
        self.assertEqual(built.call_count, 1)

    def test_signal_and_event_match_the_standalone_helpers(self):
        curves = _ramp_curves()
        row = self._row(curves)
        self.assertEqual(row["seasonal"], screener._screener_seasonal_signal([], curves=curves))
        self.assertEqual(row["seasonal_event"],
                         screener._screener_seasonal_event([], curves=curves))


if __name__ == "__main__":
    unittest.main()

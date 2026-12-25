# ── test_seasonal_seasons.py ── Only long, distinct seasons count.
# The seasonal signal is one day-of-year sequence built from the four seasonal curves (screener.py),
# shared by the screener, the Weekly Outlook, the 3/3 log and the card export. Pinned here:
#   - a season shorter than SEASONAL_MIN_SEASON_DAYS, or whose curves move less than
#     SEASONAL_MIN_SEASON_SHARE of their range, is removed whole and leaves no stub behind;
#   - a removed season stops cutting into an opposite neighbour, which gets those days back;
#   - a curve is read across Dec 31 as continuing from December, so a market's yearly drift is
#     never voted as a December season (cocoa's 5Y curve "fell" 73 points in 21 days that way);
#   - a season runs from the day after its curves' low to the day of their top, as the Seasonals
#     tab draws them: the days a curve creeps along before the rise, or falls after the top, are
#     not part of it (platinum's December season ran Dec 2 - Jan 1 on a rise of Dec 9 - Dec 26);
#   - a pause of up to SEASONAL_MAX_PAUSE_DAYS inside a season does not split it.
# Run from app/:  python3 -m unittest test_seasonal_seasons -v
# No network.

from __future__ import annotations

import unittest
from datetime import date, timedelta

from screener import (
    SEASONAL_MAX_PAUSE_DAYS,
    SEASONAL_MIN_SEASON_DAYS,
    SEASONAL_MIN_SEASON_SHARE,
    _SeasonalCurve,
    _seasonal_aggregate_dir,
    _seasonal_bridge_pauses,
    _seasonal_confirmed_votes,
    _seasonal_curve_direction,
    _seasonal_distinct_curves,
    _seasonal_drop_minor_seasons,
    _seasonal_gated_sequence,
    _seasonal_runs,
    _seasonal_season_edges,
    _seasonal_season_share,
    _seasonal_smear,
)

N = 365


def _curves(*ramps):
    """Four identical 365-day curves, flat at 100 except for linear ramps (start, days, points)."""
    steps = [0.0] * N
    for start, days, points in ramps:
        for i in range(start, start + days):
            steps[i] += points / days
    curve, level = [], 100.0
    for step in steps:
        curve.append(level)
        level += step
    return [list(curve) for _ in range(4)]


def _ungated(curves):
    """The sequence as it was before the season gate: flicker filter and smear only."""
    raw = [_seasonal_aggregate_dir(curves, d) for d in range(N)]
    return _seasonal_smear(_seasonal_confirmed_votes(raw))


def _quiet_new_year_rows(years=20, first_year=2005):
    """Daily bars of a market that rises 30 % from late January to December every year and drifts
    down by a fraction of a point either side of the new year: a trend with no December season."""
    rows, price = [], 100.0
    for y in range(first_year, first_year + years):
        d, last = date(y, 1, 1), price
        while d.year == y:
            if d.weekday() < 5:
                doy = min((d - date(y, 1, 1)).days, 364)
                if doy <= 20:
                    level = 100 - 0.2 * doy / 20
                elif doy <= 334:
                    level = 99.8 + 30.2 * (doy - 20) / 314
                else:
                    level = 130 - 0.3 * (doy - 334) / 30
                last = price * level / 100
                rows.append({"date": d.isoformat(), "open": last, "close": last})
            d += timedelta(days=1)
        price = last
    return rows


class SeasonGateTests(unittest.TestCase):

    def test_a_long_distinct_season_passes(self):
        curves = _curves((100, 30, 10))
        runs = _seasonal_runs(_ungated(curves))
        self.assertEqual(len(runs), 1)
        self.assertGreaterEqual(runs[0][1], SEASONAL_MIN_SEASON_DAYS)
        self.assertEqual(_seasonal_runs(_seasonal_gated_sequence(curves)), [(101, 30, 1)])

    def test_a_short_season_is_removed_whole(self):
        curves = _curves((100, 14, 10))
        runs = _seasonal_runs(_ungated(curves))
        self.assertEqual(len(runs), 1)                          # the vote did see it ...
        self.assertLess(runs[0][1], SEASONAL_MIN_SEASON_DAYS)
        self.assertEqual(_seasonal_gated_sequence(curves), [0] * N)   # ... and it does not count

    def test_a_long_faint_season_is_removed(self):
        # 3 points on a curve whose range is 23: a wiggle beside the 20-point season.
        self.assertLess(3 / 23, SEASONAL_MIN_SEASON_SHARE)
        curves = _curves((50, 30, 20), (200, 40, 3))
        before = _seasonal_runs(_ungated(curves))
        self.assertEqual(len(before), 2)
        self.assertTrue(all(length >= SEASONAL_MIN_SEASON_DAYS for _, length, _ in before))
        self.assertEqual(_seasonal_runs(_seasonal_gated_sequence(curves)), [(51, 30, 1)])

    def test_a_removed_season_leaves_no_stub_and_stops_cutting_its_neighbour(self):
        conf = [0] * N
        for d in range(100, 105):
            conf[d] = -1                                        # 5 bearish votes: no season
        for d in range(106, 131):
            conf[d] = 1                                         # 25 bullish votes right behind
        curves = _curves((106, 45, 10))
        before = _seasonal_smear(conf)
        self.assertEqual(before[106:108], [0, 0])               # the bearish tail cancelled them
        after = _seasonal_smear(_seasonal_drop_minor_seasons(conf, curves))
        self.assertNotIn(-1, after)
        self.assertEqual(_seasonal_runs(after), [(106, 28, 1)])


class SeasonTimingTests(unittest.TestCase):
    """A season runs from the day after its curves' low to the day of their top, as the Seasonals tab
    draws them. The vote alone cannot say so: it judges 21 days at a time, so it answers late to a
    low (the Australian dollar's: Dec 18, on from Dec 23) and carries a steep rise past its top
    (platinum's: Dec 26, on until Jan 1)."""

    def _season(self, *ramps):
        runs = _seasonal_runs(_seasonal_gated_sequence(_curves(*ramps)))
        self.assertEqual(len(runs), 1)
        first, length, v = runs[0]
        return first, first + length - 1, v

    def test_a_rise_reads_bullish_from_its_low_to_its_top(self):
        for start, days in ((100, 30), (100, 40), (200, 60)):
            with self.subTest(start=start, days=days):      # low on `start`, top on `start + days`
                self.assertEqual(self._season((start, days, 10)), (start + 1, start + days, 1))

    def test_a_fall_is_timed_the_same_way(self):
        self.assertEqual(self._season((100, 30, -10)), (101, 130, -1))

    def test_creeping_days_before_the_rise_are_not_part_of_it(self):
        # Platinum: hardly higher on Dec 8 than in late November, then the whole rise at once.
        self.assertEqual(self._season((100, 20, 2), (120, 20, 20)), (121, 140, 1))

    def test_one_curve_still_falling_does_not_hold_the_season_back(self):
        # WTI, 2026-12-25: 5Y, 10Y and Max had their low by Dec 10, the 15Y fell on to Dec 18.
        turned = _curves((100, 10, 1.5), (110, 25, 10))[0]
        falling = _curves((100, 10, -3), (110, 25, 10))[0]
        conf = [0] * N
        for d in range(103, 135):
            conf[d] = 1
        self.assertEqual(_seasonal_runs(_seasonal_season_edges(conf, [turned] * 3 + [falling])),
                         [(101, 35, 1)])
        self.assertEqual(_seasonal_runs(_seasonal_season_edges(conf, [turned] * 2 + [falling] * 2)),
                         [(111, 25, 1)])

    def test_one_curve_already_falling_does_not_end_the_season(self):
        rising = _curves((100, 25, 10), (125, 8, 1.2))[0]
        topped = _curves((100, 25, 10), (125, 8, -3))[0]
        conf = [0] * N
        for d in range(103, 128):
            conf[d] = 1
        self.assertEqual(_seasonal_runs(_seasonal_season_edges(conf, [rising] * 3 + [topped])),
                         [(101, 33, 1)])
        self.assertEqual(_seasonal_runs(_seasonal_season_edges(conf, [rising] * 2 + [topped] * 2)),
                         [(101, 25, 1)])

    def test_a_fall_right_after_the_top_ends_the_season(self):
        self.assertEqual(self._season((100, 25, 25), (125, 20, -8)), (101, 125, 1))

    def test_a_season_across_the_year_end_keeps_its_edges(self):
        curve, level = [], 100.0
        for d in range(N):                      # rises Jan 1-11 and from Dec 17 on, flat between
            curve.append(level)
            level += 0.5 if d < 10 or d >= 350 else 0.0
        curves = [list(curve) for _ in range(4)]
        self.assertEqual(_seasonal_runs(_seasonal_gated_sequence(curves)), [(351, 25, 1)])

    def test_a_season_whose_rise_is_too_short_does_not_count(self):
        # Voted for more than two weeks, but all of the move is made in six days.
        curves = _curves((92, 22, 3), (114, 6, 20), (120, 14, 2))
        self.assertGreaterEqual(_seasonal_runs(_ungated(curves))[0][1], SEASONAL_MIN_SEASON_DAYS)
        self.assertEqual(_seasonal_gated_sequence(curves), [0] * N)

    def test_a_rise_and_the_fall_behind_it_meet_at_the_top(self):
        runs = _seasonal_runs(_seasonal_gated_sequence(_curves((100, 30, 15), (130, 30, -15))))
        self.assertEqual(runs, [(101, 30, 1), (131, 30, -1)])

    def test_the_edges_are_read_off_the_drawn_curve_not_the_smoothed_one(self):
        # Up to a sharp top, then straight down: the 7-day smoothing moves that top forward.
        smoothed, drawn = _curves((100, 30, 10))[0], _curves((104, 30, 10), (134, 5, -9))[0]
        curves = [_SeasonalCurve(smoothed, drawn) for _ in range(4)]
        conf = [1 if 103 <= d <= 130 else 0 for d in range(N)]
        self.assertEqual(_seasonal_runs(_seasonal_season_edges(conf, curves)), [(105, 30, 1)])

    def test_the_built_curves_carry_what_the_tab_draws(self):
        for c in _seasonal_distinct_curves(_quiet_new_year_rows()):
            self.assertEqual(len(c.drawn), N)
            self.assertAlmostEqual(c[180], sum(c.drawn[177:184]) / 7)


class SeasonPauseTests(unittest.TestCase):
    """A pause of up to SEASONAL_MAX_PAUSE_DAYS inside a season does not split it: the Nasdaq rises
    from mid-May to mid-July with one curve dipping for a few days in June, and split there, each
    half fell under the share gate and the whole season vanished."""

    def _conf(self, *runs):
        conf = [0] * N
        for start, days, v in runs:
            for d in range(start, start + days):
                conf[d % N] = v
        return conf

    def test_a_short_pause_is_part_of_the_season(self):
        gap = SEASONAL_MAX_PAUSE_DAYS
        conf = self._conf((100, 20, 1), (120 + gap, 20, 1))
        self.assertEqual(_seasonal_runs(_seasonal_bridge_pauses(conf)), [(100, 40 + gap, 1)])

    def test_a_longer_pause_ends_the_season(self):
        conf = self._conf((100, 20, 1), (121 + SEASONAL_MAX_PAUSE_DAYS, 20, 1))
        self.assertEqual(_seasonal_bridge_pauses(conf), conf)

    def test_a_turn_is_never_bridged(self):
        conf = self._conf((100, 20, 1), (123, 20, -1))
        self.assertEqual(_seasonal_bridge_pauses(conf), conf)

    def test_a_pause_across_the_year_end_is_bridged(self):
        # Dec 7 .. Dec 26, then Jan 3 .. Jan 22: the 7 days Dec 27 .. Jan 2 between them.
        conf = self._conf((340, 20, 1), (SEASONAL_MAX_PAUSE_DAYS - 5, 20, 1))
        self.assertEqual(_seasonal_runs(_seasonal_bridge_pauses(conf)),
                         [(340, 40 + SEASONAL_MAX_PAUSE_DAYS, 1)])

    def test_the_gate_judges_the_bridged_season_whole(self):
        # A 4-point rise on a curve whose range is 16: each half of the votes covers too little of
        # it to pass the share gate, the season they make together passes. (Range 12 until the
        # gate went from 0.25 to 0.20 on 2026-12-06: one half then measured 0.22 and passed alone.)
        curves = _curves((100, 50, 4), (250, 20, -16))
        conf = self._conf((103, 18, 1), (127, 20, 1))           # a 6-day pause between them
        self.assertLess(_seasonal_season_share(curves, 103, 120, 1), SEASONAL_MIN_SEASON_SHARE)
        self.assertLess(_seasonal_season_share(curves, 127, 146, 1), SEASONAL_MIN_SEASON_SHARE)
        self.assertEqual(_seasonal_drop_minor_seasons(conf, curves), [0] * N)
        bridged = _seasonal_bridge_pauses(conf)
        self.assertEqual(_seasonal_drop_minor_seasons(bridged, curves), bridged)


class YearEndTests(unittest.TestCase):

    def setUp(self):
        self.curves = _seasonal_distinct_curves(_quiet_new_year_rows())
        self.assertEqual(len(self.curves), 4)

    def test_the_curve_is_not_smoothed_into_the_other_end_of_the_year(self):
        for c in self.curves:
            self.assertLess(abs(c[364] - c[361]), 0.5)          # was dragged toward January's 100
            self.assertLess(abs(c[0] - c[3]), 0.5)              # and January toward December

    def test_a_trend_is_not_voted_as_a_december_season(self):
        for c in self.curves:
            for doy in range(330, N):
                self.assertNotEqual(_seasonal_curve_direction(c, doy), -1, doy)
        self.assertNotIn(-1, _seasonal_gated_sequence(self.curves))


if __name__ == "__main__":
    unittest.main()

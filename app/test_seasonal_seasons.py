# ── test_seasonal_seasons.py ── Only lasting seasons that came in most years count.
# The seasonal signal is one day-of-year sequence built from the four seasonal curves (screener.py),
# shared by the screener, the Weekly Outlook, the 3/3 log and the card export. Pinned here:
#   - three of the four curves carry a season, and the 5Y counts least: it cannot block the three
#     longer ones, any of which can block;
#   - a quiet market is judged on its own scale (the 2Y note moves half a point in a year);
#   - a season counts from SEASONAL_MIN_SEASON_DAYS between its edges on, and one that is removed
#     goes whole and leaves no stub behind;
#   - a season the daily vote shows only briefly counts when it is distinct as a whole;
#   - a season counts when the market made it in SEASONAL_MIN_YEAR_RATE of its years, or of the last
#     SEASONAL_RECENT_YEARS while more than half of all agree;
#   - a removed season stops cutting into an opposite neighbour, which gets those days back;
#   - a curve is read across Dec 31 as continuing from December, so a market's yearly drift is
#     never voted as a December season (cocoa's 5Y curve "fell" 73 points in 21 days that way);
#   - a season runs from the day after its curves' low to the day of their top, as the Seasonals
#     tab draws them: the days a curve creeps along before the rise, or falls after the top, are
#     not part of it (platinum's December season ran Dec 2 - Jan 1 on a rise of Dec 9 - Dec 26);
#   - a pause of up to SEASONAL_MAX_PAUSE_DAYS inside a season does not split it;
#   - the signal reads the strong seasons only, those the market makes clearly more often than it
#     goes that way anyway; the others, and fainter ones, are weak and only drawn.
# Run from app/:  python3 -m unittest test_seasonal_seasons -v
# No network.

from __future__ import annotations

import unittest
from datetime import date, timedelta
from unittest import mock

import screener

from screener import (
    SEASONAL_MAX_PAUSE_DAYS,
    SEASONAL_MIN_SEASON_DAYS,
    SEASONAL_MIN_YEAR_RATE,
    _SeasonalCurve,
    _seasonal_add_brief_seasons,
    _seasonal_aggregate_dir,
    _seasonal_bridge_pauses,
    _seasonal_confirmed_votes,
    _seasonal_curve_direction,
    _seasonal_distinct_curves,
    _seasonal_drop_short_seasons,
    _seasonal_gated_sequence,
    _seasonal_seasons,
    _seasonal_split_seasons,
    _seasonal_strong_seasons,
    _seasonal_weak_seasons,
    _seasonal_runs,
    _seasonal_usual_share,
    _seasonal_season_edges,
    _seasonal_smear,
    _seasonal_year_levels,
    _seasonal_is_reliable,
    _seasonal_join_seasons,
    _seasonal_year_rate,
    _screener_doy,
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
        self.assertEqual(_seasonal_runs(_seasonal_seasons(curves)), [(101, 30, 1)])

    def test_two_weeks_are_enough(self):
        # The vote judges 21 days at a time, so it sees two weeks on fewer days than they last; the
        # length is measured between the edges. The bonds' fall of 2-16 February went that way.
        for days in (14, 15):
            with self.subTest(days=days):
                curves = _curves((100, days, 10))
                self.assertLess(_seasonal_runs(_ungated(curves))[0][1], SEASONAL_MIN_SEASON_DAYS)
                self.assertEqual(_seasonal_runs(_seasonal_seasons(curves)), [(101, days, 1)])

    def test_a_short_faint_season_is_removed_whole(self):
        curves = _curves((100, 13, 3), (200, 60, 20))
        self.assertEqual(len(_seasonal_runs(_ungated(curves))), 2)    # the vote did see it ...
        self.assertEqual(_seasonal_runs(_seasonal_seasons(curves)), [(201, 60, 1)])

    def test_a_short_distinct_one_counts(self):
        self.assertEqual(_seasonal_runs(_seasonal_seasons(_curves((100, 13, 10)))),
                         [(101, 13, 1)])

    def test_a_quiet_market_is_judged_on_its_own_scale(self):
        # The 2Y's 15-year curve moves 0.43 points in a year. A floor of 0.35 points kept it from
        # ever voting, and the 5Y note's curves had to move a quarter of their range in 21 days.
        for points in (10, 1, 0.4, -0.4):
            with self.subTest(points=points):
                self.assertEqual(_seasonal_runs(_seasonal_seasons(_curves((100, 40, points)))),
                                 [(101, 40, 1 if points > 0 else -1)])
        self.assertEqual(_seasonal_seasons(_curves()), [0] * N)       # flat: no direction

    def test_a_long_faint_season_counts(self):
        # 3 points on a curve whose range is 23. Until 2026-12-25 a season had to move a fifth of
        # its curves' yearly range; now it has to last, and to have come in most years.
        curves = _curves((50, 30, 20), (200, 40, 3))
        self.assertEqual(_seasonal_runs(_seasonal_seasons(curves)), [(51, 30, 1), (201, 40, 1)])

    def test_a_removed_season_leaves_no_stub_and_stops_cutting_its_neighbour(self):
        conf = [0] * N
        for d in range(100, 105):
            conf[d] = -1                                        # 5 bearish votes: no season
        for d in range(106, 131):
            conf[d] = 1                                         # 25 bullish votes right behind
        before = _seasonal_smear(conf)
        self.assertEqual(before[106:108], [0, 0])               # the bearish tail cancelled them
        after = _seasonal_smear(_seasonal_drop_short_seasons(conf))
        self.assertNotIn(-1, after)
        self.assertEqual(_seasonal_runs(after), [(106, 28, 1)])


class SeasonTimingTests(unittest.TestCase):
    """A season runs from the day after its curves' low to the day of their top, as the Seasonals tab
    draws them. The vote alone cannot say so: it judges 21 days at a time, so it answers late to a
    low (the Australian dollar's: Dec 18, on from Dec 23) and carries a steep rise past its top
    (platinum's: Dec 26, on until Jan 1)."""

    def _season(self, *ramps):
        runs = _seasonal_runs(_seasonal_seasons(_curves(*ramps)))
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
        runs = _seasonal_runs(_seasonal_seasons(_curves((100, 25, 25), (125, 20, -8))))
        self.assertEqual(runs, [(101, 25, 1), (126, 20, -1)])     # and is a season of its own

    def test_a_season_across_the_year_end_keeps_its_edges(self):
        curve, level = [], 100.0
        for d in range(N):                      # rises Jan 1-11 and from Dec 17 on, flat between
            curve.append(level)
            level += 0.5 if d < 10 or d >= 350 else 0.0
        curves = [list(curve) for _ in range(4)]
        self.assertEqual(_seasonal_runs(_seasonal_seasons(curves)), [(351, 25, 1)])

    def test_a_season_whose_rise_is_too_short_does_not_count(self):
        # Voted for more than two weeks, but all of the move is made in six days.
        curves = _curves((92, 22, 3), (114, 6, 20), (120, 14, 2))
        self.assertGreaterEqual(_seasonal_runs(_ungated(curves))[0][1], SEASONAL_MIN_SEASON_DAYS)
        self.assertEqual(_seasonal_seasons(curves), [0] * N)

    def test_leaving_out_slow_days_does_not_cost_the_season(self):
        # The pound: low on Nov 22, most of the rise by Dec 3, sideways to its top on Dec 14.
        # Trimmed to 11 days it was gone.
        conf = [1 if 100 <= d < 120 else 0 for d in range(N)]
        slow_end = _curves((100, 11, 10), (121, 1, 0.6))
        self.assertEqual(_seasonal_runs(_seasonal_season_edges(conf, slow_end)), [(101, 22, 1)])
        slow_start = _curves((95, 1, 0.6), (103, 12, 10))
        self.assertEqual(_seasonal_runs(_seasonal_season_edges(conf, slow_start)), [(96, 20, 1)])

    def test_only_the_side_that_is_needed_comes_back(self):
        conf = [1 if 100 <= d < 120 else 0 for d in range(N)]
        both = _curves((91, 1, 0.6), (100, 11, 10), (116, 1, 0.4))    # 9 slow days before, 6 after
        self.assertEqual(_seasonal_runs(_seasonal_season_edges(conf, both)), [(101, 17, 1)])

    def test_flat_days_come_back_only_as_far_as_the_two_weeks_need(self):
        # Copper falls to Aug 9 and goes flat; a hair's breadth lower on Aug 19 had dragged the end
        # there, and the season failed on it.
        conf = [1 if 100 <= d < 120 else 0 for d in range(N)]
        flat_end = _curves((100, 11, 10), (121, 1, 0.2))
        self.assertEqual(_seasonal_runs(_seasonal_season_edges(conf, flat_end)), [(101, 14, 1)])
        flat_start = _curves((95, 1, 0.2), (103, 12, 10))
        self.assertEqual(_seasonal_runs(_seasonal_season_edges(conf, flat_start)), [(102, 14, 1)])

    def test_a_jump_of_a_few_days_stays_out(self):
        conf = [1 if 100 <= d < 120 else 0 for d in range(N)]
        jump = _curves((92, 13, 1), (105, 9, 20), (114, 10, 1))
        self.assertEqual(_seasonal_season_edges(conf, jump), [0] * N)

    def test_a_rise_and_the_fall_behind_it_meet_at_the_top(self):
        runs = _seasonal_runs(_seasonal_seasons(_curves((100, 30, 15), (130, 30, -15))))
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
    half fell under the gate of the time and the whole season vanished."""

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
        conf = self._conf((103, 6, 1), (115, 6, 1))             # two short halves, a 6-day pause
        self.assertEqual(_seasonal_drop_short_seasons(conf), [0] * N)
        bridged = _seasonal_bridge_pauses(conf)
        self.assertEqual(_seasonal_drop_short_seasons(bridged), bridged)


class BriefSeasonTests(unittest.TestCase):
    """The daily vote needs three curves to move enough on the same day. The pound rises from Apr 8 to
    Apr 29 on all four (19 of 26 years), but three of them agreed on three days only.
    Such a season is judged as a whole."""

    RISE, FLAT = _curves((100, 22, 10))[0], _curves((300, 30, 10))[0]
    FALL = _curves((100, 22, -10))[0]
    CONF = [1 if 110 <= d < 115 else 0 for d in range(N)]       # five votes inside a 22-day rise

    def _added(self, curves, seq=None):
        return _seasonal_runs(_seasonal_add_brief_seasons(seq or [0] * N, self.CONF, curves))

    def test_a_distinct_rise_counts_although_the_vote_shows_it_briefly(self):
        self.assertEqual(_seasonal_drop_short_seasons(self.CONF), [0] * N)       # too few votes
        self.assertEqual(self._added([self.RISE] * 4), [(101, 22, 1)])

    def test_a_faint_one_does_not(self):
        faint = _curves((100, 22, 3), (200, 60, 20))[0]                          # 13 % of the range
        self.assertEqual(self._added([faint] * 4), [])

    def test_a_distinct_move_of_a_week_counts(self):
        # The euro falls from Apr 30 to May 12 on all four curves.
        self.assertEqual(self._added([_curves((106, 9, 10))[0]] * 4), [(107, 9, 1)])
        self.assertEqual(self._added([_curves((108, 7, 10))[0]] * 4), [(109, 7, 1)])
        self.assertEqual(self._added([_curves((109, 6, 10))[0]] * 4), [])                 # six days
        self.assertEqual(self._added([_curves((106, 9, 3), (200, 60, 20))[0]] * 4), [])   # faint

    def test_a_short_one_keeps_its_slow_days(self):
        slow_start = _curves((102, 6, 1.5), (108, 7, 10))[0]
        self.assertEqual(self._added([slow_start] * 4), [(103, 13, 1)])

    def test_a_short_one_needs_no_few_votes(self):
        # Voted on enough days for the season gate, but shorter than two weeks between its edges.
        conf = [1 if 105 <= d < 118 else 0 for d in range(N)]
        curves = [_curves((106, 9, 10))[0]] * 4
        self.assertEqual(_seasonal_season_edges(conf, curves), [0] * N)
        self.assertEqual(_seasonal_runs(_seasonal_add_brief_seasons([0] * N, conf, curves)),
                         [(107, 9, 1)])

    def test_the_5y_counts_least_here_too(self):
        self.assertEqual(self._added([self.FLAT] + [self.RISE] * 3), [(101, 22, 1)])
        self.assertEqual(self._added([self.RISE] * 3 + [self.FLAT]), [(101, 22, 1)])
        self.assertEqual(self._added([self.RISE] * 3 + [self.FALL]), [])
        self.assertEqual(self._added([self.FLAT] * 2 + [self.RISE] * 2), [])

    def test_it_only_fills_free_ground(self):
        # WTI's rise of Jan 9-26 lies half inside the season of Dec 10 - Jan 14: no second season.
        seq = [1 if 80 <= d < 106 else 0 for d in range(N)]
        self.assertEqual(self._added([self.RISE] * 4, seq), [(80, 26, 1)])

    def test_it_needs_the_year_rate_of_every_season(self):
        def curves(right):
            built = [_SeasonalCurve(self.RISE, self.RISE) for _ in range(4)]
            built[-1].levels = {y: [100.0 + (i if y < 2000 + right else -i) for i in range(N)]
                                for y in range(2000, 2020)}
            return built
        self.assertEqual(self._added(curves(12)), [(101, 22, 1)])
        self.assertEqual(self._added(curves(11)), [])
        lucky = curves(11)                                       # the twelfth on its last day only
        lucky[-1].levels[2019][122] = 200.0
        self.assertEqual(_seasonal_year_rate(lucky[-1].levels, 101, 22, 1), (12, 20))
        self.assertEqual(self._added(lucky), [])
        recent = curves(11)                                      # 11 of 20, but 9 of the last 15
        for a, b in zip(range(2002, 2011), range(2011, 2020)):
            recent[-1].levels[a], recent[-1].levels[b] = recent[-1].levels[b], recent[-1].levels[a]
        self.assertEqual(self._added(recent), [(101, 22, 1)])

    def test_two_days_of_votes_are_enough_for_it(self):
        # The euro's fall of February: three curves agreed on Feb 13 and 14 only.
        early, late = _curves((100, 22, 10))[0], _curves((115, 22, 10))[0]
        curves = [early, early, late, late]
        votes = [_seasonal_aggregate_dir(curves, d) for d in range(N)]
        self.assertEqual([length for _, length, _ in _seasonal_runs(votes)], [2])
        self.assertEqual(len(_seasonal_runs(_seasonal_seasons(curves))), 1)


class SplitTests(unittest.TestCase):
    """The Russell from Oct 28 to Dec 4: a move against the season, a week or longer, divides it in three."""

    DIP = (125, 9)

    def _curves(self, dips, first=20, dip=DIP):
        """20 years that rise by 6 % in the 25 days before and after `dip`. It falls by 2 % in `dips` of
        them and rises by half a per cent in the others; the first part rises in `first` of them and
        slips by half a per cent in the others."""
        rest = (dip[0] + dip[1], 25)
        rows, price = [], 100.0
        for i in range(20):
            order = (i * 7) % 20
            ramps = [((dip[0] - 25, 25), 6 if order < first else -0.5),
                     (dip, -2 if order < dips else 0.5), (rest, 6)]
            d, base = date(2005 + i, 1, 1), price
            while d.year == 2005 + i:
                doy = _screener_doy(d.isoformat()) or 58 * (d.month == 2)      # Feb 29 as Feb 28
                move = sum(p * min(max(doy - start, 0), days) / days for (start, days), p in ramps)
                price = base * (1 + move / 100)
                rows.append({"date": d.isoformat(), "open": price, "close": price})
                d += timedelta(days=1)
        return _seasonal_distinct_curves(rows)

    def _split(self, curves, length):
        """What the rule makes of one season over all three parts."""
        seq = [1 if 101 <= d < 101 + length else 0 for d in range(N)]
        return _seasonal_runs(_seasonal_split_seasons(seq, curves))

    def test_a_counter_move_that_came_often_divides_the_season(self):
        curves = self._curves(dips=15)
        seasons = _seasonal_seasons(curves)
        parts = [(101, 25, 1), (126, 9, -1), (135, 25, 1)]
        self.assertEqual(_seasonal_runs(seasons), parts)
        self.assertEqual(_seasonal_runs(_seasonal_strong_seasons(seasons, curves)), parts)

    def test_one_that_came_half_the_time_does_not(self):
        self.assertEqual(self._split(self._curves(dips=15), 59)[1], (126, 9, -1))
        self.assertEqual(self._split(self._curves(dips=10), 59), [(101, 59, 1)])

    def test_nor_does_one_of_less_than_a_week(self):
        self.assertEqual(self._split(self._curves(dips=15, dip=(125, 7)), 57)[1], (126, 7, -1))
        self.assertEqual(self._split(self._curves(dips=15, dip=(125, 5)), 55), [(101, 55, 1)])

    def test_nor_one_that_leaves_a_part_that_is_no_season(self):
        # The first part came in half of the years: the season would lose it.
        self.assertEqual(self._split(self._curves(dips=15, first=10), 59), [(101, 59, 1)])

    def test_curves_without_yearly_levels_are_not_judged(self):
        self.assertEqual(self._split(_curves((100, 25, 6), (125, 9, -2), (134, 25, 6)), 59), [(101, 59, 1)])


class StrengthTests(unittest.TestCase):
    """Seasons are strong or weak, and a weak one does not count in the setup score."""

    def _curves(self, right, years=20):
        """`right` of 20 years rise by 10 % over 30 days, the others fall by 1 %. The rest of the year
        stands still, so the usual share is half and 62 % of the years make a season strong."""
        order = sorted(range(years), key=lambda i: (i * 7) % years)
        moves = [10 if i in order[:right] else -1 for i in range(years)]
        return _seasonal_distinct_curves(_spring_rows(moves))

    def _split(self, curves):
        seasons = _seasonal_seasons(curves)
        strong = _seasonal_strong_seasons(seasons, curves)
        return [_seasonal_runs(s) for s in (seasons, strong, _seasonal_weak_seasons(seasons, strong, curves))]

    def test_clearly_more_often_than_usual_is_strong(self):
        seasons, strong, weak = self._split(self._curves(14))
        self.assertEqual((strong, weak), (seasons, []))
        self.assertEqual(len(seasons), 1)

    def test_barely_more_often_is_weak(self):
        seasons, strong, weak = self._split(self._curves(12))
        self.assertEqual((strong, weak), ([], seasons))
        self.assertEqual(len(seasons), 1)

    def test_a_market_too_young_for_its_own_15y_has_weak_seasons_only(self):
        # Bitcoin, spot since Sep 2014: 5Y, 10Y and max. However often the season came.
        curves = self._curves(12, years=12)
        self.assertEqual(len(curves), 3)
        seasons, strong, weak = self._split(curves)
        self.assertEqual((strong, weak), ([], seasons))
        self.assertEqual(len(seasons), 1)
        self.assertEqual(set(_seasonal_gated_sequence(curves)), {0})

    def test_its_seasons_need_the_year_rate_like_every_other(self):
        self.assertEqual(self._split(self._curves(6, years=12)), [[], [], []])

    def test_three_curves_have_to_agree_all_of_them(self):
        rise, flat = _curves((100, 30, 10), (200, 30, -10))[0], _curves((200, 30, -10))[0]
        self.assertEqual(self._split([rise, rise, rise])[0], [(101, 30, 1), (201, 30, -1)])
        for dissenter in range(3):
            curves = [flat if i == dissenter else rise for i in range(3)]
            with self.subTest(dissenter=dissenter):
                self.assertEqual(self._split(curves), [[(201, 30, -1)], [], [(201, 30, -1)]])

    def test_two_curves_have_no_seasons(self):
        curves = self._curves(9, years=9)       # ether: 5Y and max
        self.assertEqual(len(curves), 2)
        self.assertEqual(self._split(curves), [[], [], []])

    def test_the_signal_reads_the_strong_ones_only(self):
        self.assertEqual(set(_seasonal_gated_sequence(self._curves(12))), {0})
        self.assertEqual(set(_seasonal_gated_sequence(self._curves(14))), {0, 1})

    def test_a_faint_season_is_weak(self):
        # The Dow from May 24 to Jun 8: 15 of 24 years, 12 to 20 % of its curves' range.
        seasons, strong, weak = self._split(_curves((100, 30, 1.6), (200, 60, 9)))
        self.assertEqual((seasons, strong), ([(201, 60, 1)], [(201, 60, 1)]))
        self.assertEqual(weak, [(101, 30, 1)])

    def test_a_fainter_one_is_none(self):
        self.assertEqual(self._split(_curves((100, 30, 1.1), (200, 60, 9)))[2], [])

    def test_no_day_is_both(self):
        seasons, strong, weak = self._split(_curves((100, 30, 1.6), (130, 60, 9)))
        self.assertEqual(sum(days for _, days, _ in strong + weak), 90)


class SwallowedSeasonTests(unittest.TestCase):
    """Platinum rises to Dec 26, falls back within a week and rises again from Jan 3 to Jan 26, in 17
    of 21 years. On 21 days the votes of the two rises lay a week apart and were bridged, the edges
    took the higher top, and the second rise, voted on 14 days, belonged to no season."""

    FIRST, DROP = (100, 30, 12), (130, 6, -3)

    def _seasons(self, *second):
        curves = _curves(self.FIRST, self.DROP, second)
        votes = _seasonal_runs([_seasonal_aggregate_dir(curves, d) for d in range(N)])
        self.assertEqual(len(votes), 2)
        self.assertLessEqual(votes[1][0] - votes[0][0] - votes[0][1], SEASONAL_MAX_PAUSE_DAYS)
        return _seasonal_runs(_seasonal_seasons(curves))

    def test_the_second_rise_of_a_bridged_pair_is_a_season_of_its_own(self):
        self.assertEqual(self._seasons(136, 18, 4), [(101, 30, 1), (137, 18, 1)])

    def test_two_rises_that_make_one_stay_one(self):
        self.assertEqual(self._seasons(136, 22, 5), [(101, 58, 1)])


class BetweenOppositeSeasonsTests(unittest.TestCase):
    """The Dow falls from Sep 20 to Sep 30 on all four curves and rises before and after. On 21 days
    the vote needs 13 that fall, so it had no season there."""

    def _seasons(self, days):
        curves = _curves((222, 40, 4), (262, days, -2), (262 + days, 40, 4))
        self.assertNotIn(-1, [_seasonal_aggregate_dir(curves, d) for d in range(N)])
        return _seasonal_runs(_seasonal_seasons(curves))

    def test_a_fall_of_ten_days_between_two_rises_counts(self):
        for days in (10, 11, 12):
            with self.subTest(days=days):
                self.assertEqual(self._seasons(days), [(223, 40, 1), (263, days, -1),
                                                       (263 + days, 40, 1)])

    def test_a_shorter_one_is_a_jump(self):
        self.assertNotIn(-1, [v for _, _, v in self._seasons(9)])


class AgainstTheTrendTests(unittest.TestCase):
    """The S&P 500 rises all year: its yearly range is mostly that rise, and any 24 days fall in 36 %
    of the years. Measured like a currency it could not have a bearish season."""

    def test_a_fall_in_a_rising_market_is_measured_without_its_trend(self):
        for sign in (1, -1):
            with self.subTest(trend=sign):
                curves = _curves((0, 364, 8 * sign), (200, 14, -0.9 * sign))
                self.assertEqual(_seasonal_runs(_seasonal_seasons(curves)), [(201, 14, -sign)])

    def test_a_faster_rise_in_it_is_not(self):
        # The trend itself, or a little more of it, is no season.
        self.assertEqual(_seasonal_seasons(_curves((0, 364, 8))), [0] * N)
        self.assertEqual(_seasonal_seasons(_curves((0, 364, 8), (200, 14, 0.4))), [0] * N)

    def _levels(self, fell, trend):
        """26 years of `trend` a day, the first `fell` of them falling by 10 over days 50-79."""
        return {2000 + y: [100 + trend(y) * d - (10 * min(max(d - 49, 0), 30) / 30 if y < fell else 0)
                           for d in range(N)] for y in range(26)}

    def test_its_year_rate_is_held_against_the_usual_one(self):
        rising, mixed = (lambda y: 0.1), (lambda y: 0.1 if y % 2 else -0.1)
        self.assertTrue(_seasonal_is_reliable(self._levels(15, rising), 50, 30, -1))       # 58 %
        self.assertFalse(_seasonal_is_reliable(self._levels(13, rising), 50, 30, -1))      # half
        # Where falling is as usual as rising, 60 % stay 60 %.
        usual = {y: [100 + (-0.1 if y - 2000 < 15 else 0.1) * d for d in range(N)]
                 for y in range(2000, 2026)}
        self.assertFalse(_seasonal_is_reliable(usual, 50, 30, -1))
        self.assertFalse(_seasonal_is_reliable(self._levels(0, mixed), 50, 30, 1))

    def test_days_without_a_move_are_neither_usual_nor_unusual(self):
        flat = {y: [100.0] * N for y in range(2000, 2026)}
        self.assertEqual(_seasonal_usual_share(flat, 30, 1), 0.5)
        self.assertEqual(_seasonal_usual_share(flat, 30, -1), 0.5)
        self.assertEqual(_seasonal_usual_share({}, 30, 1), 0.0)


class JoinedSeasonTests(unittest.TestCase):
    """The euro rises from Nov 24 to Dec 30, in 19 of 25 years. Its curves pause for nine days of
    votes in between, so it ended on Dec 14. The second rise starts from a low before the first one's top: it is one season."""

    CURVE = _curves((100, 14, 10), (114, 3, -1), (117, 3, 2), (120, 4, -0.5), (124, 16, 5))[0]
    CONF = [1 if 104 <= d < 117 or 127 <= d < 133 else 0 for d in range(N)]
    FIRST = [1 if 101 <= d <= 120 else 0 for d in range(N)]

    def _built(self, whole, first):
        """Curves whose 20 years made the whole season in `whole` years and its first part in `first`."""
        built = [_SeasonalCurve(self.CURVE, self.CURVE) for _ in range(4)]
        built[-1].levels = {
            2000 + y: [100.0 + (0 if d < 110 else (1 if y < first else -1) if d < 130
                                else (2 if y < whole else -2)) for d in range(N)] for y in range(20)}
        return built

    def _joined(self, curves, seq=None, conf=None):
        return _seasonal_runs(_seasonal_join_seasons(seq or self.FIRST, conf or self.CONF, curves))

    def test_a_season_goes_on_while_its_curves_do(self):
        self.assertEqual(self._joined([self.CURVE] * 4), [(101, 40, 1)])
        self.assertEqual(self._joined(self._built(whole=14, first=13)), [(101, 40, 1)])
        self.assertEqual(self._joined(self._built(whole=13, first=13)), [(101, 40, 1)])

    def test_not_into_years_that_made_it_less_often(self):
        self.assertEqual(self._joined(self._built(whole=13, first=14)), [(101, 20, 1)])

    def test_not_over_a_gap_or_an_opposite_season(self):
        # The pound's Dec 14 top and Dec 22 low are two seasons.
        apart = _curves((100, 20, 10), (120, 6, -3), (126, 16, 5))[0]
        self.assertEqual(self._joined([apart] * 4), [(101, 20, 1)])
        between = [-1 if 125 <= d <= 135 else v for d, v in enumerate(self.FIRST)]
        self.assertEqual(self._joined([self.CURVE] * 4, seq=between), [(101, 20, 1), (125, 11, -1)])

    def test_two_standing_seasons_need_a_whole_as_good_as_both(self):
        both = [1 if 101 <= d <= 116 or 122 <= d <= 140 else 0 for d in range(N)]
        self.assertEqual(self._joined(self._built(whole=14, first=14), seq=both), [(101, 40, 1)])
        # Less often than the first: that one still runs to its own top, and they stay two.
        self.assertEqual(self._joined(self._built(whole=13, first=14), seq=both),
                         [(101, 20, 1), (122, 19, 1)])

    def test_quiet_weeks_do_not_end_a_season(self):
        # Gold from Dec 16 to Feb 24, 19 of 25 years: it rises too slowly to vote before and after
        # January, and only Jan 9 - Feb 1 was a season. Half the vote's move
        # carries a season on.
        curves = _curves((100, 24, 5), (124, 40, 2), (250, 60, -12))
        self.assertEqual(_seasonal_runs(_seasonal_seasons(curves)), [(101, 64, 1), (251, 60, -1)])

    def test_a_season_goes_on_after_five_quiet_days(self):
        # Gold's Jul 26 - Aug 10 and Aug 16 - Sep 3: 20 of 26 years as one, more than either.
        for gap, seasons in ((5, [(101, 41, 1)]), (6, [(101, 16, 1)])):
            curve = _curves((100, 16, 5), (116, gap, -1), (116 + gap, 20, 6))[0]
            first = [1 if 101 <= d <= 116 else 0 for d in range(N)]
            conf = [1 if 118 + gap <= d < 130 + gap else 0 for d in range(N)]
            with self.subTest(gap=gap):
                self.assertEqual(self._joined([curve] * 4, seq=first, conf=conf), seasons)

    def test_a_point_less_often_is_as_often(self):
        # Gold's whole came in 76.8 % of the years, its January in 77.1 %; one year of 25 is four.
        shares = {40: 0.768, 20: 0.771}
        with mock.patch.object(screener, "_seasonal_is_strong", return_value=True), \
                mock.patch.object(screener, "_seasonal_year_share", side_effect=lambda _l, _s, n, _v: shares[n]):
            self.assertEqual(self._joined(self._built(whole=14, first=14)), [(101, 40, 1)])
            shares[40] = 0.75
            self.assertEqual(self._joined(self._built(whole=14, first=14)), [(101, 20, 1)])

    def test_a_strong_season_is_not_joined_into_a_weak_one(self):
        with mock.patch.object(screener, "_seasonal_is_strong", side_effect=lambda _l, _s, n, _v: n == 20):
            self.assertEqual(self._joined(self._built(whole=14, first=13)), [(101, 20, 1)])
        with mock.patch.object(screener, "_seasonal_is_strong", return_value=False):
            self.assertEqual(self._joined(self._built(whole=14, first=13)), [(101, 40, 1)])

    def test_a_season_without_a_neighbour_is_not_brought_back(self):
        self.assertEqual(self._joined([self.CURVE] * 4, seq=[0] * N), [])


class FiveYearVoteTests(unittest.TestCase):
    """Three of the four curves carry a direction, and the 5Y counts least:
    its five years are already part of the other three curves."""

    UP, DOWN = _curves((100, 40, 10))[0], _curves((100, 40, -10))[0]
    FLAT = _curves((200, 40, 10))[0]                            # no move around day 120
    FAINT_UP = _curves((100, 40, 1), (200, 40, 10))[0]          # rises there, too little to vote
    FAINT_DOWN = _curves((100, 40, -1), (200, 40, 10))[0]

    def _vote(self, *curves):
        return _seasonal_aggregate_dir(list(curves), 120)

    def test_the_faint_curves_do_not_vote_themselves(self):
        for curve in (self.FLAT, self.FAINT_UP, self.FAINT_DOWN):
            self.assertEqual(_seasonal_curve_direction(curve, 120), 0)

    def test_a_dissenting_5y_does_not_block_the_three_longer_curves(self):
        self.assertEqual(self._vote(self.DOWN, self.UP, self.UP, self.UP), 1)
        self.assertEqual(self._vote(self.UP, self.DOWN, self.DOWN, self.DOWN), -1)
        self.assertEqual(self._vote(self.FLAT, self.UP, self.UP, self.UP), 1)

    def test_a_dissenting_longer_curve_blocks(self):
        self.assertEqual(self._vote(self.UP, self.DOWN, self.UP, self.UP), 0)
        self.assertEqual(self._vote(self.UP, self.UP, self.UP, self.DOWN), 0)

    def test_the_5y_is_the_third_vote_unless_the_missing_curve_votes_against(self):
        # The 2Y falls from September to November on its 5Y, 10Y and 15Y curves while Max stands
        # still.
        for i in range(1, 4):
            with self.subTest(missing=i):
                curves = [self.UP] * 4
                for undecided in (self.FAINT_UP, self.FLAT, self.FAINT_DOWN):
                    curves[i] = undecided
                    self.assertEqual(self._vote(*curves), 1)
                curves[i] = self.DOWN
                self.assertEqual(self._vote(*curves), 0)

    def test_two_longer_curves_alone_are_not_enough(self):
        self.assertEqual(self._vote(self.FAINT_UP, self.FAINT_UP, self.UP, self.UP), 0)

    def test_the_5y_curve_comes_first(self):
        curves = _seasonal_distinct_curves(_quiet_new_year_rows())
        self.assertEqual([len(c.years) for c in curves], [5, 10, 15, 20])


def _spring_rows(years, first_year=2005):
    """Daily bars of a market that stands still but for doy 100-130 of each year, when it moves by
    that year's entry in `years` (per cent)."""
    rows, price = [], 100.0
    for y, move in enumerate(years, first_year):
        d, start = date(y, 1, 1), price
        while d.year == y:
            if d.weekday() < 5:
                doy = (d - date(y, 1, 1)).days
                price = start * (1 + move / 100 * min(max(doy - 100, 0), 30) / 30)
                rows.append({"date": d.isoformat(), "open": price, "close": price})
            d += timedelta(days=1)
    return rows


class YearRateTests(unittest.TestCase):
    """A season is significant when the market made it in most years, not when its average is large:
    a few big years carry an average (coffee's 22 Jan - 22 Feb rise came in 11 of 27)."""

    def _seasons(self, wrong_every):
        years = [-1 if wrong_every(i) else 10 for i in range(20)]
        curves = _seasonal_distinct_curves(_spring_rows(years))
        self.assertEqual(len(curves), 4)
        self.assertGreater(len(_seasonal_runs(_ungated(curves))), 0)     # all four averages rise
        return years.count(10), _seasonal_runs(_seasonal_seasons(curves))

    def test_three_years_in_five_are_enough(self):
        right, seasons = self._seasons(lambda i: i % 5 in (1, 3))
        self.assertEqual(right / 20, SEASONAL_MIN_YEAR_RATE)
        self.assertEqual([v for _, _, v in seasons], [1])

    def test_one_year_less_is_not(self):
        right, seasons = self._seasons(lambda i: i % 5 in (1, 3) or i == 19)
        self.assertEqual((right, seasons), (11, []))

    def test_the_last_fifteen_years_can_carry_it_with_half_of_all_behind_them(self):
        # The bonds' February: 14 or 15 of 26 years, 9 of the last 15.
        for early, recent, seasons in ((5, 9, 1), (4, 9, 0), (6, 8, 0)):     # 14, 13, 14 of 26
            with self.subTest(early=early, recent=recent):
                years = [10] * early + [-1] * (11 - early)
                years += [10 if i % 5 in (0, 2, 4) else -1 for i in range(15)]
                if recent == 8:
                    years[-1] = -1
                curves = _seasonal_distinct_curves(_spring_rows(years, first_year=1999))
                self.assertEqual([len(c.years) for c in curves], [5, 10, 15, 26])
                self.assertEqual(len(_seasonal_runs(_seasonal_seasons(curves))), seasons)

    def test_the_recent_rate_counts_finished_seasons(self):
        levels = self._levels(*((y, 100, 110 if y >= 2015 else 90) for y in range(2000, 2021)))
        self.assertEqual(_seasonal_year_rate(levels, 50, 30, 1), (6, 21))
        self.assertEqual(_seasonal_year_rate(levels, 50, 30, 1, latest=10), (6, 10))
        levels[2020][60:] = [None] * 305                                     # still running
        self.assertEqual(_seasonal_year_rate(levels, 50, 30, 1, latest=10), (5, 10))

    def _one_day_levels(self, steady, one_day, elsewhere):
        """26 years around a season on days 50-79: `steady` rise, in `one_day` more the level is
        `elsewhere` around the season's last day and the opposite on that day; the rest fall."""
        levels = self._levels(*((2000 + i, 100, 110 if i < steady else 90) for i in range(26)))
        for year in range(2000 + steady, 2000 + steady + one_day):
            levels[year] = [100.0] * 60 + [100.0 + elsewhere] * (N - 60)
            levels[year][79] = 100.0 - elsewhere
        return levels

    def test_one_lucky_day_does_not_make_a_season(self):
        # The Nasdaq's Feb 16 - Mar 10 fell in 16 of 26 years, a day longer or shorter in 14 or 15;
        # the S&P 500 turned a day later and had 14.
        levels = self._one_day_levels(14, 2, elsewhere=-5)
        self.assertEqual(_seasonal_year_rate(levels, 50, 30, 1), (16, 26))
        self.assertFalse(_seasonal_is_reliable(levels, 50, 30, 1))

    def test_one_unlucky_day_does_not_cost_one(self):
        levels = self._one_day_levels(15, 3, elsewhere=5)
        self.assertEqual(_seasonal_year_rate(levels, 50, 30, 1), (15, 26))
        self.assertTrue(_seasonal_is_reliable(levels, 50, 30, 1))

    def test_a_season_finished_in_the_running_year_counts(self):
        # The curves average full years only; the running year's season is over all the same.
        years = [-1 if i % 5 in (1, 3) else 10 for i in range(20)]           # 12 of 20
        for move, seasons in ((10, 1), (-1, 0)):                             # 13 / 12 of 21
            with self.subTest(move=move):
                rows = [r for r in _spring_rows(years + [move]) if r["date"] < "2025-08-01"]
                curves = _seasonal_distinct_curves(rows)
                self.assertEqual(curves[-1].years[-1], 2024)
                self.assertEqual(len(_seasonal_runs(_seasonal_seasons(curves))), seasons)

    def test_a_running_year_with_a_hole_does_not_count(self):
        years = [-1 if i % 5 in (1, 3) else 10 for i in range(20)] + [-1]
        rows = [r for r in _spring_rows(years)
                if r["date"] < "2025-03-01" or "2025-04-01" < r["date"] < "2025-08-01"]
        curves = _seasonal_distinct_curves(rows)
        self.assertEqual(sorted(curves[-1].levels), curves[-1].years)
        self.assertEqual(len(_seasonal_runs(_seasonal_seasons(curves))), 1)

    def _levels(self, *spans):
        """{year: 365 levels} from (year, first level, last level) with a straight line between."""
        return {y: [a + (b - a) * i / 364 for i in range(N)] for y, a, b in spans}

    def test_a_season_is_measured_from_its_low_to_its_top(self):
        levels = self._levels((2020, 100, 200), (2021, 200, 100), (2022, 100, 100))
        self.assertEqual(_seasonal_year_rate(levels, 50, 30, 1), (1, 3))
        self.assertEqual(_seasonal_year_rate(levels, 50, 30, -1), (1, 3))

    def test_a_season_over_the_year_end_needs_both_years(self):
        levels = self._levels((2018, 1, 2), (2020, 100, 200), (2021, 210, 300), (2022, 200, 100))
        # 2020/21 rises on, 2021/22 falls; 2018/19 and 2022/23 have no second half.
        self.assertEqual(_seasonal_year_rate(levels, 350, 30, 1), (1, 2))
        self.assertEqual(_seasonal_year_rate(levels, 0, 30, 1), (1, 2))      # its low is Dec 31

    def test_a_season_still_running_is_not_counted(self):
        rows = [("2021-12-31", 90.0), ("2022-01-04", 100.0), ("2022-03-01", 110.0),
                ("2022-12-30", 120.0), ("2023-01-03", 130.0), ("2023-02-10", 140.0)]
        levels = _seasonal_year_levels(rows, [2022, 2023])
        self.assertEqual(sorted(levels), [2022, 2023])
        self.assertEqual(levels[2022][:4], [90.0, 90.0, 90.0, 100.0])       # last bar carried on
        self.assertEqual(levels[2022][364], 120.0)
        self.assertEqual(levels[2023][40], 140.0)                           # Feb 10, the last bar
        self.assertIsNone(levels[2023][41])
        self.assertEqual(_seasonal_year_rate(levels, 31, 30, 1), (1, 1))    # Jan 31 to Mar 2

    def test_the_built_max_curve_carries_the_levels_of_its_own_years(self):
        curves = _seasonal_distinct_curves(_quiet_new_year_rows())
        self.assertEqual(sorted(curves[-1].levels), curves[-1].years)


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
        self.assertNotIn(-1, _seasonal_seasons(self.curves))


if __name__ == "__main__":
    unittest.main()

"""Screener + seasonal/COT/structure signal computation.

Split out of commodity_dashboard.py — see CLAUDE.md "Architecture".
"""

import bisect
import os
import csv
import contextlib
import io
import json
import re
import urllib.request
import urllib.parse
from datetime import date, datetime, time, timedelta
from dateutil.relativedelta import relativedelta

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

try:
    import yfinance as yf
except ImportError:
    yf = None  # The script warns and still generates HTML with placeholders

try:
    from curl_cffi import requests as curl_requests
except ImportError:
    curl_requests = None

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

# ---- cross-module dependencies (from the lower layers) ----
from market_config import CONTRACT_SPECS
from series_utils import _coerce_iso_date
from calendar_utils import compute_expiry
from local_first_merge import _slug

__all__ = [
    'SCORE_SIGNALS',
    'SEASONAL_BRIEF_MIN_SHARE',
    'SEASONAL_SIGNAL_CURVES',
    'SEASONAL_SPLIT_ABOVE_USUAL',
    'SEASONAL_MIN_CURVES',
    'SEASONAL_WEAK_VOTE_SHARE',
    'SEASONAL_WEAK_MIN_SHARE',
    'SEASONAL_JOIN_TOLERANCE',
    'SEASONAL_JOIN_GAP_DAYS',
    'SEASONAL_EDGE_TOLERANCE_DAYS',
    'SEASONAL_FLAT_SHARE',
    'SEASONAL_HALF_WINDOW_DAYS',
    'SEASONAL_BRIEF_HALF_WINDOW_DAYS',
    'SEASONAL_MAX_GAP_DAYS',
    'SEASONAL_MAX_PAUSE_DAYS',
    'SEASONAL_MAX_WINDOW',
    'SEASONAL_MIN_BRIEF_DAYS',
    'SEASONAL_MIN_BRIEF_VOTES',
    'SEASONAL_MIN_MOVE_DAYS',
    'SEASONAL_MIN_RUN_DAYS',
    'SEASONAL_MIN_CONSISTENCY',
    '_seasonal_majority',
    'SEASONAL_MIN_SEASON_DAYS',
    'SEASONAL_MIN_VOTED_DAYS',
    'SEASONAL_MIN_YEAR_RATE',
    'SEASONAL_RATE_ABOVE_USUAL',
    'SEASONAL_RECENT_YEARS',
    'SEASONAL_ROLL_MAX_OFFSET',
    'SEASONAL_ROLL_MIN_ANCHORS',
    'SEASONAL_ROLL_MIN_GAP_RATIO',
    'SEASONAL_WINDOWS',
    'SEASONAL_WINDOW_DAYS',
    'SPREAD_SIGNAL_MAX_LAG_DAYS',
    '_cot_net',
    '_screener_cot_hedge_signal',
    '_screener_doy',
    '_screener_seasonal_event',
    '_screener_seasonal_signal',
    '_screener_structure_signal',
    '_SeasonalCurve',
    '_seasonal_add_brief_seasons',
    '_seasonal_aggregate_dir',
    '_seasonal_bridge_pauses',
    '_seasonal_confirmed_votes',
    '_seasonal_curve_direction',
    '_seasonal_days_string',
    '_seasonal_direction_at',
    '_seasonal_distinct_curves',
    '_seasonal_drop_short_seasons',
    '_seasonal_drop_unreliable_seasons',
    '_seasonal_edged_seasons',
    '_seasonal_gated_sequence',
    '_seasonal_seasons',
    '_seasonal_split_seasons',
    '_seasonal_strong_seasons',
    '_seasonal_is_strong',
    '_seasonal_votes',
    '_seasonal_faint_votes',
    '_seasonal_weak_seasons',
    '_seasonal_fill_seasons',
    '_seasonal_is_distinct',
    '_seasonal_is_reliable',
    '_seasonal_join_seasons',
    '_seasonal_min_move',
    '_seasonal_scale',
    '_seasonal_usual_share',
    '_seasonal_path',
    '_seasonal_runs',
    '_seasonal_season_edges',
    '_seasonal_signal_at',
    '_seasonal_weak_today',
    '_seasonal_smear',
    '_seasonal_window_curve',
    '_seasonal_year_levels',
    '_seasonal_year_rate',
    '_seasonal_year_share',
    '_signal_dir',
    '_three_three_seasonal_at',
    '_three_three_seasonal_sequence',
    'build_screener_summary',
    'build_three_three_log',
    'build_three_three_periods',
    'mark_seasonal_roll_days',
    'merge_three_three_periods',
    'seasonal_curves_by_market',
    'seasonal_runway',
    'screener_score',
]



# ─────────────────────────────────────────────────────────────────────
#  SCREENER SIGNALS  (lean per-market summary -> ff_data/screener.json)
#  Three signals, summed into `score` (-3 … +3) by screener_score(). The plain COT
#  sign was dropped on 2026-08-29 (a constant in structurally-hedged markets).
#  Each is computed to match the on-chart logic; cot_hedge matches the chart's 6M range:
#   - seasonal:  a strong season (_seasonal_gated_sequence): three of the four 5/10/15Y+max curves share a direction, the 5Y counting least (_seasonal_aggregate_dir), each curve judged on the 21 days centred on the day (the slope the Seasonals tab draws there), a pause of up to SEASONAL_MAX_PAUSE_DAYS inside a season bridged, and only inside a season lasting SEASONAL_MIN_SEASON_DAYS that the market made in SEASONAL_MIN_YEAR_RATE of its years, from the curves' low to their top, and clearly more often than it goes that way in any other weeks; else neutral (a weak season is `seasonal_weak`, drawn and not scored)
#   - cot_hedge: latest net vs midpoint of the trailing 6M window     [COT Hedging Program]
#   - structure: front contract > next contract = premium (backwardation) — read off the
#                same calendar_spread_series the chart pane draws (volume-led front),
#                with the nearest priced contract pair as fallback
# ─────────────────────────────────────────────────────────────────────
def _screener_doy(dstr):
    """Day-of-year ignoring Feb 29 (mirrors the frontend dayOfYearNoLeap)."""
    try:
        m, d = int(dstr[5:7]), int(dstr[8:10])
    except (TypeError, ValueError, IndexError):
        return None
    if m == 2 and d == 29:
        return None
    return (date(2021, m, d) - date(2021, 1, 1)).days


def _cot_net(row):
    net = row.get("cot_net")
    return row.get("comm_net") if net is None else net


# The seasonal lookback windows: three fixed look-backs (5/10/15Y) plus a 'max' curve
# built from the full available history. The screener seasonal signal applies a 3-of-4
# confirmation rule across the resulting distinct curves (quality > quantity), in which the
# 5Y counts least; see _seasonal_aggregate_dir. The old (5,10,20,40) set masked the seasons of markets with
# ~20-30y of history: the 40Y window capped at available data and ended up near-identical
# to the 20Y curve (e.g. copper's ~27y produced twin 20Y/25Y curves, both flat right where
# its 5/10/15Y curves were clearly bearish). Spacing the look-backs 5/10/15 and making the
# fourth curve the genuine maximum keeps the four curves independent. This mirrors the
# Seasonals tab chart, which draws the same 5/10/15/Max curves.
SEASONAL_WINDOWS = (5, 10, 15)
SEASONAL_MAX_WINDOW = 100   # 'max' curve: large enough to use every available year

# Each curve's direction on a day is judged on the SEASONAL_HALF_WINDOW_DAYS either side of it
# (_seasonal_direction_at): the slope the Seasonals tab draws through that day. Until 2026-11-19
# it was judged on the 21 days AHEAD of the day, which ran every season half a window early at
# both ends: on while the curves were still falling into the low, off ten days before the top.
# Coffee read neutral on Nov 19 in the middle of its November rise, all four curves climbing for
# another nine days; measured board-wide, 464 days sat just past a season's end with three or
# more curves still going its way, and 187 days in a season's first week had them going against
# it. Centred: 198 and 24.
#
# The direction is then gated in steps (see _seasonal_gated_sequence):
#
# (1) Flicker filter — SEASONAL_MIN_RUN_DAYS. The raw 3-of-4 day-of-year vote can
#     briefly flicker directional for a day or two before the genuine run begins, then
#     drop back to neutral. A raw run shorter than SEASONAL_MIN_RUN_DAYS is treated as
#     noise and dropped, so such a flicker can never become the onset (no "Vorlauf").
#     (A noise filter on raw runs only; how long a season must last is step 4.)
#
# (2) Pause bridge — SEASONAL_MAX_PAUSE_DAYS. Two runs of the same direction with no more
#     than this many neutral days between them are one season, pause included: one of the
#     curves dips for a few days and the 3-of-4 vote lapses while the others carry on. The
#     Nasdaq rises from mid-May to mid-July with its 15Y curve dipping around Jun 10; split
#     there, each half fell just under the share gate and the whole season vanished. A turn
#     (an opposite run) is never bridged.
#
# (3) Trailing-window smear — SEASONAL_WINDOW_DAYS. The surviving (confirmed) direction
#     is carried FORWARD over this many days: a market still reads directional for a few
#     days after its confirmed run goes neutral. Backward-looking window, so it only ever
#     EXTENDS a run's tail (keeps a season "active now OR just rolled off within the last
#     few days") and never pulls an onset earlier. With the centred judgement the run ends
#     a few days short of the top, and the smear carries it there.
#
# (4) Season gate — SEASONAL_MIN_VOTED_DAYS. Only lasting, distinct seasons count,
#     of one to two weeks or longer (since 2026-09-12). A season is one run of the smeared sequence. One
#     that lasts less is removed with the votes that seed it, as if they had never been cast. A season
#     that passes stays exactly as it was, except where a removed opposite season had been cancelling
#     its first or last days. The two weeks themselves are measured in step 5, between the edges: a
#     21-day window sees a season of 14 or 15 days on fewer days than it lasts. Until 2026-12-25 the 14
#     were asked of the vote as well, and the 30Y's fall of Feb 2-16 went with 11. Then 11 were asked,
#     which kept WTI's season from running on to Jan 26; since step 8 it does, on purpose, and 10 let in
#     the S&P 500's rise of May 24 - Jun 8 (16 of 26 years, 12 of the last 15). Until the same day a
#     season also had to move a fifth of its curves' yearly range (a quarter until 2026-12-06). That was
#     dropped; step 6 says what a distinct season is instead.
#
# (5) Season edges — SEASONAL_EDGE_PACE. Steps 1-4 say WHICH seasons there are; this one says
#     from when to when: from the day after the curves' low to the day of their top, read off
#     the curves the Seasonals tab draws: platinum Dec 9 - Dec 26 and the Australian dollar
#     Dec 19 - Jan 12, where the vote said Dec 2 - Jan 1 and Dec 23 - Jan 10. A 21-day window cannot
#     place a turn to the day: it answers late to a low, and a steep rise keeps it positive past the
#     top. An edge moves at most SEASONAL_HALF_WINDOW_DAYS, which is as far as the vote can see. Days at
#     either end on which the curves make less than SEASONAL_EDGE_PACE of the season's average daily
#     move are not part of it: platinum stood hardly higher on Dec 8 than on Nov 27, and then made its
#     whole rise in 18 days. They do belong to it when three of the four curves make that pace on them,
#     the vote's own majority: the average is then slow only because one curve still runs the other way,
#     and one curve does not hold a season back. WTI's low is Dec 9 (5Y, 10Y and Max had turned by Dec
#     10), and its 15Y curve, falling on to Dec 18, had moved the start to Dec 19. A season shorter than
#     SEASONAL_MIN_SEASON_DAYS between its edges does not count. Leaving slow days out only places an
#     edge, it does not cost a season: the pound rises from its low on Nov 22 to Dec 3 and goes sideways
#     to its top on Dec 14, and the 11 days left of that were dropped. From SEASONAL_MIN_MOVE_DAYS of
#     move on, the slow days come back on the side that takes fewer of them. A move of fewer days is a
#     jump. They come back until all but SEASONAL_FLAT_SHARE of the move is made, not to the very last
#     extreme: copper falls from Jul 30 to Aug 9 and goes flat, a hair lower on Aug 19. Ending there it
#     had 15 of 26 years and was dropped, by Aug 14 it has 19. Any share from 0.02 to 0.05 ends it on
#     Aug 17; at 0.08 the pound's season above moves.
#
# (6) Year rate — SEASONAL_MIN_YEAR_RATE. A season is significant when the market made it in most
#     years: from its low to its top, prices went its way in at least this share of the years the
#     max curve averages, and in the running year once the season is over. An average says
#     nothing about that, a few big years carry it: coffee's 22 Jan - 22 Feb rise passed the old range
#     gate and had come in 11 of 27 years, the pound's fall of June in 9 of 26. Why 0.60: a random
#     window of a season's length, taken in the direction its own curves point, is already right in 56 %
#     of the years (median). At 0.65 WTI's year-end rise goes (16 of 25), at 0.80 nine seasons are left
#     on the whole board. The last SEASONAL_RECENT_YEARS finished seasons can carry one alone, at the
#     same rate, while more than half of all years went its way too. The bonds' fall of early February
#     came in 14 or 15 of 26 years and in 9 of the last 15, the 2Y's from September to November in 13 of
#     25 and 10 of 15: three of the four curves are made of those years. It is the softer half of the
#     rule: 55 % of random windows on which three curves agree pass both halves, 39 % the first alone.
#     Board-wide on that day's data: 93 seasons -> 133. The rate is averaged over edges up to
#     SEASONAL_EDGE_TOLERANCE_DAYS earlier and later (_seasonal_year_share), because one day decided it:
#     from Feb 16 the S&P 500 and the Nasdaq both fell in 16 of 26 years to Mar 10 and in 14 and 15 to
#     Mar 11. The Nasdaq's curves turn on the 10th and it had a season, the S&P's on the 11th and it had
#     none. Averaged, they and the Dow stand at 57 to 59 % and none has one. Taking the best of the
#     neighbouring days instead lets 77 % of the random windows pass, the average 48 %. With step 7: 158
#     seasons -> 142. Against the trend of its market a season needs less than 60 %, as long as it is
#     more than half: SEASONAL_RATE_ABOVE_USUAL above how often the market goes that way in any window
#     as long. The S&P 500 falls over 24 days in 37 % of the years and from Feb 16 to Mar 11 in 57 %,
#     more often than in 99 % of all such windows; 60 % asked of it what no fall can give. A move
#     against the trend is also measured without it, in the vote and in step 7 (_seasonal_scale). Only
#     against: taking the trend out both ways cost gold's January, 23 of 26 years. 160 seasons -> 179.
#
# (7) Brief seasons — SEASONAL_BRIEF_MIN_SHARE. The vote asks three curves to move enough on the
#     same day, and curves that rise a few days apart meet that on a handful of days: the pound
#     rises from Apr 8 to Apr 29 on all four, in 19 of 26 years, and showed three days of votes.
#     A season step 4 takes out for that is judged as a whole instead: from
#     its low to its top three curves have to move by this share of their range (the 5Y counting
#     least, as in the vote), at the year rate of step 6. It only fills days no other season holds. With
#     step 5's slow days: 133 seasons -> 158. On the same terms a season may be as short as
#     SEASONAL_MIN_BRIEF_DAYS: the euro falls from Apr 30 to May 12 by 26 to 39 % of its curves' range,
#     in 17 of 26 years. Of random windows of 7 to 13 days on which three curves agree, 2 % pass. 143
#     seasons -> 155. Two days of votes are enough to look at one (SEASONAL_MIN_BRIEF_VOTES), and its
#     year rate is every season's, the recent years included: the euro falls from Feb 5 to Feb 26 in 17
#     of 26 years and showed two days of votes, Brent rises from Aug 17 to Aug 29 in 17 of 18. One day
#     is too few: a stray vote then displaces the pound's April. 155 -> 160. They are looked for a
#     second time with the vote on 17 days (SEASONAL_BRIEF_HALF_WINDOW_DAYS). A day needs 62 % of its
#     window to go one way, which is 13 days of 21, so a shorter move between two opposite ones never
#     got a vote: the Dow falls from Sep 20 to Sep 30 on all four curves. Of 17 days ten are enough,
#     SEASONAL_MIN_MOVE_DAYS. The Dow votes on the same six days with 6, 7 or 8 either side; 8 lets in
#     the least beside it, 179 -> 187 (7: 194). Instead of the 21 days it cost the pound's April and the
#     euro's February. The second look takes seasons of any length, not only the ones step 4 or 5 took
#     out: platinum rises to Dec 26, falls back within a week and rises again from Jan 3 to Jan 26, in 17
#     of 21 years. On 21 days the two votes lay seven days apart, step 2 bridged them, step 5 took the
#     higher top, and the second rise was in no season at all. On 17 days they stand apart.
#
# (8) Joined seasons. The bridge of step 3 counts days between votes and stops at a week, however the
#     curves move meanwhile. Where the next votes' low lies before the top of the season standing,
#     nothing separates the two, and the season runs on to the later top, provided the market made
#     the whole at least as often as every part it takes in: the euro from Nov 24 to Dec 30 in 19 of
#     25 years against 18 to Dec 14, WTI from Dec 10 to Jan 26 in 19 against 16 to Jan 14. A longer
#     bridge instead (9 days for the euro) cost WTI's August and cocoa's spring. A season is carried on
#     by votes of half the usual move too (SEASONAL_WEAK_VOTE_SHARE): gold rises from Dec 16 to Feb 24
#     in 19 of 25 years, by 7 % on average, but before and after January too slowly to vote, and only
#     Jan 9 - Feb 1 was a season. "As often" is within SEASONAL_JOIN_TOLERANCE, a quarter of one year:
#     that whole came in 76.8 % and its January in 77.1 %. At 0.03 the euro runs on to Jan 12. Up to
#     SEASONAL_JOIN_GAP_DAYS of days no season holds may lie between: gold's Jul 26 - Aug 10 and Aug 16
#     - Sep 3 are 20 of 26 years as one, more than either. Tried last, so a season that may not join the
#     next one still runs to its own top. A strong season (9) is never joined into a weak one. 187
#     seasons -> 185.
#
# (9) Strong and weak. Only the
#     strong ones are the signal: the market makes them SEASONAL_RATE_ABOVE_USUAL more often than it
#     goes that way over any window as long (_seasonal_is_strong), 111 of the 185. The others are
#     drawn hatched and count for nothing: the S&P 500 rises from Mar 12 to Apr 28 in 21 of 26 years,
#     but over any seven weeks in 65 % of them. Beside them stand those too faint for the vote, half
#     its move and SEASONAL_WEAK_MIN_SHARE of the range on three curves, at the same year rate: the
#     Dow's rise of May 24 - Jun 8. Twenty seasons lie within a point of the line, so the turn of
#     the year will move some of them across it.
#     A market too young for a 15Y curve of its own (bitcoin: spot since Sep 2014, so 5Y, 10Y and max)
#     has weak seasons only, however often they came: a dozen years carry no signal. The same rules
#     find them, and "three curves" then means all it has (_seasonal_majority). Two curves have none.
#
# (10) Counter-moves. A season may hold a move against itself that is one of its own: the Russell rises
#     from Oct 28 to Dec 4, but on all four curves falls from Nov 12 to Nov 20.
#     One of a week or more divides the season when it
#     came SEASONAL_SPLIT_ABOVE_USUAL more often than the market goes that way in any such window (55 %
#     of 39 years against 44 %) and what is left on either side holds as a season itself. Each part is
#     then judged on its own: Nov 21 - Dec 4 rose in 33 of 39 years and is strong, which the whole
#     never was. The line is 10 and not the 12 points of a strong season to take in that one case, and
#     of 143 seasons with such a move on the board it divides no other.
SEASONAL_SPLIT_ABOVE_USUAL = 0.10 # what a move against a season needs to divide it
SEASONAL_SIGNAL_CURVES = 4  # distinct curves a season needs to be strong, i.e. a signal
SEASONAL_MIN_CURVES = 3     # and to be a (weak) season at all
SEASONAL_MIN_CONSISTENCY = 0.62  # of a window's days have to go the way it moves
SEASONAL_MIN_RUN_DAYS = 3   # a raw run must hold >= this many days to count as real (flicker filter)
SEASONAL_WINDOW_DAYS = 3
SEASONAL_MIN_SEASON_DAYS = 14
SEASONAL_MIN_BRIEF_DAYS = 7      # a distinct season may be this short (_seasonal_add_brief_seasons)
SEASONAL_MIN_BRIEF_VOTES = 2     # raw votes in a row that point at one: its size speaks for it, not their number
SEASONAL_MIN_MOVE_DAYS = 10      # a season trimmed to this many days gets its slow ones back; a shorter move is a jump
SEASONAL_FLAT_SHARE = 0.03       # of a season's move: slow days beyond all but this much of it do not come back
SEASONAL_MIN_VOTED_DAYS = 10     # what the vote has to show of a season of SEASONAL_MIN_SEASON_DAYS
SEASONAL_MIN_YEAR_RATE = 0.60    # share of the years in which the market has to have made a season
SEASONAL_RATE_ABOVE_USUAL = 0.12 # or this much above how often the market goes that way in any window; a strong season always
SEASONAL_BRIEF_MIN_SHARE = 0.20  # of their yearly range, on three curves: what a briefly voted season has to move
SEASONAL_WEAK_VOTE_SHARE = 0.5   # of the vote's move: enough to point at a weak season, and to carry one on
SEASONAL_JOIN_GAP_DAYS = 5       # quiet days between two seasons that may still be one
SEASONAL_JOIN_TOLERANCE = 0.01   # a joined season came as often as its parts within this share; one year of 25 is 0.04
SEASONAL_WEAK_MIN_SHARE = 0.12   # of their yearly range, on three curves: what a weak season has to move
SEASONAL_EDGE_TOLERANCE_DAYS = 2 # the year rate is averaged over edges up to this many days earlier and later
SEASONAL_RECENT_YEARS = 15       # the years that can carry a season alone, with half of all behind them
SEASONAL_HALF_WINDOW_DAYS = 10   # a day is judged on the 21 days centred on it (_seasonal_direction_at)
SEASONAL_BRIEF_HALF_WINDOW_DAYS = 8 # and on 17 days, for a brief season between two opposite ones
SEASONAL_MAX_PAUSE_DAYS = 7      # neutral days between two same-direction runs that still make one season
SEASONAL_EDGE_PACE = 0.30        # days slower than this share of the season's average pace are not its first or last

# A year with a hole longer than this between two of its bars is left out of every seasonal curve:
# the hole is flat-filled, so it draws a season that never traded (platinum 2006-2007 carry 63-day
# holes). 21 days is the line _series_health draws for "gappy"; no exchange closure comes near it.
SEASONAL_MAX_GAP_DAYS = 21

# Contract-roll gaps — see mark_seasonal_roll_days. The roll bar is searched within
# SEASONAL_ROLL_MAX_OFFSET sessions of the first bar after each scheduled expiry and trusted only
# where its mean overnight gap is SEASONAL_ROLL_MIN_GAP_RATIO times the market's normal one.
# Measured 2026-09-11 over the stored histories: lean hogs 10.4x, corn 9.2x, sugar 8.6x on the first
# bar after expiry; the Treasuries and the ICE softs one session earlier; gold, silver, copper,
# cotton, bitcoin and ether show no roll gap at all (<= 1.8x) and stay unmarked.
SEASONAL_ROLL_MAX_OFFSET = 5
SEASONAL_ROLL_MIN_GAP_RATIO = 2.0
SEASONAL_ROLL_MIN_ANCHORS = 8       # expiries the calibration needs before it trusts a mean gap

# The structure signal reads the calendar spread only while it keeps pace with the price
# history: at most this many days between the last spread point and the market's latest
# bar. Wide enough for a holiday weekend plus a missed refresh, narrow enough that a
# series which stopped (trimmed by the trailing-contiguity pass) hands over to the
# nearest-contract fallback instead of freezing a stale reading.
SPREAD_SIGNAL_MAX_LAG_DAYS = 7


def _max_gap_days(rows):
    """Largest calendar-day distance between two consecutive (date, value) rows."""
    days = [date.fromisoformat(d[:10]) for d, _ in rows]
    return max(((b - a).days for a, b in zip(days, days[1:])), default=0)


class _SeasonalCurve(list):
    """A smoothed 365-day seasonal curve that also carries the unsmoothed one it was built from
    (`drawn`): the line the Seasonals tab draws. The vote reads the smoothed levels, the season
    edges (_seasonal_season_edges) the drawn ones, whose lows and tops the smoothing would move.
    `years` are the years it averages; the max curve also carries the market's `levels` in them and
    in the running year (_seasonal_year_levels), which the year rate is counted on."""

    def __init__(self, smoothed, drawn, years=()):
        super().__init__(smoothed)
        self.drawn = drawn
        self.years = list(years)
        self.levels = None


def _seasonal_window_curve(rows, years, latest_full):
    """Smoothed 365-day seasonal curve (each year indexed to 100 at its start, then
    averaged across the last `years` years) -> (curve, years_used), or None if too thin.
    `rows` must be the cleaned, ascending (date, value) list — the roll-adjusted level
    _seasonal_distinct_curves builds. A year with a hole of more than SEASONAL_MAX_GAP_DAYS
    is not a seasonal year."""
    start = latest_full - years + 1
    by_year = {}
    for d, c in rows:
        y = int(d[:4])
        if y < start or y > latest_full:
            continue
        by_year.setdefault(y, []).append((d, c))
    paths, used = [], []
    for y in sorted(by_year):
        yr = sorted(by_year[y])
        if len(yr) < 120 or int(yr[0][0][5:7]) > 3:
            continue
        if _max_gap_days(yr) > SEASONAL_MAX_GAP_DAYS:
            continue
        first = yr[0][1]
        if not first:
            continue
        vals = [None] * 365
        cursor, lastv = 0, 100.0
        for d, c in yr:
            idx = _screener_doy(d)
            if idx is None or idx < 0 or idx > 364:
                continue
            while cursor <= idx and cursor < 365:
                vals[cursor] = lastv
                cursor += 1
            lastv = c / first * 100
            vals[idx] = lastv
            cursor = max(cursor, idx + 1)
        while cursor < 365:
            vals[cursor] = lastv
            cursor += 1
        paths.append(vals)
        used.append(y)
    if not paths:
        return None

    def avg(i):
        vs = [p[i] for p in paths if p[i] is not None]
        return sum(vs) / len(vs) if vs else None

    raw_curve = [avg(i) for i in range(365)]
    if any(v is None for v in raw_curve):
        return None

    # Smoothed across the ends of the year without wrapping into the other end: past Dec 31 the
    # curve continues from where December ends (January plus the year's drift). Wrapped, the first
    # and last three days averaged January's 100 with December's level, which put a hook into both
    # ends of every trending curve (cocoa's 5Y: 166 on Dec 28, 138 on Dec 31, 129 on Jan 1).
    drift = raw_curve[-1] - raw_curve[0]

    def at(i):
        years, day = divmod(i, 365)
        return raw_curve[day] + years * drift

    def smooth(i, radius=3):
        return sum(at(i + off) for off in range(-radius, radius + 1)) / (2 * radius + 1)

    return _SeasonalCurve([smooth(i) for i in range(365)], raw_curve, used), len(paths)


def _seasonal_path(curve, start, days):
    """The curve's levels on day indices start .. start + days, read across Dec 31 as the next
    year continuing from where this one ends rather than jumping back to January's 100. The
    year's drift is taken off the curve's own ends, carried on at December's last slope. Read
    wrapped, a forward window over the year end compared December with January and voted the
    year's whole drift as a December season: 73 points "down" in 21 days on cocoa's 5Y curve,
    with all four curves agreeing. A negative `start` reads back into last year's December the
    same way (floor division), which the centred window needs in early January."""
    n = len(curve)
    carry = 2 * curve[-1] - curve[-2] - curve[0]
    return [curve[i % n] + (i // n) * carry for i in range(start, start + days + 1)]


def _seasonal_scale(curve, direction):
    """What a move of `direction` on this curve is measured against: its yearly range, and for a move
    against the curve's own trend the range that is left without that trend, if smaller. The S&P
    500's range is two thirds trend; a fall of 10 % of it is a third of everything else it does."""
    full = max(curve) - min(curve)
    trend = curve[-1] - curve[0]
    if trend * direction >= 0:
        return full
    step = trend / (len(curve) - 1)
    flat = [level - step * day for day, level in enumerate(curve)]
    return min(full, max(flat) - min(flat))


def _seasonal_min_move(curve):
    """The move a window must make on this curve to count, {+1: rising, -1: falling}: a share of what
    such a move is measured against (_seasonal_scale), with a cap. None for a curve that does not
    move at all. There is no floor in points: one
    of 0.35 asked up to 70 % of their range of the 2Y note's curves, which could hardly ever vote,
    where a commodity's need 12 % at most."""
    if max(curve) <= min(curve):
        return None
    return {v: min(1.15, _seasonal_scale(curve, v) * 0.12) for v in (1, -1)}


def _seasonal_curve_direction(curve, cur):
    """+1 / -1 if a significant seasonal trend is genuinely UNDERWAY at day-of-year
    `cur`, else 0: the move over the window centred on `cur`
    [cur - SEASONAL_HALF_WINDOW_DAYS, cur + SEASONAL_HALF_WINDOW_DAYS] is both large enough
    and consistent. That is the slope the Seasonals tab draws through the day. Not the
    window AHEAD of it: that one ran half a window early at both ends -- on while the curve
    was still falling into its low, off ten days before its top (see the SEASONAL_* comment).
    Move is scaled to the curve's own yearly range (_seasonal_min_move).
    A window over the year end reads on across Dec 31 in either direction (_seasonal_path)."""
    return _seasonal_direction_at(curve, cur, _seasonal_min_move(curve))


def _seasonal_direction_at(curve, cur, min_move, half=SEASONAL_HALF_WINDOW_DAYS):
    """_seasonal_curve_direction with the curve's _seasonal_min_move already taken: the vote
    over a whole year reads it once per curve, not once per day (a 365-element max and min
    each time, ~60 % of the vote's cost)."""
    if min_move is None:
        return 0
    path = _seasonal_path(curve, cur - half, 2 * half)
    move = path[-1] - path[0]
    direction = 1 if move > 0 else -1
    if not move or abs(move) < min_move[direction]:
        return 0
    deltas = [b - a for a, b in zip(path, path[1:])]
    consistency = sum(1 for d in deltas if d * direction > 0) / len(deltas)
    if consistency < SEASONAL_MIN_CONSISTENCY:
        return 0
    return direction


def _positive_float(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def _roll_adjusted_levels(rows):
    """(date, close, open, roll) rows -> (date, level) rows. The level is the close times a factor
    that changes only on a marked roll bar, where it takes the overnight gap back out: that bar then
    moves by close / open, the session's own move (flat when it has no usable open). Unmarked history
    keeps its raw closes exactly. Non-positive closes are skipped — nothing can chain through them."""
    out, factor, prev_close = [], 1.0, None
    for d, close, open_, roll in rows:
        if close <= 0:
            continue
        if roll and prev_close is not None:
            o = _positive_float(open_)
            factor *= prev_close / o if o else prev_close / close
        prev_close = close
        out.append((d, close * factor))
    return out


def _overnight_gaps(rows):
    """|open / previous close - 1| per bar; None for the first bar and any unusable print."""
    gaps = [None]
    for prev, row in zip(rows, rows[1:]):
        o, pc = _positive_float(row.get("open")), _positive_float(prev.get("close"))
        gaps.append(abs(o / pc - 1) if o and pc else None)
    return gaps


def _seasonal_roll_anchors(key, cfg, dates):
    """Index of the first bar after each scheduled expiry of the market's contract chain. An expiry
    followed by a hole (next bar more than a week later) is not a roll the series can show."""
    rule = CONTRACT_SPECS.get(key, {}).get("expiry_rule")
    months = sorted(set((cfg or {}).get("contract_months") or []))
    if not rule or not months or not dates:
        return []
    out = set()
    for year in range(int(dates[0][:4]), int(dates[-1][:4]) + 2):
        for month in months:
            expiry = compute_expiry(rule, year, month)
            if expiry is None:
                continue
            i = bisect.bisect_right(dates, expiry.isoformat())
            if 0 < i < len(dates) and (date.fromisoformat(dates[i]) - expiry).days <= 7:
                out.add(i)
    return sorted(out)


def _seasonal_roll_offset(gaps, anchors):
    """(offset, ratio): the session around the scheduled expiry whose mean overnight gap stands out
    most against the series' own mean gap. None when too few expiries can be measured."""
    usable = [g for g in gaps if g is not None]
    if len(anchors) < SEASONAL_ROLL_MIN_ANCHORS or not usable:
        return None
    base = sum(usable) / len(usable)
    if base <= 0:
        return None
    best = None
    for k in range(-SEASONAL_ROLL_MAX_OFFSET, SEASONAL_ROLL_MAX_OFFSET + 1):
        at = [gaps[i + k] for i in anchors if 0 < i + k < len(gaps) and gaps[i + k] is not None]
        if len(at) < SEASONAL_ROLL_MIN_ANCHORS:
            continue
        ratio = sum(at) / len(at) / base
        if best is None or ratio > best[1]:
            best = (k, ratio)
    return best


def mark_seasonal_roll_days(key, cfg, rows):
    """A seasonal history with `roll: True` on every bar where the native `=F` switched contract.

    The contract calendar repeats every year, so the spread between the expiring and the next
    contract lands on the same day-of-year every year, and a seasonal average reads that jump as a
    season. The bar is found per market from its own data: of the sessions within
    SEASONAL_ROLL_MAX_OFFSET of the first bar after each scheduled expiry, the one whose mean
    overnight gap (open vs previous close) stands out most against the series' mean gap — trusted
    only at SEASONAL_ROLL_MIN_GAP_RATIO or more, so a market without a clear roll gap stays
    unmarked. One offset per market, deliberately: calibrating per era caught a convention drift in
    three markets but picked noise offsets in a dozen thin blocks. The curves then take the
    overnight gap out of every marked bar (_roll_adjusted_levels).

    Copies: the input rows are never modified — the seasonal history can be the very list the price
    history is — and a mark left by an earlier refresh is dropped before marking again."""
    out = [{k: v for k, v in r.items() if k != "roll"} if "roll" in r else r for r in (rows or [])]
    dates = [str(r.get("date"))[:10] for r in out]
    if any(a > b for a, b in zip(dates, dates[1:])):
        return out                  # the anchors need ascending dates, which the generator writes
    anchors = _seasonal_roll_anchors(key, cfg, dates)
    found = _seasonal_roll_offset(_overnight_gaps(out), anchors)
    if found is None or found[1] < SEASONAL_ROLL_MIN_GAP_RATIO:
        return out
    for i in anchors:
        j = i + found[0]
        if 0 < j < len(out):
            out[j] = dict(out[j], roll=True)
    return out


def _seasonal_distinct_curves(seasonal_history):
    """Cleaned seasonal history -> list of the distinct 5/10/15Y + max-history curves, in that
    order (the vote knows the 5Y by its place).
    Curves drawing on the same number of years are collapsed to one (a short-history
    market's 15Y and max curves are identical), so a short-history market contributes
    fewer than four. Returns None when there is no usable history; a list shorter than
    four means too little history for a signal: three curves make weak seasons at most
    (SEASONAL_MIN_CURVES).

    Built on the roll-adjusted level, not the raw close: on a bar mark_seasonal_roll_days
    marked, the overnight gap is the spread between two contracts and is taken out. History
    without marks is the raw close path, exactly as before."""
    rows = [(str(r["date"])[:10], float(r["close"]), r.get("open"), bool(r.get("roll")))
            for r in (seasonal_history or [])
            if r and r.get("date") and r.get("close") is not None]
    if not rows:
        return None
    rows.sort(key=lambda row: row[0])
    # Drop isolated reverting spikes (same filter as the seasonal chart).
    cleaned = []
    for i, row in enumerate(rows):
        c = row[1]
        prev = rows[i - 1] if i > 0 else None
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        if prev and nxt and prev[1] and nxt[1]:
            lo = c < 0.5 * prev[1] and c < 0.5 * nxt[1]
            hi = c > 2 * prev[1] and c > 2 * nxt[1]
            if lo or hi:
                continue
        cleaned.append(row)
    rows = _roll_adjusted_levels(cleaned)
    if not rows:
        return None

    last = rows[-1][0]
    last_year = int(last[:4])
    last_md = int(last[5:7]) * 100 + int(last[8:10])
    latest_full = last_year if last_md >= 1215 else last_year - 1

    distinct = {}                       # years_used -> curve
    for w in (*SEASONAL_WINDOWS, SEASONAL_MAX_WINDOW):
        built = _seasonal_window_curve(rows, w, latest_full)
        if built is not None:
            curve, years_used = built
            distinct[years_used] = curve
    curves = list(distinct.values())
    if len(curves) >= SEASONAL_MIN_CURVES:
        # The years the max curve averages, and the running one: a season that is over in it counts.
        running = [row for row in rows if int(row[0][:4]) == latest_full + 1]
        whole = running and _max_gap_days(running) <= SEASONAL_MAX_GAP_DAYS
        curves[-1].levels = _seasonal_year_levels(
            rows, curves[-1].years + ([latest_full + 1] if whole else []))
    return curves


def _seasonal_year_levels(rows, years):
    """{year: 365 levels}: where the market stood on each day-of-year slot of the given years, off
    the (date, level) rows the curves are built on. A day without a bar carries the last one's
    level, over the turn of the year too; None before the first bar and after the last, so a
    season still running in the latest year has no end there and is not counted."""
    wanted, out = set(years), {}
    level, year, slots, cursor = None, None, None, 0
    for d, value in rows:
        y = int(d[:4])
        if y != year:
            if slots is not None:
                slots[cursor:] = [level] * (365 - cursor)
            year, slots, cursor = y, [None] * 365, 0
            if y in wanted:
                out[y] = slots
        idx = _screener_doy(d)
        if idx is not None:                      # Feb 29 has no slot of its own
            slots[cursor:idx] = [level] * (idx - cursor)
            slots[idx] = value
            cursor = idx + 1
        level = value
    return out


def _seasonal_aggregate_dir(curves, doy, moves=None, half=SEASONAL_HALF_WINDOW_DAYS):
    """The vote of the four curves (5Y, 10Y, 15Y, max) at one day-of-year -> +1 / -1 / 0. Three of
    them have to share a direction, and the 5Y counts least: its years are
    in the other three as well, and one of them moves it by a fifth.
      - 10Y, 15Y and max agree: that is the direction, whatever the 5Y does.
      - Two of them and the 5Y agree: the third longer curve may be undecided, but blocks when it
        votes the other way.
    `moves` are the curves' _seasonal_min_move when the caller already has them, `half` the days
    either side of `doy` they are judged on."""
    moves = moves or [_seasonal_min_move(c) for c in curves]
    return _seasonal_majority([_seasonal_direction_at(c, doy, m, half) for c, m in zip(curves, moves)])


def _seasonal_majority(votes):
    """_seasonal_aggregate_dir's rule on one day's four votes. Of three (a market without a 15Y curve
    of its own) all have to agree."""
    five, *longer = votes
    for v in (1, -1):
        agree = longer.count(v)
        if agree == 3:
            return v
        if agree == 2 and five == v:
            return 0 if -v in longer else v
    return 0


def _seasonal_votes(curves, moves, half=SEASONAL_HALF_WINDOW_DAYS):
    """_seasonal_aggregate_dir of every day of the year. Each curve's rising and falling days are
    summed up once, not counted again in every day's window."""
    n = len(curves[0])
    votes = []
    for curve, least in zip(curves, moves):
        if least is None:
            votes.append([0] * n)
            continue
        path = _seasonal_path(curve, -half, n + 2 * half)
        rose, fell = [0], [0]
        for a, b in zip(path, path[1:]):
            rose.append(rose[-1] + (b - a > 0))
            fell.append(fell[-1] + (a - b > 0))
        days = 2 * half
        row = []
        for d in range(n):
            move = path[d + days] - path[d]
            v = 1 if move > 0 else -1
            count = rose if v == 1 else fell
            row.append(v if move and abs(move) >= least[v]
                       and (count[d + days] - count[d]) / days >= SEASONAL_MIN_CONSISTENCY else 0)
        votes.append(row)
    return [_seasonal_majority(day) for day in zip(*votes)]


def _seasonal_faint_votes(curves, half=SEASONAL_HALF_WINDOW_DAYS):
    """The confirmed votes with SEASONAL_WEAK_VOTE_SHARE of the move a vote needs."""
    moves = [m and {v: move * SEASONAL_WEAK_VOTE_SHARE for v, move in m.items()}
             for m in map(_seasonal_min_move, curves)]
    return _seasonal_bridge_pauses(_seasonal_confirmed_votes(
        _seasonal_votes(curves, moves, half), SEASONAL_MIN_BRIEF_VOTES))


def _seasonal_runs(seq):
    """(start, length, value) of every run of identical nonzero values in a day-of-year
    sequence, measured around the year wrap (a December/January season is one run)."""
    n = len(seq)
    if all(v == 0 for v in seq):
        return []
    start = next((i for i in range(n) if seq[i] == 0), 0)   # a neutral day, so no run is split
    runs, k = [], 0
    while k < n:
        v = seq[(start + k) % n]
        if v == 0:
            k += 1
            continue
        length = 1
        while k + length < n and seq[(start + k + length) % n] == v:
            length += 1
        runs.append(((start + k) % n, length, v))
        k += length
    return runs


def _seasonal_confirmed_votes(raw, min_run=SEASONAL_MIN_RUN_DAYS):
    """Flicker filter: zero out any circular run of identical nonzero votes shorter than
    `min_run` days. The raw 3-of-4 vote can flicker directional for a day or two right
    before the genuine seasonal run begins; those short runs are noise and must not seed
    an onset (that brief flicker is the "Vorlauf" we remove). Runs are measured around
    the year wrap (a December/January season counts as one run). Returns a new list."""
    n = len(raw)
    conf = list(raw)
    for start, length, _ in _seasonal_runs(raw):
        if length < min_run:
            for off in range(length):
                conf[(start + off) % n] = 0
    return conf


def _seasonal_bridge_pauses(conf):
    """Pause bridge: two runs of the same direction with at most SEASONAL_MAX_PAUSE_DAYS neutral
    days between them become one run, the pause filled with their direction. A run next to an
    opposite one is never joined to it. Measured around the year wrap, like _seasonal_runs.
    Returns a new list."""
    n = len(conf)
    out = list(conf)
    runs = _seasonal_runs(conf)
    if len(runs) < 2:
        return out
    for (start, length, v), (nxt, _, nv) in zip(runs, runs[1:] + runs[:1]):
        gap = (nxt - (start + length)) % n
        if v == nv and 0 < gap <= SEASONAL_MAX_PAUSE_DAYS:
            for off in range(gap):
                out[(start + length + off) % n] = v
    return out


def _seasonal_smear(conf):
    """Trailing-window smear: day d reads a direction when some day of
    [d - SEASONAL_WINDOW_DAYS, d] voted it and none voted the other way."""
    n = len(conf)
    out = [0] * n
    for d in range(n):
        seg = [conf[(d - off) % n] for off in range(SEASONAL_WINDOW_DAYS + 1)]
        bull = seg.count(1)
        bear = seg.count(-1)
        if bull and not bear:
            out[d] = 1
        elif bear and not bull:
            out[d] = -1
    return out


def _seasonal_drop_short_seasons(conf):
    """Season gate: the confirmed votes with every season taken out that shows on less than
    SEASONAL_MIN_VOTED_DAYS. A season is one run of the smeared sequence. It goes together with
    the votes in its trailing window that seed it, so smearing again leaves no stub, and an
    opposite season it had been cancelling gets those days back. Returns a new list."""
    n = len(conf)
    kept = list(conf)
    for start, length, v in _seasonal_runs(_seasonal_smear(conf)):
        if length >= SEASONAL_MIN_VOTED_DAYS:
            continue
        for off in range(-SEASONAL_WINDOW_DAYS, length):
            if kept[(start + off) % n] == v:
                kept[(start + off) % n] = 0
    return kept


def _seasonal_edged_seasons(seq, curves, shortest=SEASONAL_MIN_SEASON_DAYS):
    """Season edges: (first day, days, direction, days voted) of every run of the gated sequence laid from the day after its curves' low to
    the day of their top (from the top to the low for a bearish one). Read off the drawn curves,
    each on its own yearly range, averaged. The low is searched up to the middle of the run and
    the top from there on, each at most SEASONAL_HALF_WINDOW_DAYS outside it and never past the
    middle of the neighbouring season. A day belongs to the season only if the move gains by it:
    at least SEASONAL_EDGE_PACE of the average daily move between the plain low and top, so a
    curve creeping along before its rise does not open the season. The slow days stay when three
    of the four curves make that pace on them: a single curve still running the other way does
    not move an edge. A season the slow days would leave with less than SEASONAL_MIN_SEASON_DAYS
    gets them back on the side that takes fewer, when the move itself makes SEASONAL_MIN_MOVE_DAYS,
    up to the first day that has made all but SEASONAL_FLAT_SHARE of the move.
    One that cannot make it keeps all of them. What is then shorter than `shortest` is dropped."""
    n = len(seq)
    seasons = []
    drawn = [getattr(c, "drawn", c) for c in curves]
    ranges = [max(c) - min(c) for c in drawn]
    runs = _seasonal_runs(seq)
    for i, (start, length, v) in enumerate(runs):
        before = after = SEASONAL_HALF_WINDOW_DAYS
        if len(runs) > 1:
            prev_start, prev_length, _ = runs[i - 1]
            next_start, next_length, _ = runs[(i + 1) % len(runs)]
            before = min(before, (start - (prev_start + prev_length // 2)) % n)
            after = min(after, (next_start + next_length // 2 - (start + length - 1)) % n)
        first = start - before
        paths = [[v * level / rng for level in _seasonal_path(c, first, before + length - 1 + after)]
                 for c, rng in zip(drawn, ranges) if rng > 0]
        level = [sum(day) / len(paths) for day in zip(*paths)]
        mid = before + length // 2

        def turns(pace):
            low = min(range(mid + 1), key=lambda d: (level[d] - pace * d, -d))       # the last low
            top = max(range(mid, len(level)), key=lambda d: (level[d] - pace * d, -d))   # the first top
            return low, top

        plain_low, plain_top = turns(0.0)
        pace = SEASONAL_EDGE_PACE * (level[plain_top] - level[plain_low]) / max(1, plain_top - plain_low)

        def most_move(a, b):
            return b > a and sum(p[b] - p[a] >= pace * (b - a) for p in paths) >= 3

        low, top = turns(pace)
        if most_move(plain_low, low):
            low = plain_low
        if most_move(top, plain_top):
            top = plain_top
        core = low, top
        if SEASONAL_MIN_MOVE_DAYS <= top - low < SEASONAL_MIN_SEASON_DAYS:
            # Leaving out slow days must not cost the season: the shortest span that lasts.
            spans = [(low, plain_top), (plain_low, top), (plain_low, plain_top)]
            low, top = min((s for s in spans if s[1] - s[0] >= SEASONAL_MIN_SEASON_DAYS),
                           key=lambda s: s[1] - s[0], default=(low, top))
            # Nor do flat ones come back for a hair's breadth at their far end.
            flat = SEASONAL_FLAT_SHARE * (level[top] - level[low])
            if top != core[1]:
                top = min(d for d in range(low + SEASONAL_MIN_SEASON_DAYS, top + 1)
                          if level[d] >= level[top] - flat)
            if low != core[0]:
                low = max(d for d in range(low, top - SEASONAL_MIN_SEASON_DAYS + 1)
                          if level[d] <= level[low] + flat)
        if max(top - low, plain_top - plain_low) < SEASONAL_MIN_SEASON_DAYS:
            low, top = plain_low, plain_top
        if top - low < shortest:
            continue
        seasons.append(((first + low + 1) % n, top - low, v, length))
    return seasons


def _seasonal_season_edges(seq, curves):
    """The gated sequence with every season on its edges (_seasonal_edged_seasons). A new list."""
    n = len(seq)
    out = [0] * n
    for start, length, v, _ in _seasonal_edged_seasons(seq, curves):
        for off in range(length):
            out[(start + off) % n] = v
    return out


def _seasonal_year_rate(levels, start, length, direction, latest=None):
    """(years the market made the season in, years counted): from the level on the day before its
    first (the low) to the one on its last (the top), in every year of _seasonal_year_levels that
    holds both, or in the `latest` of them. A season over the year end begins in one year and ends
    in the next."""
    went = counted = 0
    low_year, low_day = divmod(start - 1, 365)
    top_year, top_day = divmod(start + length - 1, 365)
    for year in sorted(levels, reverse=True):
        low, top = levels.get(year + low_year), levels.get(year + top_year)
        if not low or not top:
            continue
        low, top = low[low_day], top[top_day]
        if low is None or top is None:
            continue
        counted += 1
        went += (top - low) * direction > 0
        if counted == latest:
            break
    return went, counted


def _seasonal_year_share(levels, start, length, direction, latest=None):
    """The share of the years that made the season, over all its placements with either edge up to
    SEASONAL_EDGE_TOLERANCE_DAYS earlier or later: no single day decides it. 0.0 without a year."""
    went = counted = 0
    shifts = range(-SEASONAL_EDGE_TOLERANCE_DAYS, SEASONAL_EDGE_TOLERANCE_DAYS + 1)
    for first in shifts:
        for last in shifts:
            made, of = _seasonal_year_rate(levels, start + first, length + last - first,
                                           direction, latest)
            went += made
            counted += of
    return went / counted if counted else 0.0


def _seasonal_usual_share(levels, length, direction):
    """How often the market goes `direction` over this many days whatever the season: the share over
    windows that start every week of the calendar. One that ends where it began counts half."""
    went = counted = 0
    for start in range(0, 365, 7):
        made, of = _seasonal_year_rate(levels, start, length, direction)
        against, _ = _seasonal_year_rate(levels, start, length, -direction)
        went += (made + of - against) / 2
        counted += of
    return went / counted if counted else 0.0


def _seasonal_is_reliable(levels, start, length, direction):
    """The market made this season in SEASONAL_MIN_YEAR_RATE of its years (_seasonal_year_share). With
    more than half of them, it is enough that the last SEASONAL_RECENT_YEARS made it at that rate,
    or that all did SEASONAL_RATE_ABOVE_USUAL more often than the market goes that way anyway."""
    share = _seasonal_year_share(levels, start, length, direction)
    if share >= SEASONAL_MIN_YEAR_RATE:
        return True
    if share <= 0.5:
        return False
    recent = _seasonal_year_share(levels, start, length, direction, latest=SEASONAL_RECENT_YEARS)
    return (recent >= SEASONAL_MIN_YEAR_RATE
            or share >= _seasonal_usual_share(levels, length, direction) + SEASONAL_RATE_ABOVE_USUAL)


def _seasonal_drop_unreliable_seasons(seq, curves):
    """Year rate: the sequence without the seasons the market did not make in enough of its years
    (_seasonal_is_reliable). Curves that carry no yearly levels (not built by
    _seasonal_distinct_curves) are not judged. Returns a new list."""
    n = len(seq)
    out = list(seq)
    levels = getattr(curves[-1], "levels", None)
    if levels is None:
        return out
    for start, length, v in _seasonal_runs(seq):
        if not _seasonal_is_reliable(levels, start, length, v):
            for off in range(length):
                out[(start + off) % n] = 0
    return out


def _seasonal_is_distinct(curves, start, length, direction, least=SEASONAL_BRIEF_MIN_SHARE):
    """Three curves move by `least` of their yearly range (_seasonal_scale) over the
    whole season, as the Seasonals tab draws them. The 5Y counts least, as in the vote: it cannot block the three
    longer ones, and it is the third only when the missing one does not move as far the other way."""
    shares = []
    for curve in (getattr(c, "drawn", c) for c in curves):
        scale = _seasonal_scale(curve, direction)
        path = _seasonal_path(curve, start - 1, length)
        shares.append((path[-1] - path[0]) * direction / scale if scale > 0 else 0.0)
    five, longer = shares[0], shares[1:]
    agree = sum(share >= least for share in longer)
    return agree == 3 or (agree == 2 and five >= least and min(longer) > -least)


def _seasonal_fill_seasons(seq, seasons, curves, least=SEASONAL_BRIEF_MIN_SHARE):
    """`seq` with those of `seasons` (_seasonal_edged_seasons) that are distinct (_seasonal_is_distinct),
    pass the year rate (_seasonal_is_reliable), and lie on days no other season holds, the ones of
    SEASONAL_MIN_SEASON_DAYS first. Returns a new list."""
    n = len(seq)
    out = list(seq)
    levels = getattr(curves[-1], "levels", None)
    for start, length, v, _ in sorted(seasons, key=lambda s: s[1] < SEASONAL_MIN_SEASON_DAYS):
        days = [(start + off) % n for off in range(length)]
        if any(out[d] for d in days) or not _seasonal_is_distinct(curves, start, length, v, least):
            continue
        if levels is not None and not _seasonal_is_reliable(levels, start, length, v):
            continue
        for d in days:
            out[d] = v
    return out


def _seasonal_add_brief_seasons(seq, conf, curves):
    """Brief seasons: `seq` with the seasons of the confirmed votes `conf` from SEASONAL_MIN_BRIEF_DAYS
    on that are not in it yet, where they hold as a whole (_seasonal_fill_seasons): shown on less than
    SEASONAL_MIN_VOTED_DAYS, shorter than SEASONAL_MIN_SEASON_DAYS, or bridged into a neighbour whose
    edges left them out. Returns a new list."""
    return _seasonal_fill_seasons(
        seq, _seasonal_edged_seasons(_seasonal_smear(conf), curves, SEASONAL_MIN_BRIEF_DAYS), curves)


def _seasonal_join_seasons(seq, conf, curves):
    """Joined seasons: `seq` with every season carried on over the votes of its direction whose own
    season (_seasonal_edged_seasons) overlaps it or begins within SEASONAL_JOIN_GAP_DAYS of it, when the whole moves further than each
    season it takes in, came at least as often (_seasonal_year_share, SEASONAL_JOIN_TOLERANCE) and is
    strong if one of them is, and no opposite season lies between. Votes that touch no season
    add none. Returns a new list."""
    n = len(seq)
    out = list(seq)
    levels = getattr(curves[-1], "levels", None)
    drawn = [c for c in (getattr(c, "drawn", c) for c in curves) if max(c) > min(c)]
    voted = _seasonal_edged_seasons(_seasonal_smear(conf), curves, SEASONAL_MIN_BRIEF_DAYS)

    def span(start, length, v, gap):
        """The seasons of `out` this one overlaps or follows within `gap` days, and the first day
        and days of them all."""
        parts, rest, grown = [], [r for r in _seasonal_runs(out) if r[2] == v], True
        while grown:
            grown = False
            for part in list(rest):
                after, ahead = (part[0] - start) % n, (start - part[0]) % n
                if after <= length + gap:
                    length = max(length, after + part[1])
                elif ahead <= part[1] + gap:
                    start, length = part[0], max(part[1], ahead + length)
                else:
                    continue
                parts.append(part)
                rest.remove(part)
                grown = True
        return parts, start, length

    def move(start, length, v):
        paths = ((_seasonal_path(c, start - 1, length), max(c) - min(c)) for c in drawn)
        return sum(v * (path[-1] - path[0]) / rng for path, rng in paths)

    # Without a gap first: a season that may not join the next one still runs to its own top.
    gaps = [0, SEASONAL_JOIN_GAP_DAYS]
    while gaps:
        joined = False
        for start, length, v, _ in voted:
            parts, first, days = span(start, length, v, gaps[0])
            if not parts or days >= n or any(part[1] >= days for part in parts):
                continue
            if any(out[(first + off) % n] == -v for off in range(days)):
                continue
            if any(move(*part) >= move(first, days, v) for part in parts):
                continue
            if levels is not None:
                share = _seasonal_year_share(levels, first, days, v) + SEASONAL_JOIN_TOLERANCE
                if any(_seasonal_year_share(levels, *part) > share for part in parts):
                    continue
                if (not _seasonal_is_strong(levels, first, days, v)
                        and any(_seasonal_is_strong(levels, *part) for part in parts)):
                    continue
            for off in range(days):
                out[(first + off) % n] = v
            joined = True
        if not joined:
            gaps.pop(0)
    return out


def _seasonal_split_seasons(seq, curves):
    """Divided seasons: `seq` with every season cut in three by the largest move against it inside,
    off the drawn curves, if that lasts SEASONAL_MIN_BRIEF_DAYS, is distinct (SEASONAL_WEAK_MIN_SHARE)
    and came in more than half of the years and SEASONAL_SPLIT_ABOVE_USUAL more often than usual, and
    if both parts left hold too: as long, as distinct, at the year rate. Curves that carry no yearly
    levels are not judged. Returns a new list."""
    n = len(seq)
    out = list(seq)
    levels = getattr(curves[-1], "levels", None)
    if levels is None:
        return out
    drawn = [c for c in (getattr(c, "drawn", c) for c in curves) if max(c) > min(c)]
    least = SEASONAL_MIN_BRIEF_DAYS

    def holds(start, length, v):
        return (length >= least and _seasonal_is_reliable(levels, start, length, v)
                and _seasonal_is_distinct(curves, start, length, v, SEASONAL_WEAK_MIN_SHARE))

    for start, length, v in _seasonal_runs(seq):
        paths = [[v * level / (max(c) - min(c)) for level in _seasonal_path(c, start - 1, length)]
                 for c in drawn]
        level = [sum(day) for day in zip(*paths)]
        # From day `top` of the path to day `low`, with room for a part on either side.
        spans = [(level[top] - level[low], top, low) for top in range(least, length - 2 * least + 1)
                 for low in range(top + least, length - least + 1)]
        if not spans:
            continue
        drop, top, low = max(spans, key=lambda s: (s[0], -s[1], -s[2]))
        first, days = (start + top) % n, low - top
        if drop <= 0 or not _seasonal_is_distinct(curves, first, days, -v, SEASONAL_WEAK_MIN_SHARE):
            continue
        share = _seasonal_year_share(levels, first, days, -v)
        if share <= 0.5 or share < _seasonal_usual_share(levels, days, -v) + SEASONAL_SPLIT_ABOVE_USUAL:
            continue
        if holds(start, top, v) and holds((start + low) % n, length - low, v):
            for off in range(days):
                out[(first + off) % n] = -v
    return out


def _seasonal_seasons(curves):
    """365-day direction sequence (+1 / -1 / 0) of every season that holds, strong or not
    (_seasonal_strong_seasons). Each curve votes on the window centred on the day, the 5Y counting least
    (_seasonal_aggregate_dir), then nine steps (see the SEASONAL_* comment above):
      1. Flicker filter -- raw 3-of-4 runs shorter than SEASONAL_MIN_RUN_DAYS are dropped,
         so a one/two-day pre-run flicker never becomes the onset (no Vorlauf).
      2. Pause bridge -- two runs of one direction at most SEASONAL_MAX_PAUSE_DAYS apart are
         one season, so a curve dipping for a few days does not split it.
      3. Trailing smear -- the surviving (confirmed) direction is carried forward over a
         [d - SEASONAL_WINDOW_DAYS, d] window, so a season active now OR just rolled off
         within the last few days still counts. The window is backward-looking, so it only
         extends a confirmed run's tail and never pulls an onset earlier.
      4. Season gate -- a season the vote shows on less than SEASONAL_MIN_VOTED_DAYS does not
         count at all.
      5. Season edges -- what is left runs from the day after its curves' low to the day of
         their top, as the Seasonals tab draws them, and lasts SEASONAL_MIN_SEASON_DAYS.
      6. Year rate -- a season the market did not make in SEASONAL_MIN_YEAR_RATE of its years, or
         of the last SEASONAL_RECENT_YEARS, is not significant and does not count.
      7. Brief seasons -- one that step 4 took out, that lasts a week but not two, or that step 2
         bridged into a neighbour and step 5 left out, comes back when it is distinct as a whole.
         Looked for again on SEASONAL_BRIEF_HALF_WINDOW_DAYS.
      8. Joined seasons -- a season runs on over later votes whose low lies before its own top,
         first over the votes of step 2, then over those that half the move is enough for.
      9. Counter-moves -- a move against a season that is one of its own divides it in three.
    All-zero when there are fewer than SEASONAL_MIN_CURVES distinct curves."""
    n = 365
    if not curves or len(curves) < SEASONAL_MIN_CURVES:
        return [0] * n
    moves = [_seasonal_min_move(c) for c in curves]
    raw = _seasonal_votes(curves, moves)
    conf = _seasonal_bridge_pauses(_seasonal_confirmed_votes(raw))
    edged = _seasonal_season_edges(_seasonal_smear(_seasonal_drop_short_seasons(conf)), curves)
    seasons = _seasonal_drop_unreliable_seasons(edged, curves)
    for votes in (raw, _seasonal_votes(curves, moves, SEASONAL_BRIEF_HALF_WINDOW_DAYS)):
        brief = _seasonal_bridge_pauses(_seasonal_confirmed_votes(votes, SEASONAL_MIN_BRIEF_VOTES))
        seasons = _seasonal_add_brief_seasons(seasons, brief, curves)
    seasons = _seasonal_join_seasons(seasons, conf, curves)
    seasons = _seasonal_join_seasons(seasons, _seasonal_faint_votes(curves), curves)
    return _seasonal_split_seasons(seasons, curves)


def _seasonal_is_strong(levels, start, length, direction):
    """The market makes this season SEASONAL_RATE_ABOVE_USUAL more often than it goes that way over any
    window as long."""
    return (_seasonal_year_share(levels, start, length, direction)
            >= _seasonal_usual_share(levels, length, direction) + SEASONAL_RATE_ABOVE_USUAL)


def _seasonal_strong_seasons(seasons, curves):
    """The strong ones of `seasons` (_seasonal_seasons, _seasonal_is_strong): none on fewer than
    SEASONAL_SIGNAL_CURVES. Curves that carry no yearly levels are not judged. Returns a new list."""
    n = len(seasons)
    if not curves or len(curves) < SEASONAL_SIGNAL_CURVES:
        return [0] * n
    out = list(seasons)
    levels = getattr(curves[-1], "levels", None)
    if levels is None:
        return out
    for start, length, v in _seasonal_runs(seasons):
        if not _seasonal_is_strong(levels, start, length, v):
            for off in range(length):
                out[(start + off) % n] = 0
    return out


def _seasonal_weak_seasons(seasons, strong, curves):
    """The weak seasons, which are drawn and count for no signal: those of `seasons` that are not
    `strong`, and on the days left those that move too little for the vote. For them
    SEASONAL_WEAK_VOTE_SHARE of the vote's move is enough to be looked at, and SEASONAL_WEAK_MIN_SHARE
    of the range to be distinct; the year rate is every season's. Returns a new list."""
    n = len(seasons)
    if not curves or len(curves) < SEASONAL_MIN_CURVES:
        return [0] * n
    held = list(seasons)
    for half in (SEASONAL_HALF_WINDOW_DAYS, SEASONAL_BRIEF_HALF_WINDOW_DAYS):
        faint = _seasonal_smear(_seasonal_faint_votes(curves, half))
        held = _seasonal_fill_seasons(held, _seasonal_edged_seasons(
            faint, curves, SEASONAL_MIN_BRIEF_DAYS), curves, SEASONAL_WEAK_MIN_SHARE)
    return [0 if s else v for v, s in zip(held, strong)]


def _seasonal_gated_sequence(curves):
    """365-day direction sequence (+1 / -1 / 0) of the strong seasons -- the canonical seasonal
    direction by day-of-year, shared by the screener signal, the Weekly-Outlook event and the 3/3
    period log. A weak season is neutral here."""
    return _seasonal_strong_seasons(_seasonal_seasons(curves), curves)


def _seasonal_signal_at(curves, doy, seq=None):
    """Gated seasonal direction at a day-of-year -> 'bullish' / 'bearish' / 'neutral'.
    Needs four distinct curves (else neutral); reads the trailing-window 3-of-4 sequence.
    `seq` is that sequence when the caller already built it."""
    if not curves or len(curves) < SEASONAL_SIGNAL_CURVES:
        return "neutral"
    v = (seq or _seasonal_gated_sequence(curves))[doy % 365]
    return "bullish" if v == 1 else "bearish" if v == -1 else "neutral"


def _seasonal_days_string(seq):
    """A sequence as one character per day-of-year slot: '+' bullish, '-' bearish, '0' neutral (365
    chars). Written into screener.json as `seasonal_days` (strong) and `seasonal_days_weak`, which the
    Seasonals tab's timeline projects onto real dates -- the page draws the windows the badge reads and
    never re-derives a season itself."""
    return "".join("+" if v == 1 else "-" if v == -1 else "0" for v in seq)


def _screener_seasonal_signal(seasonal_history, curves=None, seq=None):
    """Tightened seasonal filter (quality > quantity). Builds the distinct 5/10/15Y + max
    seasonal curves and reads their gated sequence (_seasonal_gated_sequence): three of the four
    curves share a direction on the window centred on the day, the 5Y counting least; that
    direction holds for a sustained run, a pause of up to SEASONAL_MAX_PAUSE_DAYS not ending it;
    the season lasts SEASONAL_MIN_SEASON_DAYS; and the market made it in SEASONAL_MIN_YEAR_RATE
    of its years. Fewer than four independent curves -> neutral. Returns
    'bullish' / 'bearish' / 'neutral', or None when there is no usable history.

    `curves` may be passed pre-built (by build_screener_summary) to avoid rebuilding the
    distinct curves twice per market (signal + event), and `seq` their gated sequence."""
    if curves is None:
        curves = _seasonal_distinct_curves(seasonal_history)
    if not curves:
        return None
    cur = _screener_doy(date.today().isoformat())
    if cur is None:
        cur = 58
    return _seasonal_signal_at(curves, cur, seq=seq)


def _seasonal_weak_today(weak):
    """'bullish' / 'bearish' while a weak season runs today, else None."""
    today = _screener_doy(date.today().isoformat())
    v = weak[58 if today is None else today] if weak else 0      # Feb 29 reads Feb 28's slot
    return "bullish" if v == 1 else "bearish" if v == -1 else None


def _screener_seasonal_event(seasonal_history, today=None, curves=None, seq=None):
    """Next seasonal change for the Weekly Outlook — when the gated seasonal signal next
    flips. Returns ``{"type": "onset"|"offset", "date": ISO, "direction": "bullish"|"bearish"}``
    or ``None`` when there is no usable seasonal signal (fewer than four distinct curves).

    - ``onset``  — neutral today, turns directional on ``date`` (``direction`` = the new
      direction). This is "when does the seasonal switch on".
    - ``offset`` — directional today (``direction``), stops being that direction on
      ``date`` (the seasonal runway end).

    Uses the SAME deterministic 365-day gated day-of-year sequence as the live seasonal
    signal, scanned forward up to a year. The frontend turns ``date`` into a relative
    "in N days / next week" against the viewer's own today, so the projection stays
    correct even if the data is a day stale.

    `curves` may be passed pre-built (by build_screener_summary) to avoid rebuilding the
    distinct curves twice per market (signal + event), and `seq` their gated sequence.
    """
    if curves is None:
        curves = _seasonal_distinct_curves(seasonal_history)
    if not curves or len(curves) < SEASONAL_SIGNAL_CURVES:
        return None
    seq = seq or _seasonal_gated_sequence(curves)
    today = today or date.today()
    cur_doy = _screener_doy(today.isoformat())
    if cur_doy is None:
        cur_doy = 58
    cur = seq[cur_doy % 365]
    for d in range(1, 366):
        fut = today + timedelta(days=d)
        fdoy = _screener_doy(fut.isoformat())
        if fdoy is None:                         # Feb 29 -> reuse the prior day's slot
            fdoy = _screener_doy((fut - timedelta(days=1)).isoformat()) or 0
        nxt = seq[fdoy % 365]
        if nxt != cur:
            if cur == 0:                         # neutral -> directional (onset)
                return {"type": "onset", "date": fut.isoformat(),
                        "direction": "bullish" if nxt == 1 else "bearish"}
            return {"type": "offset", "date": fut.isoformat(),   # current run ends
                    "direction": "bullish" if cur == 1 else "bearish"}
    return None


# The three signals the setup score is built from. Deliberately three, not four:
# the plain COT signal (sign of the net position) was dropped on 2026-08-29 because
# it is a per-market constant wherever hedgers are structurally one-sided -- 13 of 39
# markets never flipped it in 273 weeks, so it could only block one direction and gift
# the other. `cot_hedge` measures the same net against its own trailing range instead.
SCORE_SIGNALS = ("seasonal", "cot_hedge", "structure")


def _signal_dir(value):
    """Map a screener signal to a direction: +1 / -1 / 0.
    seasonal/cot_hedge speak bullish/bearish/neutral; structure speaks premium/discount.
    Anything else -- neutral, None, an unknown string -- is 0."""
    if value in ("bullish", "premium"):
        return 1
    if value in ("bearish", "discount"):
        return -1
    return 0


def screener_score(signals):
    """Signed alignment score over SCORE_SIGNALS (-3 … +3).

    This ONE number answers every consumer question, which is why no companion
    `alignment`/`aligned_count` field exists:
      abs(score) == 3  -> full 3/3 setup      sign -> direction
      abs(score) == 2  -> near miss: exactly two aligned + one neutral
    The near-miss property holds only because there are three signals: an opposing
    vote can never produce abs(score) > 1. A fourth signal would break it.
    """
    return sum(_signal_dir(signals.get(k)) for k in SCORE_SIGNALS)


def _screener_cot_hedge_signal(cot_series, days=182):
    # 6-month positioning window (was 12m/365d). A backtest sweep of the full-score
    # rule showed a smooth plateau of better risk/return across ~120-240 days, with
    # 12 months on the weak end; 6 months sits in the sweet spot and matches the
    # standard 6-month hedger program, so the hedger point reacts to current rather
    # than year-old positioning.
    if not cot_series:
        return None
    try:
        last = date.fromisoformat(str(cot_series[-1].get("date"))[:10])
    except (TypeError, ValueError):
        return None
    cutoff = last - timedelta(days=days)
    window = []
    for r in cot_series:
        try:
            dt = date.fromisoformat(str(r.get("date"))[:10])
        except (TypeError, ValueError):
            continue
        if cutoff <= dt <= last:
            net = _cot_net(r)
            if net is not None:
                window.append(net)
    if not window:
        return None
    lo, hi = min(window), max(window)
    if hi == lo:
        # Flat window (constant net, or a single COT point): there is no positioning
        # range to sit high/low within, so `>= midpoint` would always read bullish.
        # That is not a signal — return neutral.
        return "neutral"
    midpoint = (lo + hi) / 2
    return "bullish" if window[-1] >= midpoint else "bearish"


def _screener_cot_hedge_position(cot_series, days=182):
    """Where the latest net sits in that same window, 0..1 (0 = low, 0.5 = midpoint).

    The verdict above is a side and says nothing about distance, and the distance is
    sometimes the whole story: Ethereum cleared the midpoint by 39 contracts in the
    2026-08-25 report — 0.35% of its range — which is a crossing on the definition and a
    coin-flip in fact. A consumer that reports turns can only
    tell those apart with a number.

    Deliberately re-derived from the same window rather than returned alongside the
    verdict: the signal's return type is consumed by screener_score and the frontend, and
    widening it to a tuple to carry a diagnostic would touch every caller of the thing
    that must not drift. None wherever the verdict is None or neutral — a flat window has
    no range to hold a position in.
    """
    if not cot_series:
        return None
    try:
        last = date.fromisoformat(str(cot_series[-1].get("date"))[:10])
    except (TypeError, ValueError):
        return None
    cutoff = last - timedelta(days=days)
    window = []
    for r in cot_series:
        try:
            dt = date.fromisoformat(str(r.get("date"))[:10])
        except (TypeError, ValueError):
            continue
        if cutoff <= dt <= last:
            net = _cot_net(r)
            if net is not None:
                window.append(net)
    if not window:
        return None
    lo, hi = min(window), max(window)
    if hi == lo:
        return None
    return round((window[-1] - lo) / (hi - lo), 4)


def _fresh_spread_point(spread_series, as_of):
    """The spread's last point while the structure signal may be read from it, else None: it has to
    keep up with the market's own latest price date (SPREAD_SIGNAL_MAX_LAG_DAYS)."""
    last_point = next((row for row in reversed(spread_series or [])
                       if row and row.get("spread") is not None), None)
    if last_point is None:
        return None
    spread_day = _coerce_iso_date(str(last_point.get("date"))[:10])
    ref_day = _coerce_iso_date(str(as_of)[:10]) if as_of else None
    fresh = (spread_day is not None and ref_day is not None
             and (ref_day - spread_day).days <= SPREAD_SIGNAL_MAX_LAG_DAYS)
    return last_point if fresh else None


def _screener_structure_signal(contracts, spread_series=None, as_of=None):
    """Term structure: premium (backwardation) when the front trades over the next month.

    Primary source is the market's own `calendar_spread_series` — the very series the
    calendar-spread pane draws, whose front leg is the volume-led lead contract. Reading
    the signal off it keeps the screener, the chart and the 3/3 log's historical
    reconstruction (_three_three_at) on ONE definition of "front"; the
    nearest-expiry pair below disagrees with it whenever liquidity has rolled forward
    (e.g. soybean oil / live cattle in Aug 2026).

    `as_of` is the market's own latest price date: the spread only counts while it keeps
    up with the price history (SPREAD_SIGNAL_MAX_LAG_DAYS), so a series that stopped —
    trimmed by the trailing-contiguity pass, or missing entirely — hands over instead of
    freezing an old reading.

    Fallback = the nearest two contracts that both carry a live `last`. Yahoo sometimes
    drops the quote for a thinly-traded deferred contract (e.g. the US Dollar Index next
    month DXU…, which trades at a fraction of the front's volume). Comparing only
    contracts[0] vs contracts[1] would then return None and silently drop the market out
    of the 3/3 filter, so the signal degrades to the next available deferred month rather
    than disappearing. Non-quoted far months carry last=None and are skipped, so no stale
    far-deferred print can leak in."""
    point = _fresh_spread_point(spread_series, as_of)
    if point is not None:
        return "premium" if float(point["spread"]) > 0 else "discount"

    if not contracts:
        return None
    priced = [c.get("last") for c in contracts if c.get("last") is not None]
    if len(priced) < 2:
        return None
    front, nxt = priced[0], priced[1]
    return "premium" if front > nxt else "discount"


def seasonal_curves_by_market(by_cat):
    """{market key: _seasonal_distinct_curves of its seasonal history}, built once per run
    and handed to build_screener_summary and build_three_three_log, which read the same
    curves (each used to build its own)."""
    return {key: _seasonal_distinct_curves(
                (mk.get("continuous_contract") or {}).get("seasonal_history") or [])
            for payload in by_cat.values() for key, mk in payload.items()}


def build_screener_summary(by_cat, seasonal_curves=None):
    """One lean record per market with the three screener signals and their score.
    `seasonal_curves` is seasonal_curves_by_market(by_cat), when the caller already has it;
    a market it does not name builds its own."""
    seasonal_curves = seasonal_curves or {}
    out = []
    for cat, payload in by_cat.items():
        for key, mk in payload.items():
            cc = mk.get("continuous_contract", {})
            contracts = mk.get("contracts") or []
            front = contracts[0] if contracts else {}
            # Build the distinct seasonal curves once and share them between the
            # signal and the event (both otherwise rebuild them from scratch).
            seasonal_history = cc.get("seasonal_history") or []
            curves = (seasonal_curves[key] if key in seasonal_curves
                      else _seasonal_distinct_curves(seasonal_history))
            # The gated day-of-year sequence (_seasonal_gated_sequence), built once: the signal, the
            # event and the Seasonals tab's timeline (seasonal_days) all read this one sequence.
            seq = weak = None
            if curves and len(curves) >= SEASONAL_MIN_CURVES:
                seasons = _seasonal_seasons(curves)
                seq = _seasonal_strong_seasons(seasons, curves)
                weak = _seasonal_weak_seasons(seasons, seq, curves)
            # Latest settled bar of this market — the reference the structure signal
            # measures the calendar spread's lag against (see _screener_structure_signal).
            history = cc.get("history") or []
            latest_bar_date = history[-1].get("date") if history else None
            spread_point = _fresh_spread_point(mk.get("calendar_spread_series"), latest_bar_date)
            row = {
                "key": key,
                "display_name": mk.get("display_name"),
                "category": cat,
                "slug": _slug(cat),
                "last": front.get("last"),
                "change_pct": front.get("change_pct"),
                "seasonal": _screener_seasonal_signal(seasonal_history, curves=curves, seq=seq),
                "cot_hedge": _screener_cot_hedge_signal(mk.get("cot_series") or []),
                # The same verdict one CFTC report earlier. The window is anchored on the
                # series' LAST point (see _screener_cot_hedge_signal), so dropping that point
                # is exactly "as of the previous report" — not an approximation.
                # One REPORT back, not one week: since the CFTC went semiweekly on 2026-12-16
                # (Monday positions out Wednesday, Wednesday positions out Friday) a turn is a
                # turn against the release before it.
                # It is emitted here, next to the reading it is compared against, so that a
                # consumer that wants the programs that TURNED never needs a second copy of
                # this definition. None for a market with a single COT point — no previous reading, not a turn.
                "cot_hedge_prev": _screener_cot_hedge_signal((mk.get("cot_series") or [])[:-1]),
                # Which COT cohort the two readings above are ABOUT. Not a signal, and the
                # only non-signal field here, but the tracked book is not always the
                # commercial one — the financial futures carry Leveraged Funds / Managed
                # Money / Asset Manager, i.e. speculators. A consumer that names the cohort
                # in prose would otherwise have to open the 60 MB market
                # JSONs for one string per market, or guess — and guessing here means
                # calling leveraged funds "hedgers".
                "cot_label": ((mk.get("cot_series") or [{}])[-1] or {}).get("cot_label"),
                # How far the net actually sits from that midpoint (0..1 in the window).
                # A side alone cannot separate a decisive crossing from a 39-contract one.
                "cot_hedge_pos": _screener_cot_hedge_position(mk.get("cot_series") or []),
                "structure": _screener_structure_signal(
                    contracts,
                    spread_series=mk.get("calendar_spread_series") or [],
                    as_of=latest_bar_date,
                ),
                "seasonal_event": _screener_seasonal_event(seasonal_history, curves=curves,
                                                           seq=seq),
                # The same sequence, one char per day-of-year: what the Seasonals tab's
                # "Upcoming seasonal windows" timeline draws. None = no usable seasonal.
                "seasonal_days": _seasonal_days_string(seq) if seq else None,
                # The weak seasons, drawn hatched, and the one running today. Never a signal: the
                # score reads `seasonal`, which is neutral on these days.
                "seasonal_days_weak": _seasonal_days_string(weak) if weak else None,
                "seasonal_weak": _seasonal_weak_today(weak),
                # The session the term structure was read from, the one signal that moves with every
                # settle. Behind the board's session, the page dates the row and does not list the
                # market at 3/3 (web/signals.js). Not the price history's day: =F can lag the single
                # contracts the spread is built from.
                "as_of": (spread_point or {}).get("date") or latest_bar_date,
            }
            row["score"] = screener_score(row)
            out.append(row)
    return out


# ── 3/3 period log (ff_data/three_three_log.json) ─────────────────────────────
#
# The Weekly Outlook's shaded band and its "active since / runway" line, and the
# card-mode markers, all read ONE file: three_three_log.json. The generator writes it on
# every refresh, from the same helpers build_screener_summary uses. Written less often it
# goes stale on screen: cotton and soybean oil once turned 3/3 after the last write and drew
# no band at all, while lean hogs kept painting an OPEN band two days after it had fallen
# to 2/3.
#
# Two properties that have to hold:
#   1. It MERGES. The reconstruction below reaches as far back as the market's
#      calendar-spread series, which starts over at every roll, and the spread archive
#      behind it, which began in autumn 2026 — so a rebuild from scratch silently forgets
#      every period older than that (orange juice's May period went that way). See
#      merge_three_three_periods.
#   2. It closes an open period today's screener refutes. An open period means "still
#      running", and a market that reads 2/3 now positively is not.


def _three_three_seasonal_sequence(mk, curves=None):
    """The market's gated 365-day seasonal direction sequence, or None when its history
    is too thin for the 3-of-4 vote (fewer than four distinct curves)."""
    if curves is None:
        curves = _seasonal_distinct_curves(
            (mk.get("continuous_contract") or {}).get("seasonal_history"))
    if not curves or len(curves) < SEASONAL_SIGNAL_CURVES:
        return None
    return _seasonal_gated_sequence(curves)


def _three_three_seasonal_at(seq, iso):
    """Seasonal verdict on one calendar day, off the prebuilt sequence."""
    doy = _screener_doy(iso)
    if doy is None:
        doy = 58                      # Feb 29 (or an unparseable date): read Feb 28's slot
    v = seq[doy % 365]
    return "bullish" if v == 1 else "bearish" if v == -1 else "neutral"


# A hole in the spread readings that still counts as one stretch: Friday to the Monday after
# next, one trading week without a reading. A new front month's own next month can be listed a
# few sessions after the roll (the 5Y note, 2026-11-25 to 12-01).
THREE_THREE_MAX_HOLE_DAYS = 10


def _three_three_spreads(mk, archive=None):
    """{iso day: spread of the pair that was front/next on that day}, as far back as the
    readings go without a longer hole than THREE_THREE_MAX_HOLE_DAYS.

    The market's calendar_spread_series is the pair trading today and starts over at every
    roll, so on its own it starts a setup that is older than its contract on the roll day.
    `archive` (eod_store.read_spread_history) holds the front pair of the days before. It also
    decides on a day where the series names another pair: once an expired month is purged, the
    series reads today's pair as the front of days on which it was not. Where both name the
    same pair, the series is the newer reading and the one the pane draws."""
    def pair(r):
        return r.get("front_contract"), r.get("next_contract")
    series = {str(r["date"])[:10]: r for r in (mk.get("calendar_spread_series") or [])
              if r.get("spread") is not None}
    if not series:
        return {}
    rows, last = dict(series), max(series)
    for r in archive or []:
        day = str(r["date"])[:10]
        if r.get("spread") is None or day > last:
            continue
        if day not in series or pair(series[day]) != pair(r):
            rows[day] = r
    days = sorted(rows)
    start = len(days) - 1
    while start > 0 and (date.fromisoformat(days[start]) - date.fromisoformat(days[start - 1])
                         ).days <= THREE_THREE_MAX_HOLE_DAYS:
        start -= 1
    return {d: rows[d]["spread"] for d in days[start:]}


def _three_three_at(seq, spread_by_date, cot_series, iso):
    """The alignment on a PAST day. The live `score` in screener.json only speaks for
    today, so the three signals are reconstructed for `iso` and sent through the same
    screener_score rule. Structure is the sign of that day's calendar spread, measured on
    the volume-led front/next pair of that day (_three_three_spreads)."""
    if iso not in spread_by_date:
        return None
    cot_slice = [r for r in cot_series if str(r.get("date"))[:10] <= iso]
    score = screener_score({
        "seasonal": _three_three_seasonal_at(seq, iso),
        "cot_hedge": _screener_cot_hedge_signal(cot_slice),
        "structure": "premium" if spread_by_date[iso] > 0 else "discount",
    })
    return "bullish" if score == 3 else "bearish" if score == -3 else None


def build_three_three_periods(mk, curves=None, archive=None):
    """Reconstruct the market's 3/3 periods [{direction, start, end}] over the days whose
    term structure is known (end=None = still open): its calendar-spread series and, before
    the last roll, the `archive` rows (_three_three_spreads). Seasonal is the only
    forward-predictable signal; the spread is what bounds the reach backwards."""
    seq = _three_three_seasonal_sequence(mk, curves)
    if seq is None:
        return []
    spread_by_date = _three_three_spreads(mk, archive)
    dates = sorted(spread_by_date)
    if not dates:
        return []
    cot_series = mk.get("cot_series") or []
    periods, cur = [], None
    for d in dates:
        st = _three_three_at(seq, spread_by_date, cot_series, d)
        if st == cur:
            continue
        if cur is not None and periods and periods[-1].get("end") is None:
            periods[-1]["end"] = d
        if st:
            periods.append({"direction": st, "start": d, "end": None})
        cur = st
    return periods


def seasonal_runway(mk, today=None, curves=None):
    """How much longer the (predictable) seasonal keeps backing the current direction
    before it flips and the setup falls to 2/3 -> {days, until, direction} or None."""
    seq = _three_three_seasonal_sequence(mk, curves)
    if seq is None:
        return None
    today = today or date.today()
    cur = _three_three_seasonal_at(seq, today.isoformat())
    if cur == "neutral":
        return None
    for d in range(1, 366):
        fut = today + timedelta(days=d)
        if _three_three_seasonal_at(seq, fut.isoformat()) != cur:
            return {"days": d, "until": fut.isoformat(), "direction": cur}
    return {"days": 365, "until": (today + timedelta(days=365)).isoformat(),
            "direction": cur}


def _spread_window_start(mk, archive=None):
    """The earliest day build_three_three_periods can speak about. None when the market has
    no calendar-spread series at all."""
    return min(_three_three_spreads(mk, archive), default=None)


def merge_three_three_periods(previous, fresh, window_start):
    """Fold a fresh reconstruction into the stored periods.

    `fresh` is authoritative from `window_start` onwards — that is exactly the span it can
    see. Stored periods that START before it are kept, because nothing can recompute them
    any more; one that reaches INTO the window is clipped at its edge so the two halves
    cannot overlap or contradict each other. `window_start` is None when the market has no
    spread series at all, and then the stored log simply is the log.

    A period that runs across `window_start` comes back as two halves meeting there -- the
    stored one clipped, the fresh one starting -- and they are joined again: the Weekly
    Outlook draws every period end as a drop to 2/3 and every start as an entry. Without the
    spread archive the window starts over at every roll, so this hit any setup older than its
    contract (coffee across its 2026-11-09 roll read "Active 10d since Nov 09" over a drop
    marker). Two periods of
    one direction meeting on the same day are always one, so a seam an earlier run stored
    heals too. A turn is never joined.

    Copies throughout: the caller's `previous` comes straight off the file on disk and a
    later step closes open periods in place.
    """
    kept = []
    for p in (previous or []):
        start = str(p.get("start"))
        if window_start is not None and start >= window_start:
            continue                                   # inside the window: fresh wins
        q = dict(p)
        if window_start is not None and (q.get("end") is None or str(q["end"]) > window_start):
            q["end"] = window_start
        if q.get("end") is not None and str(q["end"]) <= start:
            continue                                   # clipped away entirely
        kept.append(q)
    merged = []
    for p in kept + [dict(p) for p in (fresh or [])]:
        last = merged[-1] if merged else None
        if (last is not None and last.get("end") is not None
                and last.get("direction") == p.get("direction")
                and str(last["end"]) == str(p.get("start"))):
            last["end"] = p.get("end")                 # one period, split only by the seam
            continue
        merged.append(p)
    return merged


def build_three_three_log(by_cat, screener_rows, previous=None, today=None,
                          seasonal_curves=None, spread_archive=None):
    """{key: {active, periods, runway?}} for every market that has a 3/3 period to show.

    `previous` is the log as it stands on disk (see merge_three_three_periods) and
    `screener_rows` is what build_screener_summary just produced — the live verdict for
    today, which both opens a period the reconstruction cannot reach (a market with no
    usable spread history is 3/3 from today) and closes one it refutes. `seasonal_curves`
    is the map build_screener_summary was given (seasonal_curves_by_market); a market it
    does not name builds its own curves. `spread_archive` is {key: the market's archived
    front/next spreads}, which carries the reconstruction back across the last roll; a market
    it does not name is read from its calendar-spread series alone.
    """
    seasonal_curves = seasonal_curves or {}
    spread_archive = spread_archive or {}
    previous = previous or {}
    today = today or date.today().isoformat()
    scores = {r.get("key"): r.get("score") for r in (screener_rows or [])}
    log = {}
    for payload in by_cat.values():
        for key, mk in payload.items():
            curves = seasonal_curves.get(key)
            archive = spread_archive.get(key)
            periods = merge_three_three_periods(
                (previous.get(key) or {}).get("periods") or [],
                build_three_three_periods(mk, curves, archive),
                _spread_window_start(mk, archive))
            score = scores.get(key)
            cur_dir = "bullish" if score == 3 else "bearish" if score == -3 else None
            last = periods[-1] if periods else None
            open_last = last is not None and last.get("end") is None
            if cur_dir:
                # Guarantee an open period for today's 3/3 even without any reconstructed
                # history — a market whose spread series does not reach its season would
                # otherwise draw no band at all (cotton, soybean oil).
                if not (open_last and last["direction"] == cur_dir):
                    if open_last:
                        last["end"] = today
                    periods.append({"direction": cur_dir, "start": today, "end": None})
            elif open_last:
                # Refuted by today's screener: an open period paints a band that is still
                # running, and this market is not (lean hogs kept one for two days).
                last["end"] = today
            if not periods:
                continue
            active = periods[-1]["direction"] if periods[-1]["end"] is None else None
            entry = {"active": active, "periods": periods}
            if active and cur_dir:
                try:
                    rw = seasonal_runway(mk, today=date.fromisoformat(today), curves=curves)
                except ValueError:
                    rw = None
                if rw:
                    entry["runway"] = rw
            log[key] = entry
    return log

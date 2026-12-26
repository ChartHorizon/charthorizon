# ── test_calendar_spread.py ── The calendar spread's NEXT leg may come from a month that
# settled without trading. Deferred Treasury months settle every session and trade on a few:
# after the 2026-08-28 roll ZFH27 traded on three of ten sessions, and a spread built from
# traded rows alone had two points by 09-11. Settled rows are a last resort for the next leg
# only — never a front — and a month that only ever settled still counts as listed.
# Also here: the pair's days before it became front (the pane's lead-in) and the archive that
# keeps the term structure across rolls (spread_history), which takes proven days only.
# Run from app/:  python3 -m unittest test_calendar_spread -v
# No network: build_calendar_spread_series is pure, and the loop test injects every fetch.

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest import mock

import eod_store
import fetch_yfinance as fy

DAYS = ["2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04", "2026-09-08"]


def _row(symbol, chain, expiry, close, volume):
    return {"contract_symbol": symbol, "chain_index": chain, "expiry": expiry,
            "close": close, "roll_basis_volume": volume}


def _front(i):
    return _row("ZFZ26", 10, "2026-12-31", round(105.5 - 0.1 * i, 4), 1_500_000)


def _march(i, volume=1):
    return _row("ZFH27", 11, "2027-03-31", round(105.4 - 0.1 * i, 4), volume)


class SettledNextLegTest(unittest.TestCase):
    def test_a_settled_month_fills_the_next_leg_on_days_it_did_not_trade(self):
        candidates = {d: [_front(i)] for i, d in enumerate(DAYS)}
        traded = {DAYS[0]: _march(0), DAYS[2]: _march(2)}
        settled = {d: {11: _march(i, volume=0)} for i, d in enumerate(DAYS) if d not in traded}

        # Traded rows alone: only the two days March traded.
        without = fy.build_calendar_spread_series(candidates, traded)
        self.assertEqual([r["date"] for r in without], [DAYS[0], DAYS[2]])

        rows = fy.build_calendar_spread_series(candidates, traded, settled)
        self.assertEqual([r["date"] for r in rows], DAYS)
        self.assertEqual({(r["front_contract"], r["next_contract"]) for r in rows}, {("ZFZ26", "ZFH27")})
        for r in rows:
            self.assertAlmostEqual(r["spread"], 0.1, places=6)

    def test_a_settled_row_is_never_the_front(self):
        # On DAYS[3] only the expiring September printed a trade. December's own settlement
        # that day must not stand in for a front that did not trade.
        candidates = {d: [_front(i)] for i, d in enumerate(DAYS)}
        candidates[DAYS[3]] = [_row("ZFU26", 9, "2026-09-30", 105.9, 600)]
        settled = {d: {10: dict(_front(i), roll_basis_volume=0), 11: _march(i, volume=0)}
                   for i, d in enumerate(DAYS)}

        rows = fy.build_calendar_spread_series(candidates, {}, settled)
        self.assertEqual([r["date"] for r in rows], [d for d in DAYS if d != DAYS[3]])
        self.assertEqual({r["front_contract"] for r in rows}, {"ZFZ26"})

    def test_a_month_that_only_settled_is_still_the_next_month(self):
        # March never traded in the window, June did. The pair is still December/March — the
        # month the exchange lists next — not December/June.
        candidates = {d: [_front(i)] for i, d in enumerate(DAYS)}
        june = {d: _row("ZFM27", 12, "2027-06-30", round(105.3 - 0.1 * i, 4), 5) for i, d in enumerate(DAYS)}
        settled = {d: {11: _march(i, volume=0)} for i, d in enumerate(DAYS)}

        self.assertEqual({r["next_contract"] for r in fy.build_calendar_spread_series(candidates, june)},
                         {"ZFM27"})
        rows = fy.build_calendar_spread_series(candidates, june, settled)
        self.assertEqual([r["date"] for r in rows], DAYS)
        self.assertEqual({r["next_contract"] for r in rows}, {"ZFH27"})


def _bar(day, close, volume, flat=False):
    if flat:     # an untraded session: Yahoo prints the settlement as open = high = low = close
        return {"date": day, "open": close, "high": close, "low": close, "close": close, "volume": volume}
    return {"date": day, "open": close + 0.02, "high": close + 0.05, "low": close - 0.05,
            "close": close, "volume": volume}


class SettledRowsReachTheSpreadTest(unittest.TestCase):
    """The contract loop is where untraded rows were lost: `_history_row_looks_tradable` drops
    a zero-volume or flat bar, which is right for the volume-led selection and was wrong for
    the next leg. Every fetch is injected."""

    def test_untraded_settlements_of_the_next_month_reach_the_spread(self):
        contracts = [
            {"yf_symbol": "ZFZ26.CBT", "contract_symbol": "ZFZ26", "chain_index": 10, "expiry": "2026-12-31"},
            {"yf_symbol": "ZFH27.CBT", "contract_symbol": "ZFH27", "chain_index": 11, "expiry": "2027-03-31"},
        ]
        histories = {
            "ZFZ26.CBT": [_bar(d, 105.5 - 0.1 * i, 1_500_000) for i, d in enumerate(DAYS)],
            # March trades on the first day only and settles untraded on the other four.
            "ZFH27.CBT": [_bar(d, 105.4 - 0.1 * i, 3 if i == 0 else 0, flat=i != 0) for i, d in enumerate(DAYS)],
        }
        with mock.patch.object(fy, "build_total_volume_contract_candidates", lambda cfg, **kw: contracts), \
                mock.patch.object(fy, "_skip_dead_contract", lambda contract: False), \
                mock.patch.object(fy, "_note_contract_result", lambda contract, rows: None), \
                mock.patch.object(fy._yf_client, "chart_history", lambda symbol, **kw: histories[symbol]):
            _, _, spread, _ = fy.fetch_yfinance_liquid_continuous_history({"yf_root": "ZF"}, fallback_history=[])

        self.assertEqual([r["date"] for r in spread], DAYS)
        self.assertEqual({(r["front_contract"], r["next_contract"]) for r in spread}, {("ZFZ26", "ZFH27")})


class OnlyTheCurrentPairTest(unittest.TestCase):
    def test_the_series_starts_over_at_a_roll(self):
        # September/December until the roll, December/March from it. Two sessions after the
        # roll the series is those two points of the new pair — no preceding pair rides along.
        days = DAYS + ["2026-09-09"]

        def sep(i, volume):
            return _row("ZFU26", 9, "2026-09-30", round(105.7 - 0.1 * i, 4), volume)

        def dec(i, volume):
            return _row("ZFZ26", 10, "2026-12-31", round(105.5 - 0.1 * i, 4), volume)

        candidates = {d: [sep(i, 1_000_000), dec(i, 100_000)] for i, d in enumerate(days) if i < 4}
        candidates.update({d: [sep(i, 50_000), dec(i, 2_000_000)] for i, d in enumerate(days) if i >= 4})
        settled = {d: {11: _march(i, volume=0)} for i, d in enumerate(days)}

        rows = fy.build_calendar_spread_series(candidates, {}, settled)
        self.assertEqual([r["date"] for r in rows], days[4:])
        self.assertEqual({(r["front_contract"], r["next_contract"]) for r in rows}, {("ZFZ26", "ZFH27")})


class LeadInTest(unittest.TestCase):
    """The pane's days before the pair became front/next: the same pair, never an older one."""

    def _series(self, first_day):
        return [{"date": first_day, "spread": 0.1, "front_contract": "ZFZ26", "next_contract": "ZFH27",
                 "front_close": 105.0, "next_close": 104.9}]

    def _rows(self, days, close):
        return [_bar(d, close, 5) for d in days]

    def test_the_same_pair_is_read_back_before_its_first_day_as_front(self):
        rows = {"ZFZ26": self._rows(DAYS, 105.5), "ZFH27": self._rows(DAYS, 105.25)}
        lead_in = fy.build_spread_lead_in(self._series(DAYS[-1]), rows)
        self.assertEqual([r["date"] for r in lead_in], DAYS[:-1])
        self.assertEqual({(r["front_contract"], r["next_contract"], r["spread"]) for r in lead_in},
                         {("ZFZ26", "ZFH27", 0.25)})
        self.assertEqual(set(lead_in[0]), {"date", "spread", "front_contract", "next_contract"})

    def test_a_day_on_which_one_leg_has_no_price_is_left_out(self):
        dark = [_bar(d, 105.25, 5) for d in DAYS if d != DAYS[1]]
        dark.append({"date": DAYS[1], "open": 0, "high": 0, "low": 0, "close": 0, "volume": 0})
        lead_in = fy.build_spread_lead_in(self._series(DAYS[-1]),
                                          {"ZFZ26": self._rows(DAYS, 105.5), "ZFH27": dark})
        self.assertEqual([r["date"] for r in lead_in], [DAYS[0], DAYS[2], DAYS[3]])

    def test_nothing_from_before_a_hole_or_from_over_a_year_ago(self):
        days = ["2025-08-01", "2026-07-01", "2026-07-02"] + DAYS[:-1]
        rows = {"ZFZ26": self._rows(days, 105.5), "ZFH27": self._rows(days, 105.25)}
        self.assertEqual([r["date"] for r in fy.build_spread_lead_in(self._series(DAYS[-1]), rows)], DAYS[:-1])
        # Unbroken for longer than a year: cut at a year before the last day.
        start = date(2025, 6, 2)
        long = [(start + timedelta(days=i)).isoformat() for i in range(460)]
        rows = {"ZFZ26": self._rows(long, 105.5), "ZFH27": self._rows(long, 105.25)}
        lead_in = fy.build_spread_lead_in(self._series("2026-09-04"), rows)
        self.assertEqual(lead_in[0]["date"], "2025-09-04")

    def test_no_series_or_no_leg_means_no_lead_in(self):
        self.assertEqual(fy.build_spread_lead_in([], {}), [])
        self.assertEqual(fy.build_spread_lead_in(self._series(DAYS[-1]), {"ZFZ26": self._rows(DAYS, 105.5)}), [])


class ProvableFrontTest(unittest.TestCase):
    """Only days on which the front is known to have led may enter the archive. Once Yahoo has
    purged an expired month, the next one looks like the lead for up to 180 days back."""

    CHAIN = [
        {"contract_symbol": "ZFM26", "chain_index": 8, "expiry": "2026-06-30"},
        {"contract_symbol": "ZFU26", "chain_index": 9, "expiry": "2026-09-30"},
        {"contract_symbol": "ZFZ26", "chain_index": 10, "expiry": "2026-12-31"},
        {"contract_symbol": "ZFH27", "chain_index": 11, "expiry": "2027-03-31"},
    ]

    def _pair(self, day, front="ZFZ26", nxt="ZFH27"):
        return {"date": day, "spread": 0.1, "front_contract": front, "next_contract": nxt,
                "front_close": 105.0, "next_close": 104.9, "source": "yfinance_liquid_contracts"}

    def test_a_day_with_the_nearer_month_on_file_is_kept(self):
        first = {"ZFU26": "2025-01-02", "ZFZ26": "2025-04-01", "ZFH27": "2025-07-01"}
        rows = fy.provable_spread_rows([self._pair("2026-09-04")], self.CHAIN, fy._front_proof(self.CHAIN, first))
        self.assertEqual(rows, [{"date": "2026-09-04", "spread": 0.1,
                                 "front_contract": "ZFZ26", "next_contract": "ZFH27"}])

    def test_a_purged_nearer_month_proves_nothing_until_it_has_expired(self):
        first = {"ZFZ26": "2025-04-01", "ZFH27": "2025-07-01"}            # September is gone
        days = ["2026-09-04", "2026-09-30", "2026-10-01"]
        rows = fy.provable_spread_rows([self._pair(d) for d in days], self.CHAIN, fy._front_proof(self.CHAIN, first))
        self.assertEqual([r["date"] for r in rows], ["2026-10-01"])

    def test_a_nearer_month_whose_rows_begin_later_proves_nothing(self):
        # Yahoo keeps single late rows of an expired month (DXZ26: one bar, 2026-12-14).
        first = {"ZFU26": "2026-09-28", "ZFZ26": "2025-04-01", "ZFH27": "2025-07-01"}
        rows = fy.provable_spread_rows([self._pair("2026-09-04"), self._pair("2026-09-29")], self.CHAIN, fy._front_proof(self.CHAIN, first))
        self.assertEqual([r["date"] for r in rows], ["2026-09-29"])

    def test_days_before_the_scanned_chain_begins_prove_nothing(self):
        # Months older than the chain's first one were never asked for.
        first = {"ZFM26": "2024-01-02", "ZFU26": "2025-01-02", "ZFZ26": "2025-04-01"}
        rows = fy.provable_spread_rows(
            [self._pair("2026-06-30", "ZFU26", "ZFZ26"), self._pair("2026-07-01", "ZFU26", "ZFZ26")],
            self.CHAIN, fy._front_proof(self.CHAIN, first))
        self.assertEqual([r["date"] for r in rows], ["2026-07-01"])


    def test_a_purged_month_between_the_two_legs_proves_nothing(self):
        # March 2026 against March 2027 is no calendar spread; the months between were purged.
        chain = self.CHAIN + [{"contract_symbol": "ZFM27", "chain_index": 12, "expiry": "2027-06-30"}]
        first = {"ZFU26": "2025-01-02", "ZFZ26": "2025-04-01", "ZFM27": "2026-01-02"}
        self.assertEqual(fy.provable_spread_rows([self._pair("2026-09-04", "ZFZ26", "ZFM27")], chain, fy._front_proof(chain, first)), [])


class FalseLatchTest(unittest.TestCase):
    """The front only moves forward, which holds for a real roll. A lead read while a nearer
    month was missing must not hold it: once Yahoo had purged WTI's expired months, March led
    February on two autumn sessions, and the front stayed on March through December while
    February traded twice its volume."""

    CONTRACTS = [
        {"yf_symbol": "CLU26.NYM", "contract_symbol": "CLU26", "chain_index": 0, "expiry": "2026-08-20"},
        {"yf_symbol": "CLV26.NYM", "contract_symbol": "CLV26", "chain_index": 1, "expiry": "2026-09-03"},
        {"yf_symbol": "CLX26.NYM", "contract_symbol": "CLX26", "chain_index": 2, "expiry": "2026-10-20"},
        {"yf_symbol": "CLZ26.NYM", "contract_symbol": "CLZ26", "chain_index": 3, "expiry": "2026-11-20"},
        {"yf_symbol": "CLF27.NYM", "contract_symbol": "CLF27", "chain_index": 4, "expiry": "2026-12-18"},
    ]

    def _scan(self, october):
        days = DAYS + ["2026-09-09"]          # October expires on 09-03: proven from 09-04 on
        early = lambda i, a, b: a if i < 2 else b
        histories = {
            "CLU26.NYM": [], "CLV26.NYM": october,
            "CLX26.NYM": [_bar(d, 81.0, early(i, 100, 2000)) for i, d in enumerate(days)],
            "CLZ26.NYM": [_bar(d, 80.0, early(i, 900, 900)) for i, d in enumerate(days)],
            "CLF27.NYM": [_bar(d, 79.0, 50) for d in days],
        }
        with mock.patch.object(fy, "build_total_volume_contract_candidates", lambda cfg, **kw: self.CONTRACTS), \
                mock.patch.object(fy, "_skip_dead_contract", lambda contract: False), \
                mock.patch.object(fy, "_note_contract_result", lambda contract, rows: None), \
                mock.patch.object(fy._yf_client, "chart_history", lambda symbol, **kw: histories[symbol]):
            _, _, spread, extras = fy.fetch_yfinance_liquid_continuous_history({"yf_root": "CL"}, fallback_history=[])
        return days, spread, extras

    def test_a_lead_read_without_the_purged_month_does_not_hold_the_front(self):
        days, spread, extras = self._scan(october=[])
        self.assertEqual({(r["front_contract"], r["next_contract"]) for r in spread}, {("CLX26", "CLZ26")})
        self.assertEqual([r["date"] for r in spread], days[3:])
        self.assertEqual([(r["date"], r["front_contract"]) for r in extras["archive"]],
                         [(d, "CLX26") for d in days[3:]])
        self.assertEqual([r["date"] for r in extras["lead_in"]], days[:3])

    def test_a_proven_roll_still_only_moves_forward(self):
        # October on file: its early lead is real, and so is the roll to December that follows.
        days = DAYS + ["2026-09-09"]
        _, spread, _ = self._scan(october=[_bar(d, 82.0, 10) for d in days[:3]])
        self.assertEqual({r["front_contract"] for r in spread}, {"CLZ26"})


class SpreadExtrasTest(unittest.TestCase):
    """The scan hands out both: the archive's rows (every pair, proven days) and the lead-in."""

    def test_the_scan_returns_the_archive_rows_and_the_lead_in(self):
        contracts = [
            {"yf_symbol": "ZFM26.CBT", "contract_symbol": "ZFM26", "chain_index": 8, "expiry": "2026-06-30"},
            {"yf_symbol": "ZFU26.CBT", "contract_symbol": "ZFU26", "chain_index": 9, "expiry": "2026-09-30"},
            {"yf_symbol": "ZFZ26.CBT", "contract_symbol": "ZFZ26", "chain_index": 10, "expiry": "2026-12-31"},
            {"yf_symbol": "ZFH27.CBT", "contract_symbol": "ZFH27", "chain_index": 11, "expiry": "2027-03-31"},
        ]
        days = DAYS + ["2026-09-09"]
        rolled = 4                                           # December leads from the fifth session
        histories = {
            "ZFM26.CBT": [],
            "ZFU26.CBT": [_bar(d, 105.75, 1_000_000 if i < rolled else 50_000) for i, d in enumerate(days)],
            "ZFZ26.CBT": [_bar(d, 105.5, 100_000 if i < rolled else 2_000_000) for i, d in enumerate(days)],
            "ZFH27.CBT": [_bar(d, 105.25, 3) for d in days],
        }

        def scan():
            with mock.patch.object(fy, "build_total_volume_contract_candidates", lambda cfg, **kw: contracts), \
                    mock.patch.object(fy, "_skip_dead_contract", lambda contract: False), \
                    mock.patch.object(fy, "_note_contract_result", lambda contract, rows: None), \
                    mock.patch.object(fy._yf_client, "chart_history", lambda symbol, **kw: histories[symbol]):
                return fy.fetch_yfinance_liquid_continuous_history({"yf_root": "ZF"}, fallback_history=[])

        _, _, spread, extras = scan()
        self.assertEqual([r["date"] for r in spread], days[rolled:])
        self.assertEqual([(r["date"], r["front_contract"]) for r in extras["archive"]],
                         [(d, "ZFU26" if i < rolled else "ZFZ26") for i, d in enumerate(days)])
        self.assertEqual([(r["date"], r["front_contract"], r["next_contract"]) for r in extras["lead_in"]],
                         [(d, "ZFZ26", "ZFH27") for d in days[:rolled]])

        # Yahoo has purged September: the pair now looks like the front on every day. The
        # series says so too, the archive does not.
        histories["ZFU26.CBT"] = []
        _, _, spread, extras = scan()
        self.assertEqual([r["date"] for r in spread], days)
        self.assertEqual(extras["archive"], [])


class RollDayTest(unittest.TestCase):
    """The day the pair on screen became front/next. Read off the months themselves while both are
    on file; once the old one is purged, off the `=F` series, which carries that month's volume
    until it expires. A day that cannot be known stays None."""

    CHAIN = [
        {"contract_symbol": "ZCU26", "chain_index": 0, "expiry": "2026-09-14"},
        {"contract_symbol": "ZCZ26", "chain_index": 1, "expiry": "2026-12-14"},
        {"contract_symbol": "ZCH27", "chain_index": 2, "expiry": "2027-03-12"},
        {"contract_symbol": "ZCK27", "chain_index": 3, "expiry": "2027-05-14"},
    ]
    DAYS = ["2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09",
            "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"]
    ROLL = "2026-12-09"

    def _new(self, days=None):
        return [_bar(d, 450.0, 200 if d >= self.ROLL else 80) for d in days or self.DAYS]

    def _old(self, days=None):
        return [_bar(d, 440.0, 90 if d >= self.ROLL else 300) for d in days or self.DAYS if d <= "2026-12-14"]

    def _continuous(self):
        """Yahoo's =F: December until it expires (its last bar already with March's volume), then March."""
        old = {r["date"]: r for r in self._old()}
        out = []
        for r in self._new():
            bar = dict(old.get(r["date"], r))
            if r["date"] == "2026-12-14":
                bar["volume"] = r["volume"]
            out.append(bar)
        return out

    def _roll(self, rows_by_symbol, continuous, chain=None):
        return fy.spread_roll_day("ZCH27", chain or self.CHAIN, rows_by_symbol, continuous)

    def test_both_months_on_file(self):
        self.assertEqual(self._roll({"ZCZ26": self._old(), "ZCH27": self._new()}, []), self.ROLL)

    def test_a_purged_month_is_read_off_the_continuous_series(self):
        self.assertEqual(self._roll({"ZCH27": self._new()}, self._continuous()), self.ROLL)

    def test_no_continuous_series_and_no_old_month_is_unknown(self):
        self.assertIsNone(self._roll({"ZCH27": self._new()}, []))

    def test_one_stray_session_is_no_roll(self):
        new = [dict(r, volume=900) if r["date"] == "2026-12-03" else r for r in self._new()]
        self.assertEqual(self._roll({"ZCZ26": self._old(), "ZCH27": new}, []), self.ROLL)

    def test_a_lead_from_the_first_known_day_on_is_unknown(self):
        # Already ahead when the data begins: the roll was earlier, nobody knows when.
        days = [d for d in self.DAYS if d >= self.ROLL]
        self.assertIsNone(self._roll({"ZCZ26": self._old(days), "ZCH27": self._new(days)}, []))

    def test_a_lead_held_from_the_start_is_not_moved_to_a_later_flip(self):
        # Ahead on the first two known days, behind for one, ahead again: the front is one-way, so
        # the roll lies before the data and the later flip is not it.
        behind = "2026-12-04"
        new = [_bar(d, 450.0, 80 if d == behind else 200) for d in self.DAYS]
        old = [_bar(d, 440.0, 90) for d in self.DAYS if d <= "2026-12-14"]
        self.assertIsNone(self._roll({"ZCZ26": old, "ZCH27": new}, []))

    def test_a_month_that_stopped_trading_before_its_calendar_expiry(self):
        # KCZ26: last bar on 12-18, calendar expiry 12-21. =F is on the next month by then.
        old = [r for r in self._old() if r["date"] <= "2026-12-10"]
        continuous = [r for r in self._continuous() if r["date"] <= "2026-12-10"] + [
            r for r in self._new() if r["date"] > "2026-12-10"]
        self.assertEqual(self._roll({"ZCZ26": old, "ZCH27": self._new()}, continuous), self.ROLL)

    def test_a_session_the_old_month_has_no_bar_for_is_skipped(self):
        old = [r for r in self._old() if r["date"] != "2026-12-07"]
        self.assertEqual(self._roll({"ZCZ26": old, "ZCH27": self._new()}, []), self.ROLL)

    def test_a_monthly_chain_has_no_unlisted_months(self):
        # Brent, Dec 2026: ahead since 11-30, a few lots behind for some days, ahead again. Every
        # calendar month is listed, so =F counts from the day the month before last expired, the
        # early lead is seen and the later flip is not taken for the roll.
        chain = [{"contract_symbol": "BZF27", "chain_index": 0, "expiry": "2026-11-30"},
                 {"contract_symbol": "BZG27", "chain_index": 1, "expiry": "2026-12-31"},
                 {"contract_symbol": "BZH27", "chain_index": 2, "expiry": "2027-01-29"}]
        volumes = {"2026-12-01": (26281, 30090), "2026-12-02": (24274, 24351), "2026-12-03": (17064, 20708),
                   "2026-12-04": (21778, 21779), "2026-12-07": (30725, 25337), "2026-12-08": (26325, 24701),
                   "2026-12-16": (18030, 16803), "2026-12-17": (22781, 31258), "2026-12-18": (25534, 33265)}
        new = [_bar(d, 70.0, v[1]) for d, v in volumes.items()]
        continuous = [_bar(d, 71.0, v[0]) for d, v in volumes.items()]
        self.assertIsNone(fy.spread_roll_day("BZH27", chain, {"BZH27": new}, continuous))

    def test_a_second_purged_month_in_between_is_unknown(self):
        # =F speaks for the nearest month only. With another one missing the lead is a guess.
        chain = self.CHAIN[:2] + [{"contract_symbol": "ZCF27", "chain_index": 2, "expiry": "2027-01-14"}] + [
            dict(c, chain_index=c["chain_index"] + 1) for c in self.CHAIN[2:]]
        self.assertIsNone(self._roll({"ZCH27": self._new()}, self._continuous(), chain))

    def test_a_series_on_unlisted_months_counts_only_shortly_before_the_expiry(self):
        # 6E=F walks through monthly contracts the chain does not carry and is on December only in
        # its last weeks. In October the new month out-trades such a contract without leading.
        days = ["2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06"] + self.DAYS
        new = [_bar(d, 450.0, 200 if d >= self.ROLL else 80) for d in days]
        serial = [_bar(d, 430.0, 5) for d in days[:4]] + self._continuous()[:9] + [
            _bar(d, 431.0, 5) for d in ("2026-12-15", "2026-12-16", "2026-12-17")]
        self.assertEqual(self._roll({"ZCH27": new}, serial), self.ROLL)


class RollListTest(unittest.TestCase):
    """Every roll that can still be known, not the last one only."""

    CHAIN = [
        {"contract_symbol": "ZCN26", "chain_index": 0, "expiry": "2026-07-14"},
        {"contract_symbol": "ZCU26", "chain_index": 1, "expiry": "2026-09-14"},
        {"contract_symbol": "ZCZ26", "chain_index": 2, "expiry": "2026-12-14"},
        {"contract_symbol": "ZCH27", "chain_index": 3, "expiry": "2027-03-12"},
    ]
    DAYS = ["2026-08-03", "2026-08-04", "2026-08-05", "2026-08-06", "2026-08-07", "2026-09-15", "2026-11-16",
            "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20", "2026-12-15", "2026-12-16"]

    def _rows(self, volume, last="2026-12-31", first="2026-01-01"):
        return [_bar(d, 440.0, volume(d)) for d in self.DAYS if first <= d <= last]

    def _files(self):
        return {"ZCU26": self._rows(lambda d: 300 if d < "2026-08-06" else 90, last="2026-09-14"),
                "ZCZ26": self._rows(lambda d: 100 if d < "2026-08-06" else 400 if d < "2026-11-18" else 80, last="2026-12-14"),
                "ZCH27": self._rows(lambda d: 20 if d < "2026-11-18" else 500)}

    def test_earlier_rolls_are_listed_too(self):
        self.assertEqual(fy.spread_rolls("ZCH27", self.CHAIN, self._files(), []), [
            {"date": "2026-08-06", "front_contract": "ZCZ26"},
            {"date": "2026-11-18", "front_contract": "ZCH27"}])

    def test_a_month_that_was_never_the_front_is_no_roll(self):
        # March passes September and December on the same day: December never led.
        files = self._files()
        files["ZCH27"] = self._rows(lambda d: 20 if d < "2026-08-06" else 900)
        self.assertEqual(fy.spread_rolls("ZCH27", self.CHAIN, files, []),
                         [{"date": "2026-08-06", "front_contract": "ZCH27"}])

    def test_nothing_is_listed_behind_an_unknown_roll(self):
        files = self._files()
        del files["ZCU26"]
        self.assertEqual(fy.spread_rolls("ZCH27", self.CHAIN, files, []),
                         [{"date": "2026-11-18", "front_contract": "ZCH27"}])
        del files["ZCZ26"]
        self.assertEqual(fy.spread_rolls("ZCH27", self.CHAIN, files, []), [])

    def test_stored_rolls_stay_and_the_earlier_answer_wins(self):
        stored = [{"date": "2026-08-06", "front_contract": "ZCZ26"}, {"date": "2026-11-18", "front_contract": "ZCH27"}]
        later = [{"date": "2026-11-25", "front_contract": "ZCH27"}]
        self.assertEqual(fy.merge_spread_rolls([], stored, "ZCH27"), stored)
        self.assertEqual(fy.merge_spread_rolls(later, stored, "ZCH27"), stored)
        self.assertEqual(fy.merge_spread_rolls(stored, later, "ZCH27"), stored)

    def test_a_roll_past_the_current_front_is_dropped(self):
        # A roll read off one bad volume print and taken back by the next run.
        stored = [{"date": "2026-08-06", "front_contract": "ZCZ26"}, {"date": "2026-11-18", "front_contract": "ZCH27"}]
        self.assertEqual(fy.merge_spread_rolls([], stored, "ZCZ26"), stored[:1])

    def test_a_series_without_a_named_front_has_no_list(self):
        self.assertEqual(fy.merge_spread_rolls([], None, None), [])

    def test_a_stored_month_the_next_one_overtook_is_dropped(self):
        stored = [{"date": "2026-11-20", "front_contract": "ZCZ26"}]
        fresh = [{"date": "2026-11-18", "front_contract": "ZCH27"}]
        self.assertEqual(fy.merge_spread_rolls(fresh, stored, "ZCH27"), fresh)


class SpreadHistoryTableTest(unittest.TestCase):
    """The archive: the first reading of a day stays, only the last week may be corrected."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "charthorizon.db")

    def _write(self, rows, key="corn"):
        with eod_store.connect(self.db) as conn:
            eod_store.write_spread_history(conn, key, [
                {"date": d, "spread": s, "front_contract": f, "next_contract": n} for d, s, f, n in rows])

    def _read(self, key="corn"):
        with eod_store.connect(self.db) as conn:
            return [(r["date"], r["spread"], r["front_contract"]) for r in eod_store.read_spread_history(conn, key)]

    def test_an_older_day_keeps_its_first_reading(self):
        self._write([("2026-10-01", -5.0, "ZCZ26", "ZCH27"), ("2026-12-10", -6.0, "ZCZ26", "ZCH27")])
        self._write([("2026-10-01", -9.0, "ZCH27", "ZCK27"), ("2026-10-02", -9.1, "ZCH27", "ZCK27"),
                     ("2026-12-10", -9.2, "ZCH27", "ZCK27"), ("2026-12-14", -9.3, "ZCH27", "ZCK27")])
        self.assertEqual(self._read(), [
            ("2026-10-01", -5.0, "ZCZ26"),       # first reading stays
            ("2026-10-02", -9.1, "ZCH27"),       # a missing day is filled
            ("2026-12-10", -9.2, "ZCH27"),       # inside the last week: corrected
            ("2026-12-14", -9.3, "ZCH27")])

    def test_the_snapshot_purge_leaves_the_archive_alone(self):
        self._write([("2026-10-01", -5.0, "ZCZ26", "ZCH27")])
        with eod_store.connect(self.db) as conn:
            eod_store.purge_calendar_spread(conn)
            self.assertEqual(eod_store.store_stats(conn)["spread_history"], 1)
        self._write([])
        self.assertEqual(len(self._read()), 1)


if __name__ == "__main__":
    unittest.main()

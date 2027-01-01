"""Offline tests: a daily bar Yahoo cuts short takes its open, high and low from its hours.

Since 2026-11-09 Yahoo's daily bars of the bitcoin future hold only the end of the session:
the close and the volume are right, open, high and low span a tenth of what was traded. Its
hourly bars are whole (hourly_bars). No network: every frame is made here.
"""
from __future__ import annotations

import sys
import types
import unittest
from datetime import datetime
from unittest import mock

import pandas as pd

import fetch_yfinance as fy
import hourly_bars
import start
import yahoo_gateway as yg

BTC = "BTCF27.CME"
NY = "America/New_York"


def daily(*bars):
    """(date, open, high, low, close) rows as Yahoo's daily frame."""
    return pd.DataFrame(
        [{"Open": float(o), "High": float(h), "Low": float(l), "Close": float(c), "Volume": 1000}
         for _, o, h, l, c in bars],
        index=pd.DatetimeIndex([b[0] for b in bars], tz=NY, name="Date"))


def hours(*bars):
    """(New York time, open, high, low, close) rows as Yahoo's hourly frame, stamped in UTC."""
    return pd.DataFrame(
        [{"Open": float(o), "High": float(h), "Low": float(l), "Close": float(c), "Volume": 10}
         for _, o, h, l, c in bars],
        index=pd.DatetimeIndex([b[0] for b in bars]).tz_localize(NY).tz_convert("UTC"))


def ohlc(frame, day):
    row = frame[frame.index.strftime("%Y-%m-%d") == day].iloc[0]
    return (row["Open"], row["High"], row["Low"], row["Close"])


# Tuesday 2026-12-15 as Yahoo served it, and hours that span what was traded.
CUT = ("2026-12-15", 44850, 45220, 44850, 45415)
MONDAY = ("2026-12-14", 47820, 48065, 45060, 46525)
WHOLE_DAY = (("2026-12-14 18:00", 45275, 46140, 45000, 45900),
             ("2026-12-15 09:00", 45900, 46000, 43155, 44000),
             ("2026-12-15 16:00", 44000, 45400, 43900, 45025))


class RebuildTest(unittest.TestCase):
    def test_a_cut_bar_takes_open_high_and_low_from_its_hours(self):
        out = hourly_bars.rebuild(BTC, daily(MONDAY, CUT), hours(*WHOLE_DAY))
        self.assertEqual(ohlc(out, "2026-12-15")[:3], (45275, 46140, 43155))

    def test_a_bar_without_a_day_in_it_is_left_alone(self):
        # All zero but its close. Its 0 is no low: mixed with the hours it drew a wick to zero.
        empty = ("2026-12-15", 0, 0, 0, 45415)
        out = hourly_bars.rebuild(BTC, daily(MONDAY, empty), hours(*WHOLE_DAY))
        self.assertEqual(ohlc(out, "2026-12-15"), (0, 0, 0, 45415))

    def test_close_and_volume_stay_yahoos(self):
        out = hourly_bars.rebuild(BTC, daily(MONDAY, CUT), hours(*WHOLE_DAY))
        self.assertEqual((out["Close"].iloc[-1], out["Volume"].iloc[-1]), (45415, 1000))

    def test_a_bar_that_spans_half_of_its_hours_is_left_alone(self):
        bar = ("2026-12-15", 45300, 46000, 44400, 45415)
        out = hourly_bars.rebuild(BTC, daily(MONDAY, bar), hours(*WHOLE_DAY))
        self.assertEqual(ohlc(out, "2026-12-15"), bar[1:])

    def test_a_bar_from_before_the_defect_is_left_alone(self):
        bar = ("2026-11-06", 75700, 75710, 75700, 75955)
        out = hourly_bars.rebuild(BTC, daily(bar), hours(("2026-11-06 09:00", 75735, 76525, 74875, 75900)))
        self.assertEqual(ohlc(out, "2026-11-06"), bar[1:])

    def test_a_bar_without_hours_is_left_alone(self):
        out = hourly_bars.rebuild(BTC, daily(CUT), hours(("2026-12-17 09:00", 1, 2, 1, 2)))
        self.assertEqual(ohlc(out, "2026-12-15"), CUT[1:])

    def test_the_frame_handed_in_is_not_changed(self):
        frame = daily(MONDAY, CUT)
        hourly_bars.rebuild(BTC, frame, hours(*WHOLE_DAY))
        self.assertEqual(ohlc(frame, "2026-12-15"), CUT[1:])

    def test_a_session_starts_at_six_in_the_evening_before(self):
        out = hourly_bars.rebuild(BTC, daily(MONDAY, CUT), hours(
            ("2026-12-14 17:00", 45300, 49000, 45200, 45275), *WHOLE_DAY))
        self.assertEqual(ohlc(out, "2026-12-15")[:3], (45275, 46140, 43155))

    def test_weekend_hours_belong_to_no_bar(self):
        out = hourly_bars.rebuild(BTC, daily(("2026-12-18", 45600, 46200, 43815, 45680),
                                             ("2026-12-21", 45000, 45185, 44970, 44665)), hours(
            ("2026-12-18 17:00", 45700, 60000, 45700, 45800),       # Friday after the close
            ("2026-12-19 12:00", 45800, 61000, 30000, 46900),
            ("2026-12-20 17:00", 46900, 62000, 46000, 46005),       # Sunday before the open
            ("2026-12-20 18:00", 46005, 46440, 45900, 46000),
            ("2026-12-21 10:00", 46000, 46100, 44450, 45070)))
        self.assertEqual(ohlc(out, "2026-12-21")[:3], (46005, 46440, 44450))

    def test_a_fridays_own_low_counts_beside_its_hours(self):
        # A Friday bar runs a little into the hour after 17:00, which its hours leave out.
        out = hourly_bars.rebuild(BTC, daily(("2026-12-04", 48190, 48500, 47120, 48850)), hours(
            ("2026-12-03 18:00", 53620, 53775, 53000, 53100),
            ("2026-12-04 16:00", 53100, 53200, 47535, 48000),
            ("2026-12-04 17:00", 48000, 48500, 44750, 46000)))
        self.assertEqual(ohlc(out, "2026-12-04")[:3], (53620, 53775, 47120))

    def test_holiday_hours_belong_to_the_next_session(self):
        # Thanksgiving has no daily bar; Friday's opens where Thanksgiving's trading opened.
        out = hourly_bars.rebuild(BTC, daily(("2026-11-27", 59815, 59815, 59750, 59885)), hours(
            ("2026-11-25 18:00", 60155, 61585, 60095, 61015),
            ("2026-11-27 09:00", 61445, 61510, 58810, 59975)))
        self.assertEqual(ohlc(out, "2026-11-27")[:3], (60155, 61585, 58810))

    def test_the_last_settle_printed_into_an_hour_is_no_trade(self):
        # Yahoo stamps the settle into an hour's high or low now and then.
        out = hourly_bars.rebuild(BTC, daily(("2026-11-06", 75735, 76525, 74875, 75955),
                                             ("2026-11-09", 75175, 75220, 75145, 74940)), hours(
            ("2026-11-08 18:00", 74680, 75725, 74600, 75000),
            ("2026-11-09 13:00", 75000, 75955, 73780, 74900)))
        self.assertEqual(ohlc(out, "2026-11-09")[:3], (74680, 75725, 73780))


class WhichSymbolsTest(unittest.TestCase):
    def test_the_bitcoin_future_and_its_contracts(self):
        for symbol in ("BTC=F", "BTCF27.CME", "BTCZ26.CME"):
            self.assertTrue(hourly_bars.needs_hours(symbol, daily(CUT)), symbol)

    def test_no_other_symbol(self):
        for symbol in ("BTC-USD", "ETH=F", "ETHF27.CME", "GC=F", "BTCF27.NYM", ""):
            self.assertFalse(hourly_bars.needs_hours(symbol, daily(CUT)), symbol)

    def test_not_a_contract_that_ended_before_the_defect(self):
        self.assertFalse(hourly_bars.needs_hours(
            "BTCV26.CME", daily(("2026-10-30", 78945, 79125, 76200, 77469))))

    def test_not_an_empty_answer(self):
        self.assertFalse(hourly_bars.needs_hours(BTC, daily(CUT).iloc[0:0]))

    def test_the_hours_are_asked_from_the_evening_before_the_defect(self):
        self.assertEqual(hourly_bars.request_start(BTC, datetime(2026, 12, 26).date()), "2026-11-08")

    def test_never_further_back_than_yahoo_keeps_hours(self):
        self.assertEqual(hourly_bars.request_start(BTC, datetime(2029, 1, 1).date()), "2027-01-04")


class _Ticker:
    """Daily bars for `period`, hourly ones for `start`; `hourly` may be a frame, None (the
    gateway declined) or an exception to raise."""

    def __init__(self, log, symbol, hourly):
        self.log, self.symbol, self.hourly = log, symbol, hourly

    def history(self, period=None, interval="1d", start=None):
        self.log.append((self.symbol, interval))
        if interval == "1d":
            return daily(MONDAY, CUT)
        if isinstance(self.hourly, Exception):
            raise self.hourly
        return self.hourly


class _Pass:
    """A gateway without a budget: every call goes through."""

    def session(self):
        return None

    def call(self, fn, priority=None, default=None):
        return fn()


class GeneratorTest(unittest.TestCase):
    def client(self, hourly):
        self.log = []
        client = fy.YahooFinanceClient()
        client._ticker = lambda symbol: _Ticker(self.log, symbol, hourly)
        p = mock.patch.object(yg, "gateway", lambda: _Pass())
        p.start()
        self.addCleanup(p.stop)
        return client

    def test_the_rows_carry_the_rebuilt_bar(self):
        rows = self.client(hours(*WHOLE_DAY)).chart_history(BTC)
        self.assertEqual({k: rows[-1][k] for k in ("open", "high", "low", "close", "volume")},
                         {"open": 45275, "high": 46140, "low": 43155, "close": 45415, "volume": 1000})

    def test_the_hours_are_asked_once(self):
        client = self.client(hours(*WHOLE_DAY))
        client.chart_history(BTC)
        client.chart_history(BTC)
        self.assertEqual(self.log, [(BTC, "1d"), (BTC, "1h")])

    def test_another_market_is_asked_for_its_daily_bars_only(self):
        self.client(hours(*WHOLE_DAY)).chart_history("ETHF27.CME")
        self.assertEqual(self.log, [("ETHF27.CME", "1d")])

    def test_declined_hours_are_a_declined_answer(self):
        # Yahoo's cut bars on their own would overwrite the whole ones already stored.
        client = self.client(None)
        with self.assertRaises(yg.RateLimitedError):
            client.chart_history(BTC)
        self.assertIsNone(client.cached_history(BTC, "5y"))

    def test_no_hours_on_file_leaves_the_daily_bars(self):
        rows = self.client(hours(*WHOLE_DAY).iloc[0:0]).chart_history(BTC)
        self.assertEqual(rows[-1]["high"], 45220)


class ServerTest(unittest.TestCase):
    def rows(self, symbol, hourly):
        self.log = log = []
        fake = types.ModuleType("yfinance")
        fake.Ticker = lambda s, session=None: _Ticker(log, s, hourly)
        with mock.patch.dict(sys.modules, {"yfinance": fake}), \
                mock.patch.object(yg, "gateway", lambda: _Pass()), \
                mock.patch.object(start, "_eastern_now",
                                  lambda: datetime(2026, 12, 26, 10, tzinfo=start.contract_history_cache._eastern_tz())):
            return start._history_rows(symbol, "5y")

    def test_a_click_gets_the_rebuilt_bar(self):
        rows = self.rows(BTC, hours(*WHOLE_DAY))
        self.assertEqual((rows[-1]["open"], rows[-1]["high"], rows[-1]["low"], rows[-1]["close"]),
                         (45275, 46140, 43155, 45415))

    def test_declined_hours_are_no_answer(self):
        # Empty is never kept, so the next click asks again (_serve_history).
        self.assertEqual(self.rows(BTC, None), [])

    def test_another_market_is_asked_once(self):
        self.rows("ETHF27.CME", None)
        self.assertEqual(self.log, [("ETHF27.CME", "1d")])


if __name__ == "__main__":
    unittest.main()

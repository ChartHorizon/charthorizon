# ── test_last_trade.py ── Stdlib unittest for the "Last trade" close (/api/last-trade).
# Run from app/:  python3 -m unittest test_last_trade -v
# No network: Yahoo's hourly answer is a hand-built frame, the clock is fixed.
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from unittest import mock

import pandas as pd

import contract_history_cache as chc
import start
import yahoo_gateway

# start.py installs the server gateway profile on import; hand the suite a plain one back
# (see dashboard/CLAUDE.md, "Commands").
yahoo_gateway.configure(capacity=20, refill_per_sec=2.0)

NY = "America/New_York"
SYM = "GCG27.CMX"


def hourly(*bars, tz=NY):
    """A yfinance-shaped hourly frame from ("YYYY-MM-DD HH:MM" New York time, close) pairs."""
    idx = pd.DatetimeIndex([pd.Timestamp(t) for t, _ in bars]).tz_localize(NY).tz_convert(tz)
    closes = [c for _, c in bars]
    return pd.DataFrame({"Open": closes, "High": closes, "Low": closes, "Close": closes,
                         "Volume": [1] * len(bars)}, index=idx)


class _Base(unittest.TestCase):
    NOW = datetime(2026, 12, 23, 19, 0)       # Wednesday evening: 12-23 has settled

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, cwd)
        self.requests = []
        self.frame = hourly(("2026-12-22 16:00", 3615.8), ("2026-12-23 16:00", 3641.4))
        test = self

        class Ticker:
            def __init__(self, symbol, session=None):
                self.symbol = symbol

            def history(self, **kw):
                test.requests.append((self.symbol, kw))
                if isinstance(test.frame, Exception):
                    raise test.frame
                return test.frame

        gw = mock.Mock()
        gw.session.return_value = None
        gw.call.side_effect = lambda fn, priority=None, default=None: fn()
        self.set_now(self.NOW)
        for p in (mock.patch.dict(sys.modules, {"yfinance": types.SimpleNamespace(Ticker=Ticker)}),
                  mock.patch.object(yahoo_gateway, "gateway", return_value=gw),
                  mock.patch.object(start, "_eastern_now", side_effect=lambda: self.now)):
            p.start()
            self.addCleanup(p.stop)

    def set_now(self, naive):
        self.now = naive.replace(tzinfo=chc._eastern_tz())

    def closes(self):
        return {r["date"]: r["close"] for r in start.get_last_trades(SYM)["history"]}


class SessionTest(_Base):
    def test_the_last_hourly_bar_of_a_session_is_its_last_trade(self):
        self.frame = hourly(("2026-12-22 13:00", 3607.3), ("2026-12-22 16:00", 3615.8),
                            ("2026-12-23 13:00", 3618.6), ("2026-12-23 16:00", 3641.4))
        self.assertEqual(self.closes(), {"2026-12-22": 3615.8, "2026-12-23": 3641.4})

    def test_from_17_00_new_york_a_bar_opens_the_next_session(self):
        self.frame = hourly(("2026-12-22 16:00", 100.0), ("2026-12-22 17:00", 101.0),
                            ("2026-12-22 18:00", 102.0), ("2026-12-23 09:00", 103.0))
        self.assertEqual(self.closes(), {"2026-12-22": 100.0, "2026-12-23": 103.0})

    def test_sunday_evening_belongs_to_monday(self):
        self.frame = hourly(("2026-12-20 18:00", 100.0), ("2026-12-20 23:00", 101.0))
        self.assertEqual(self.closes(), {"2026-12-21": 101.0})

    def test_the_session_is_new_yorks_whatever_zone_yahoo_answers_in(self):
        self.frame = hourly(("2026-12-22 16:00", 100.0), ("2026-12-22 18:00", 102.0), tz="UTC")
        self.assertEqual(self.closes(), {"2026-12-22": 100.0, "2026-12-23": 102.0})

    def test_the_running_session_is_left_out(self):
        self.set_now(datetime(2026, 12, 23, 14, 0))       # 12-23 has not settled yet
        self.assertEqual(self.closes(), {"2026-12-22": 3615.8})

    def test_a_missing_close_is_skipped(self):
        self.frame = hourly(("2026-12-22 15:00", 100.0), ("2026-12-22 16:00", float("nan")))
        self.assertEqual(self.closes(), {"2026-12-22": 100.0})

    def test_prices_round_by_the_one_rule(self):
        self.frame = hourly(("2026-12-22 16:00", 0.00651234567))
        self.assertEqual(self.closes()["2026-12-22"], yahoo_gateway.round_price(0.00651234567))

    def test_yahoo_is_asked_for_hourly_bars_inside_its_730_day_limit(self):
        self.closes()
        symbol, kw = self.requests[0]
        self.assertEqual((symbol, kw["interval"]), (SYM, "1h"))
        age = (self.now.date() - datetime.strptime(kw["start"], "%Y-%m-%d").date()).days
        self.assertGreater(age, 700)
        self.assertLess(age, 730)


class CacheTest(_Base):
    def test_one_settle_is_asked_for_once(self):
        first = self.closes()
        self.assertEqual(self.closes(), first)
        self.assertEqual(len(self.requests), 1)

    def test_the_next_settle_is_asked_again(self):
        self.closes()
        self.set_now(datetime(2026, 12, 24, 19, 0))
        self.closes()
        self.assertEqual(len(self.requests), 2)

    def test_the_file_does_not_replace_the_contract_history(self):
        path = chc.cache_path(SYM, "5y")
        chc.write_payload(path, {"history": [{"date": "2026-12-23", "close": 3618.6}]})
        self.closes()
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["history"][0]["close"], 3618.6)

    def test_an_empty_answer_is_not_kept(self):
        self.frame = hourly()
        self.assertEqual(self.closes(), {})
        self.assertFalse(os.path.exists(chc.cache_path(SYM, "last_trade")))

    def test_an_empty_refetch_keeps_serving_the_older_file(self):
        first = self.closes()
        self.set_now(datetime(2026, 12, 24, 19, 0))
        self.frame = hourly()
        self.assertEqual(self.closes(), first)

    def test_a_truncated_file_is_asked_again(self):
        path = chc.cache_path(SYM, "last_trade")
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"history": [')
        self.assertEqual(self.closes()["2026-12-23"], 3641.4)


if __name__ == "__main__":
    unittest.main()

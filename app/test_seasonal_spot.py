# ── test_seasonal_spot.py ── Seasonals of a market whose future is too young, read off its spot.
#
# The Russell's, bitcoin's and ether's futures start in 2017 and 2021 at Yahoo, their spot series in
# 1987, 2014 and 2017. `yf_seasonal` (market_config) names the spot series; prices, contracts and
# volume stay the future's. What has to hold:
#   - a spot market's seasonal history is the spot series or nothing, never the future's rows
#   - the stored history says which series it is, so a board written before the switch (or a
#     refresh that failed) is fetched again instead of waiting for the new year
#   - no contract-roll gap is taken out of a series that has no contracts
#
# Run from app/:  python3 -m unittest test_seasonal_spot -v
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import date, datetime
from unittest import mock

import commodity_dashboard as cd
import fetch_yfinance as fy
import fx_rates
import series_utils
import yahoo_gateway as yg
from market_config import COMMODITIES
from test_three_three_log import _cot_series, _seasonal_history

SPOT = {"rty_russell": "^RUT", "bitcoin": "BTC-USD", "ethereum": "ETH-USD"}


def _rows(n, close=50.0):
    return [{"date": f"r{i}", "open": close, "high": close, "low": close, "close": close}
            for i in range(n)]


class SpotConfigTest(unittest.TestCase):
    def test_the_three_young_futures_name_their_spot_series(self):
        self.assertEqual({k: c["yf_seasonal"] for k, c in COMMODITIES.items() if c.get("yf_seasonal")},
                         SPOT)

    def test_each_says_in_words_what_the_chart_is_drawn_from(self):
        for key in SPOT:
            self.assertTrue(COMMODITIES[key].get("seasonal_label"), key)


class SpotFetchTest(unittest.TestCase):
    CFG = {"yf_continuous": "RTY=F", "yf_seasonal": "^RUT"}

    def _fetch(self, cfg, answer, fallback=None):
        asked = []

        def chart_history(symbol, period="5y", quiet=False):
            asked.append((symbol, period))
            if isinstance(answer, Exception):
                raise answer
            return answer
        with mock.patch.object(fy._yf_client, "chart_history", chart_history, create=True):
            return fy.fetch_seasonal_price_history(cfg, fallback), asked

    def test_the_spot_series_is_asked_for(self):
        rows, asked = self._fetch(self.CFG, _rows(300), fallback=_rows(5000, close=1.0))
        self.assertEqual(asked, [("^RUT", "max")])
        self.assertEqual({r["close"] for r in rows}, {50.0})

    def test_a_failed_spot_fetch_is_not_answered_with_the_futures_rows(self):
        for answer in ([], _rows(20), yg.RateLimitedError("declined")):
            with self.subTest(answer=type(answer).__name__):
                rows, _ = self._fetch(self.CFG, answer, fallback=_rows(5000, close=1.0))
                self.assertEqual(rows, [])

    def test_a_day_that_moves_and_reverts_stays_in_a_spot_series(self):
        # Ether on 2022-11-09: -17 % and +18 % the day after. In a future's series that is a bad print.
        rows = _rows(300)
        rows[150] = dict(rows[150], close=41.5)
        self.assertEqual(len(self._fetch(self.CFG, rows)[0]), 300)
        self.assertEqual(len(self._fetch({"yf_continuous": "GC=F"}, rows)[0]), 299)

    def test_a_market_without_a_spot_series_keeps_its_future(self):
        rows, asked = self._fetch({"yf_continuous": "GC=F"}, _rows(20), fallback=_rows(400, close=1.0))
        self.assertEqual(asked, [("GC=F", "max")])
        self.assertEqual(len(rows), 400)


class SpotDueTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def _due(self, wanted, year, stored):
        cc = {"seasonal_history": [{"date": f"{year}-06-01", "close": 1.0}]}
        if stored:
            cc["seasonal_symbol"] = stored
        with open(os.path.join(self.dir, "data_indices.json"), "w", encoding="utf-8") as f:
            json.dump({"rty_russell": {"continuous_contract": cc}}, f)
        with mock.patch.object(fy, "_existing_seasonal_years", None):
            return fy._should_refresh_seasonal("rty_russell", self.dir, symbol=wanted)

    def test_a_history_of_another_series_is_due_at_once(self):
        year = date.today().year
        self.assertTrue(self._due("^RUT", year, None))       # a board from before the switch
        self.assertTrue(self._due(None, year, "^RUT"))       # and back
        self.assertFalse(self._due("^RUT", year, "^RUT"))
        self.assertFalse(self._due(None, year, None))

    def test_the_yearly_fetch_waits_for_a_settled_session_of_the_new_year(self):
        # Until then Yahoo has nothing newer to give, and every run asked for all of it again.
        for clock, due in ((datetime(2027, 1, 1, 9, 0), False), (datetime(2027, 1, 4, 17, 0), False),
                           (datetime(2027, 1, 4, 18, 0), True), (datetime(2027, 6, 1, 9, 0), True)):
            with mock.patch.object(series_utils, "_eastern_now", lambda: clock):
                self.assertEqual(self._due("^RUT", 2026, "^RUT"), due, clock)


class SpotBoardTest(unittest.TestCase):
    """generate_html on the Russell: which seasonal history is written, and what it is called."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, cwd)

        def mark_all(key, cfg, rows):
            return [dict(r, roll=True) for r in rows]
        for target, name, value in ((fx_rates, "fetch_fx_rates", lambda *_: {}),
                                    (fy, "_existing_seasonal_years", None),
                                    (cd, "mark_seasonal_roll_days", mark_all),
                                    (cd, "_write_refresh_progress", lambda **kw: None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def _board(self, fresh, stored=None, stored_symbol=None, key="rty_russell"):
        """The written continuous contract after a run that fetched `fresh` over `stored`."""
        cfg = dict(COMMODITIES[key])
        slug = cd._slug(cfg["category"])
        if stored is not None:
            cc = {"history": [], "seasonal_history": stored}
            if stored_symbol:
                cc["seasonal_symbol"] = stored_symbol
            os.makedirs("ff_data", exist_ok=True)
            with open(os.path.join("ff_data", f"data_{slug}.json"), "w", encoding="utf-8") as f:
                json.dump({key: {"category": cfg["category"], "contracts": [],
                                 "continuous_contract": cc}}, f)
        history = [dict(r, open=r["close"], high=r["close"], low=r["close"], volume=1000)
                   for r in _seasonal_history()[-520:]]
        with contextlib.redirect_stdout(io.StringIO()):
            cd.generate_html({key: {
                "config": cfg, "contracts": [],
                "continuous_contract": {"history": history, "seasonal_history": fresh,
                                        "total_volume_series": []},
                "cot_series": _cot_series(history[-1]["date"]), "calendar_spread_series": []}})
        with open(os.path.join("ff_data", f"data_{slug}.json"), encoding="utf-8") as f:
            return json.load(f)[key]["continuous_contract"]

    def _rolled(self, cc):
        return any(r.get("roll") for r in cc["seasonal_history"])

    def test_spot_replaces_the_futures_history_however_long_that_is(self):
        fresh, stored = _seasonal_history(years=8), _seasonal_history(years=20)
        cc = self._board(fresh, stored)
        self.assertEqual(len(cc["seasonal_history"]), len(fresh))
        self.assertEqual(cc["seasonal_symbol"], "^RUT")
        self.assertEqual(cc["seasonal_label"], COMMODITIES["rty_russell"]["seasonal_label"])

    def test_stored_spot_is_kept_and_stays_named(self):
        stored = _seasonal_history(years=20)
        for fresh in ([], _seasonal_history(years=8)):       # not due / came back shredded
            with self.subTest(fresh=len(fresh)):
                cc = self._board(fresh, stored, stored_symbol="^RUT")
                self.assertEqual(len(cc["seasonal_history"]), len(stored))
                self.assertEqual(cc["seasonal_symbol"], "^RUT")
                self.assertFalse(self._rolled(cc))

    def test_spot_carries_no_roll_days(self):
        self.assertFalse(self._rolled(self._board(_seasonal_history(years=8))))

    def test_the_futures_rows_are_never_called_spot(self):
        # The spot fetch failed: the stored history of the future, or on a first run its price
        # history, stands in, unnamed, so that the next refresh asks for the spot series again.
        for stored in (_seasonal_history(years=8), None):
            with self.subTest(stored=bool(stored)):
                cc = self._board([], stored)
                self.assertTrue(cc["seasonal_history"])
                self.assertNotIn("seasonal_symbol", cc)
                self.assertNotIn("seasonal_label", cc)
                self.assertTrue(self._rolled(cc))

    def test_other_markets_are_untouched(self):
        cc = self._board(_seasonal_history(years=8), key="gold")
        self.assertNotIn("seasonal_symbol", cc)
        self.assertTrue(self._rolled(cc))


if __name__ == "__main__":
    unittest.main()

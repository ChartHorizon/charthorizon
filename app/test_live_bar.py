"""Which live quote becomes a candle, and which one (liveQuoteFor, liveBarOHLC in web/chart.js).

A session that is already drawn as its settled bar is over: the quote dated on that day carries its
last trade, not the settlement, and may not touch the bar. Run in node, so skipped without it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest

CHART_JS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "chart.js")
NODE = shutil.which("node")


def _function(name):
    with open(CHART_JS, encoding="utf-8") as fh:
        return re.search(r"^function %s\(.*?^}" % name, fh.read(), re.S | re.M).group(0)


def _node(source, *args):
    """`source` run in node with `args` as the array `a`; what it returns."""
    out = subprocess.run(
        [NODE, "-e", "const a = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
                     "console.log(JSON.stringify((() => {" + source + "})()));"],
        input=json.dumps(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        universal_newlines=True, timeout=60)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


def live_bar(quote):
    bar = _node(_function("liveBarOHLC") + "\nreturn liveBarOHLC(a[0]);", quote)
    return bar["open"], bar["high"], bar["low"], bar["close"]


def quote_for(quote, history):
    """liveQuoteFor: the quote when it is worth a candle on `history`, else None."""
    return _node("const liveQuotes = { X: a[0] };\n" + _function("liveQuoteFor")
                 + "\nreturn liveQuoteFor('X', a[1]);", quote, history)


def injected(quote, history):
    """injectLivePoint on the daily chart."""
    return _node("const liveQuotes = { X: a[0] }, chartState = { interval: 'daily' };\n"
                 "const document = { body: { classList: { contains: () => false } } };\n"
                 "const intervalKeyFn = () => null;\n"
                 + _function("liveQuoteFor") + _function("liveBarOHLC") + _function("injectLivePoint")
                 + "\nreturn injectLivePoint(a[1], 'X', a[1]);", quote, history)


@unittest.skipUnless(NODE, "node is not installed")
class LiveQuoteTest(unittest.TestCase):
    THURSDAY = {"date": "2026-12-31", "open": 3537.4, "high": 3606.0, "low": 3519.4, "close": 3596.7}
    LAST_TRADE = {"day": "2026-12-31", "price": 3588.9, "open": 3537.4, "high": 3606.0, "low": 3519.4}
    PRICE_ONLY = {"day": "2026-12-31", "price": 3588.9, "open": None, "high": None, "low": None}

    def test_a_settled_bar_keeps_its_settle(self):
        # Gold on 2027-01-01: the head said "Settled" over the last trade, 3588.9 for 3596.7.
        for quote in (self.LAST_TRADE, self.PRICE_ONLY):
            self.assertEqual(injected(quote, [self.THURSDAY]), [self.THURSDAY])

    def test_an_older_quote_is_left_out(self):
        self.assertIsNone(quote_for(dict(self.LAST_TRADE, day="2026-12-30"), [self.THURSDAY]))

    def test_the_session_after_the_settled_one_gets_its_candle(self):
        monday = dict(self.LAST_TRADE, day="2027-01-04")
        bars = injected(monday, [self.THURSDAY])
        self.assertEqual(bars[0], self.THURSDAY)
        self.assertEqual((bars[1]["date"], bars[1]["close"], bars[1]["__live"]), ("2027-01-04", 3588.9, True))

    def test_a_price_without_high_and_low_opens_no_candle(self):
        # Once a session is over Yahoo can clear them. The price alone is one flat dash.
        self.assertIsNone(quote_for(self.PRICE_ONLY, [{"date": "2026-12-30"}]))

    def test_a_missing_open_alone_does_not_cost_the_candle(self):
        quote = dict(self.LAST_TRADE, open=None)
        self.assertEqual(quote_for(quote, [{"date": "2026-12-30"}]), quote)


@unittest.skipUnless(NODE, "node is not installed")
class LiveBarTest(unittest.TestCase):
    def test_it_is_the_quotes_own(self):
        quote = {"open": 45025, "high": 45220, "low": 44500, "price": 44600}
        self.assertEqual(live_bar(quote), (45025, 45220, 44500, 44600))

    def test_a_missing_open_falls_back_to_the_price(self):
        self.assertEqual(live_bar({"open": None, "high": 45220, "low": 44500, "price": 44600}),
                         (44600, 45220, 44500, 44600))

    def test_the_price_is_never_outside_the_bar(self):
        self.assertEqual(live_bar({"open": 45025, "high": 45220, "low": 44500, "price": 44400}),
                         (45025, 45220, 44400, 44400))


if __name__ == "__main__":
    unittest.main()

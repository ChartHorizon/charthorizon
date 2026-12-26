"""The live candle over a session that has already settled (liveBarOHLC in web/chart.js).

A quote dated on the day of the last settled bar replaces that bar on screen. Its open, high and
low may then only add to the settled ones: after the close Yahoo's quote can carry the last
minutes of the session alone. Run in node, so skipped without it.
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
SETTLED = {"date": "2026-12-15", "open": 45275, "high": 46140, "low": 43155, "close": 45415}


def live_bar(quote, settled=None):
    with open(CHART_JS, encoding="utf-8") as fh:
        found = re.search(r"^function liveBarOHLC\(.*?^}", fh.read(), re.S | re.M)
    out = subprocess.run(
        [NODE, "-e", found.group(0) + "\nconst a = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
                                      "console.log(JSON.stringify(liveBarOHLC(a[0], a[1])));"],
        input=json.dumps([quote, settled]), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        universal_newlines=True, timeout=60)
    if out.returncode:
        raise AssertionError(out.stderr)
    bar = json.loads(out.stdout)
    return bar["open"], bar["high"], bar["low"], bar["close"]


@unittest.skipUnless(NODE, "node is not installed")
class LiveBarTest(unittest.TestCase):
    def test_a_settled_session_keeps_its_open_high_and_low(self):
        quote = {"day": "2026-12-15", "open": 44850, "high": 45220, "low": 44850, "price": 45025}
        self.assertEqual(live_bar(quote, SETTLED), (45275, 46140, 43155, 45025))

    def test_a_quote_that_went_further_still_widens_it(self):
        quote = {"day": "2026-12-15", "open": 45275, "high": 46500, "low": 43000, "price": 46400}
        self.assertEqual(live_bar(quote, SETTLED), (45275, 46500, 43000, 46400))

    def test_a_new_session_is_the_quotes_own(self):
        quote = {"day": "2026-12-16", "open": 45025, "high": 45220, "low": 44500, "price": 44600}
        self.assertEqual(live_bar(quote, SETTLED), (45025, 45220, 44500, 44600))

    def test_without_a_settled_bar(self):
        self.assertEqual(live_bar({"day": "2026-12-16", "price": 44600}), (44600, 44600, 44600, 44600))


if __name__ == "__main__":
    unittest.main()

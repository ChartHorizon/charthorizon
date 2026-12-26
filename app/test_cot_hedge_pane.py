"""The COT Hedging pane reads every report as the screener did on that day.

The Weekly Outlook, Futures and Charts draw each CFTC report against the midpoint of the window up
to it (cotHedgeRows in web/core.js): 6 months, on Futures and Charts also a year. screener.py's
`_screener_cot_hedge_signal` is the same read for the newest report. Run in node, so skipped
without it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest
from datetime import date, timedelta

from screener import _screener_cot_hedge_position, _screener_cot_hedge_signal

APP = os.path.dirname(os.path.abspath(__file__))
CORE_JS = os.path.join(APP, "web", "core.js")
NODE = shutil.which("node")

# core.js as a whole needs a page; these pieces do not.
PIECES = (r"^const COT_HEDGE_WINDOW_DAYS = .*?$",
          r"^function cotNetOf\(.*?^}", r"^function cotHedgeWindow\(.*?^}",
          r"^function cotHedgeLevels\(.*?^}", r"^function cotHedgeAt\(.*?^}",
          r"^function cotHedgeRows\(.*?^}")
RUN = """
const { series, days } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
console.log(JSON.stringify(cotHedgeRows(series, () => true, days).map((row, i) => {
  const net = cotNetOf(row), lv = cotHedgeAt(series, i, days), flat = lv.min === lv.max;
  return [flat ? 'neutral' : net >= row.mid ? 'bullish' : 'bearish',
          flat ? null : Math.round((net - lv.min) / (lv.max - lv.min) * 1000) / 1000];
})));
"""


def pane_reads(series, tz, days):
    with open(CORE_JS, encoding="utf-8") as fh:
        source = fh.read()
    found = [re.search(piece, source, re.S | re.M) for piece in PIECES]
    missing = [piece for piece, match in zip(PIECES, found) if not match]
    if missing:
        raise AssertionError("not in core.js: %s" % missing)
    out = subprocess.run([NODE, "-e", "\n".join(m.group(0) for m in found) + RUN],
                         input=json.dumps({"series": series, "days": days}), env=dict(os.environ, TZ=tz),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


def reports(nets, first=date(2025, 1, 7), step=7):
    return [{"date": (first + timedelta(days=step * i)).isoformat(), "cot_net": net}
            for i, net in enumerate(nets)]


@unittest.skipUnless(NODE, "node is not installed")
class CotHedgePaneTest(unittest.TestCase):
    def check(self, series, days=182):
        # The side and the place in the window: the side alone hides a report the window lost.
        want = []
        for i in range(len(series)):
            place = _screener_cot_hedge_position(series[:i + 1], days)
            want.append([_screener_cot_hedge_signal(series[:i + 1], days), place and round(place, 3)])
        # Zones on both sides of UTC, each with a summer time: 182 days are exactly 26 weekly
        # reports, so an hour's shift drops the oldest one from the window.
        for tz in ("UTC", "Europe/Berlin", "America/New_York", "Australia/Sydney"):
            with self.subTest(tz=tz):
                got = pane_reads(series, tz, days)
                self.assertEqual([g[0] for g in got], [w[0] for w in want])
                for row, g, w in zip(series, got, want):
                    if w[1] is None:
                        self.assertIsNone(g[1], row)
                    else:
                        self.assertAlmostEqual(g[1], w[1], delta=0.0011, msg=row)

    def test_every_report_is_read_against_its_own_six_months(self):
        # A long rise, then a long fall: against one midpoint for all, the rise would be bearish.
        self.check(reports(list(range(0, 520, 10)) + list(range(520, 0, -10))))

    def test_the_report_exactly_182_days_back_counts_in_every_time_zone(self):
        # The oldest report of each window is its low, so dropping it moves the midpoint.
        self.check(reports([(i * 37) % 101 for i in range(110)]))

    def test_the_one_year_window_of_futures_and_charts(self):
        self.check(reports([(i * 37) % 101 for i in range(160)]), days=365)

    def test_a_flat_or_single_report_is_neutral(self):
        self.check(reports([5, 5, 5]))


if __name__ == "__main__":
    unittest.main()

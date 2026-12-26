"""Trading hours in the chart heads (web/sessions.js): run in node, so skipped without it."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest

from market_config import COMMODITIES

APP = os.path.dirname(os.path.abspath(__file__))
SESSIONS_JS = os.path.join(APP, "web", "sessions.js")
NODE = shutil.which("node")

HARNESS = """
const fs = require('fs'), vm = require('vm');
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
const asked = JSON.parse(fs.readFileSync(0, 'utf8'));
const ny = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', hourCycle: 'h23',
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
const at = ms => { const p = {}; ny.formatToParts(ms).forEach(x => { p[x.type] = x.value; });
  return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}`; };
console.log(JSON.stringify(asked.map(([key, day, time]) => {
  const s = marketSession(key, zonedTime(day, time, 'America/New_York'));
  return s && [s.open ? 'open' : 'closed', at(s.since), at(s.until), s.holiday];
})));
"""


def sessions(asked):
    """[(market, 'YYYY-MM-DD HH:MM' in New York)] -> [[state, since, until, holiday]], New York too."""
    out = subprocess.run([NODE, "-e", HARNESS, SESSIONS_JS],
                         input=json.dumps([[key] + when.split(" ") for key, when in asked]),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class MarketHoursTest(unittest.TestCase):
    def check(self, cases):
        got = sessions([(key, when) for key, when, _ in cases])
        for (key, when, want), have in zip(cases, got):
            with self.subTest(market=key, at=when):
                self.assertEqual(have, list(want))

    def test_a_regular_week(self):
        self.check([
            ("nq_nasdaq", "2026-12-09 12:00", ("open", "2026-12-08 18:00", "2026-12-09 17:00", None)),
            ("nq_nasdaq", "2026-12-09 17:00", ("closed", "2026-12-09 17:00", "2026-12-09 18:00", None)),
            ("gold", "2026-12-12 12:00", ("closed", "2026-12-11 17:00", "2026-12-13 18:00", None)),
            ("corn", "2026-12-09 09:00", ("closed", "2026-12-09 08:45", "2026-12-09 09:30", None)),
            ("corn", "2026-12-09 10:00", ("open", "2026-12-09 09:30", "2026-12-09 14:20", None)),
            ("live_cattle", "2026-12-09 20:00", ("closed", "2026-12-09 14:05", "2026-12-10 09:30", None)),
            ("class_iii_milk", "2026-12-11 12:00", ("open", "2026-12-10 18:00", "2026-12-11 14:55", None)),
            ("cotton", "2026-12-09 22:00", ("open", "2026-12-09 21:00", "2026-12-10 14:20", None)),
            ("usdx", "2026-12-13 19:00", ("open", "2026-12-13 18:00", "2026-12-14 17:00", None)),
            ("usdx", "2026-12-14 19:00", ("closed", "2026-12-14 17:00", "2026-12-14 20:00", None)),
        ])

    def test_crypto_pauses_on_saturday_only_and_trades_through_holidays(self):
        self.check([
            ("bitcoin", "2026-12-25 12:00", ("open", "2026-12-19 05:00", "2026-12-26 03:00", None)),
            ("ethereum", "2026-12-26 04:00", ("closed", "2026-12-26 03:00", "2026-12-26 05:00", None)),
            ("bitcoin", "2026-12-26 10:00", ("open", "2026-12-26 05:00", "2027-01-02 03:00", None)),
        ])

    def test_softs_open_by_the_london_clock(self):
        # Europe left summer time on 2026-10-25, New York on 11-01; in spring it is 03-08 and 03-29.
        self.check([
            ("coffee", "2026-10-20 10:00", ("open", "2026-10-20 04:15", "2026-10-20 13:30", None)),
            ("coffee", "2026-10-28 10:00", ("open", "2026-10-28 05:15", "2026-10-28 13:30", None)),
            ("sugar", "2026-03-10 10:00", ("open", "2026-03-10 04:30", "2026-03-10 13:00", None)),
            ("cocoa", "2026-12-09 10:00", ("open", "2026-12-09 04:45", "2026-12-09 13:30", None)),
        ])

    def test_christmas_and_new_year(self):
        self.check([
            ("nq_nasdaq", "2026-12-26 10:00", ("closed", "2026-12-24 13:15", "2026-12-27 18:00", "Christmas")),
            ("gold", "2026-12-26 10:00", ("closed", "2026-12-24 13:45", "2026-12-27 18:00", "Christmas")),
            ("corn", "2026-12-26 10:00", ("closed", "2026-12-24 13:05", "2026-12-27 20:00", "Christmas")),
            ("sugar", "2026-12-26 10:00", ("closed", "2026-12-24 13:00", "2026-12-28 07:30", "Christmas")),
            ("cotton", "2025-12-26 09:00", ("open", "2025-12-26 07:30", "2025-12-26 14:20", "Christmas")),
            ("nq_nasdaq", "2027-01-01 12:00", ("closed", "2026-12-31 17:00", "2027-01-03 18:00", "New Year")),
            # Christmas 2027 is a Saturday: the Friday is shut, the 23rd trades to the regular close.
            ("es_sp500", "2027-12-24 12:00", ("closed", "2027-12-23 17:00", "2027-12-26 18:00", "Christmas")),
            # New Year's Day 2028 is a Saturday and not made up for.
            ("es_sp500", "2027-12-31 12:00", ("open", "2027-12-30 18:00", "2027-12-31 17:00", None)),
        ])

    def test_holidays_that_only_shorten_the_day(self):
        self.check([
            ("es_sp500", "2027-01-18 12:00", ("open", "2027-01-17 18:00", "2027-01-18 13:00", "MLK Day")),
            ("es_sp500", "2027-01-18 14:00", ("closed", "2027-01-18 13:00", "2027-01-18 18:00", "MLK Day")),
            ("wti_crude", "2027-01-18 14:00", ("open", "2027-01-17 18:00", "2027-01-18 14:30", "MLK Day")),
            ("eur_fx", "2027-01-18 14:00", ("open", "2027-01-17 18:00", "2027-01-18 17:00", None)),
            ("corn", "2027-01-18 12:00", ("closed", "2027-01-15 14:20", "2027-01-18 20:00", "MLK Day")),
            ("coffee", "2027-01-18 12:00", ("closed", "2027-01-15 13:30", "2027-01-19 04:15", "MLK Day")),
            ("gold", "2027-06-18 14:00", ("closed", "2027-06-18 13:00", "2027-06-20 18:00", "Juneteenth")),
            ("corn", "2027-07-05 22:00", ("closed", "2027-07-02 14:20", "2027-07-06 09:30", "July 4")),
            ("cotton", "2026-11-27 07:00", ("closed", "2026-11-25 14:20", "2026-11-27 08:00", "Thanksgiving")),
            ("usdx", "2026-11-26 12:00", ("open", "2026-11-25 20:00", "2026-11-26 13:15", "Thanksgiving")),
            ("nq_nasdaq", "2027-03-26 12:00", ("closed", "2027-03-25 17:00", "2027-03-28 18:00", "Good Friday")),
            ("sugar", "2026-08-31 08:00", ("open", "2026-08-31 07:30", "2026-08-31 13:00", "UK holiday")),
        ])

    def test_an_unknown_market_has_no_box(self):
        self.assertEqual(sessions([("no_such_market", "2026-12-09 12:00")]), [None])


class EveryMarketHasHoursTest(unittest.TestCase):
    def test_the_board_and_the_schedule_name_the_same_markets(self):
        with open(SESSIONS_JS, encoding="utf-8") as fh:
            body = fh.read().split("const MARKET_SESSION_GROUP = {", 1)[1].split("};", 1)[0]
        self.assertEqual(set(re.findall(r"(\w+): '", body)), set(COMMODITIES))


if __name__ == "__main__":
    unittest.main()

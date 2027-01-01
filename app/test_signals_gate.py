"""Signals are shown only when they are final.

A start shows the stored board at once and a background refresh replaces it twice: with the first
pass, whose term structure is mostly still the stored one, and with the complete board. Until that
last one is on the page no score is drawn; a bar with the run's progress stands in its place.

The generator marks a complete board (`complete` in config.js), dates every signal row (`as_of`)
and says whether a COT report is missing (`cotDue`); the status names the last settled session
(`settled_eod`); web/signals.js decides from those. No network; the page's half runs in node and is
skipped without it.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from datetime import date, timedelta
from unittest import mock

import commodity_dashboard as cd
import screener
import start
from test_focus_market import FOCUS, _FocusBase, _js, _node_async
from test_live_bar import NODE, _node

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def _config():
    with open(os.path.join("ff_data", "config.js"), encoding="utf-8") as f:
        raw = f.read()
    return json.loads(raw[raw.index("{"):raw.rindex("}") + 1])


# ── what the generator and the server say about a board ─────────────────────────────────────

class RowDateTest(unittest.TestCase):
    """`as_of`: the session the term structure was read from, the one signal that moves daily."""

    def row(self, history_end, spread_end):
        mk = {"display_name": "X", "contracts": [{"last": 2.0}, {"last": 1.0}],
              "continuous_contract": {"history": [{"date": history_end, "close": 1.0}]
                                      if history_end else []},
              "calendar_spread_series": [{"date": spread_end, "spread": 0.5}] if spread_end else []}
        return screener.build_screener_summary({"Energy": {"x": mk}})[0]["as_of"]

    def test_the_spread_dates_the_row(self):
        # Also ahead of the price history: =F of cotton and cocoa can lag a week behind the
        # single contracts the spread is built from.
        self.assertEqual(self.row("2026-12-30", "2026-12-31"), "2026-12-31")
        self.assertEqual(self.row("2026-12-31", "2026-12-30"), "2026-12-30")

    def test_without_a_usable_spread_the_last_bar_does(self):
        self.assertEqual(self.row("2026-12-31", None), "2026-12-31")
        self.assertEqual(self.row("2026-12-31", "2026-12-01"), "2026-12-31")     # too old to count

    def test_without_either_it_says_nothing(self):
        self.assertIsNone(self.row(None, None))


class CompleteBoardTest(_FocusBase):
    def write(self, **kw):
        dataset = self.run_focus(on_focus=None)
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(cd.fx_rates, "fetch_fx_rates", lambda *_: None):
            cd.generate_html(dataset, **kw)
        return _config()

    def test_only_the_complete_board_says_so(self):
        first = self.write(first_pass=True)
        self.assertIs(first["complete"], False)
        self.assertNotIn("cotDue", first)
        self.assertIs(self.write()["complete"], True)

    def test_a_missing_cot_report_is_named(self):
        def board(*days):
            return {"Energy": {str(i): {"cot_series": [{"date": d}] if d else []}
                               for i, d in enumerate(days)}}
        released = lambda day: mock.patch.object(
            cd, "_latest_released_cot_report", lambda now=None: (date(2026, 12, 30), day))
        with released(date(2026, 12, 28)):
            self.assertFalse(cd._cot_report_missing(board("2026-12-28", "2026-12-23")))
            self.assertTrue(cd._cot_report_missing(board("2026-12-23", None)))
            self.assertTrue(cd._cot_report_missing(board(None)))
        with released(None):
            self.assertFalse(cd._cot_report_missing(board(None)))


class FocusSignalsTest(_FocusBase):
    def test_the_stamp_says_whether_the_signals_came_along(self):
        entry = self.run_focus(on_focus=None)[FOCUS]
        with contextlib.redirect_stdout(io.StringIO()):
            cd.write_focus_markets({FOCUS: entry})
            self.assertIs(self.progress()["focus_signals"], True)
            with open(os.path.join("ff_data", "screener.json"), "w", encoding="utf-8") as f:
                f.write("{")
            cd.write_focus_markets({FOCUS: entry})
        self.assertIs(self.progress()["focus_signals"], False)


class StatusSettleTest(unittest.TestCase):
    def test_the_status_names_the_settled_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                status = start.refresh_status_payload()
            finally:
                os.chdir(cwd)
        self.assertEqual(status["settled_eod"], start._latest_settled_eod_date().isoformat())

    def test_the_status_answers_without_it(self):
        with mock.patch.object(start, "_latest_settled_eod_date", side_effect=ImportError):
            self.assertIn("state", start.refresh_status_payload())


# ── what the page makes of it ───────────────────────────────────────────────────────────────

READY = {"state": "done", "data_version": "V2", "settled_eod": "2026-12-31"}
BOARD = {"genDate": "Dec 31, 2026", "complete": True}


@unittest.skipUnless(NODE, "node is not installed")
class _PageBase(unittest.TestCase):
    def page(self, expression, status=READY, config=BOARD, applied="V2", focus="", rows=(),
             card=False):
        """`expression` over web/signals.js, with the page's state around it."""
        with open(os.path.join(WEB, "signals.js"), encoding="utf-8") as fh:
            source = fh.read()
        with open(os.path.join(WEB, "core.js"), encoding="utf-8") as fh:
            months = re.search(r"^const _BOARD_MONTHS = .*?;$", fh.read(), re.S | re.M).group(0)
        return _node(
            "const window = { __CONFIG__: a[1] };\n"
            "const document = { querySelectorAll: () => [] };\n"
            "let _appliedDataVersion = a[2], screenerData = a[4];\n"
            "const _isCardMode = () => a[5];\n" + months + "\n"
            + _js("core.js", "parseBoardDay") + source
            + "\n_signalStatus = a[0]; _shownFocusVersion = a[3];\nreturn " + expression + ";",
            status, config, applied, focus, list(rows), card)


class GateTest(_PageBase):
    def state(self, **kw):
        return self.page("signalsGate().state", **kw)

    def test_nothing_is_shown_before_the_first_status(self):
        self.assertEqual(self.state(status=None), "checking")

    def test_a_running_refresh_locks_whatever_the_board_says(self):
        for config in (BOARD, dict(BOARD, complete=False), {}):
            self.assertEqual(self.state(status=dict(READY, state="running"), config=config),
                             "checking")

    def test_a_finished_run_opens_once_it_is_on_the_page(self):
        self.assertEqual(self.state(applied="V1"), "checking")
        self.assertEqual(self.state(applied="V2"), "ready")

    def test_a_run_that_died_after_its_first_pass_stays_locked(self):
        half = dict(BOARD, complete=False)
        for state in ("error", "idle"):      # the run failed, or its process is gone
            self.assertEqual(self.state(status={"state": state}, config=half), "failed")

    def test_a_failed_run_leaves_a_complete_board_usable(self):
        self.assertEqual(self.state(status={"state": "error"}), "ready")

    def test_files_from_before_the_marks(self):
        gate = self.page("signalsGate()", status={"state": "done", "data_version": "V2"},
                         config={"genDate": "Dec 31, 2026"})
        self.assertEqual((gate["state"], gate["behind"]), ("ready", False))
        self.assertFalse(self.page("signalRowBehind({ key: 'x' })"))

    def test_a_board_behind_the_settle_is_dated(self):
        gate = self.page("signalsGate()", config=dict(BOARD, genDate="Dec 30, 2026"))
        self.assertEqual((gate["state"], gate["day"], gate["settled"], gate["behind"]),
                         ("ready", "2026-12-30", "2026-12-31", True))
        self.assertFalse(self.page("signalsGate().behind"))

    def test_a_card_is_never_locked(self):
        self.assertEqual(self.state(status=None, card=True), "ready")
        self.assertFalse(self.page("signalsGate().behind", card=True,
                                   config=dict(BOARD, genDate="Dec 30, 2026")))

    def test_a_market_behind_the_board(self):
        behind = lambda day: self.page("signalRowBehind({ as_of: %s })" % json.dumps(day))
        self.assertTrue(behind("2026-12-30"))
        self.assertFalse(behind("2026-12-31"))
        self.assertFalse(behind(None))


class FocusReadyTest(_PageBase):
    """The markets on screen are final as soon as the run has written them, ahead of the board."""
    RUN = {"state": "running", "focus_keys": ["silver", "gold"], "focus_version": "F1", "focus_signals": True,
           "first_pass_version": None, "settled_eod": "2026-12-31"}
    ROW = {"key": "gold", "as_of": "2026-12-31"}

    def ready(self, key="gold", focus="F1", row=None, applied="V1", **status):
        return self.page("marketSignalsReady(%s)" % json.dumps(key), applied=applied, focus=focus,
                         status=dict(self.RUN, **status), rows=[dict(self.ROW, **(row or {}))])

    def test_it_opens_ahead_and_alone(self):
        self.assertTrue(self.ready())
        self.assertFalse(self.ready(key="corn"))
        self.assertFalse(self.ready(focus_keys=None))

    def test_not_before_its_row_is_on_the_page(self):
        self.assertFalse(self.ready(focus=""))
        self.assertFalse(self.ready(focus="F0"))             # an earlier run's

    def test_a_page_opened_on_the_first_pass_has_it(self):
        self.assertTrue(self.ready(focus="", first_pass_version="P1", applied="P1"))
        self.assertFalse(self.ready(focus="", first_pass_version="P1", applied="V1"))

    def test_not_without_its_signals_or_behind_the_settle(self):
        self.assertFalse(self.ready(focus_signals=False))
        self.assertFalse(self.ready(row={"as_of": "2026-12-30"}))
        self.assertFalse(self.ready(row={"as_of": None}))

    def test_an_open_board_opens_every_market(self):
        self.assertTrue(self.page("marketSignalsReady('corn')"))
        self.assertFalse(self.page("marketSignalsReady('gold')", status={"state": "error"},
                                   config=dict(BOARD, complete=False)))


class ProgressTest(_PageBase):
    def test_the_bar_only_moves_forward(self):
        run = {"state": "running", "total": 39, "done": 0, "phase": None}
        steps = [None, run, dict(run, phase="focus", current="Gold"),
                 dict(run, phase="fronts", fronts_done=0, fronts_total=76, done=1),
                 dict(run, phase="fronts", fronts_done=76, fronts_total=76, done=1),
                 dict(run, phase="rest", done=1), dict(run, phase="rest", done=22),
                 dict(run, phase="rest", done=39), {"state": "done", "data_version": "V2"}]
        got = [self.page("signalsProgress(a[0])", status=s) for s in steps]
        pcts = [g["pct"] for g in got]
        self.assertEqual(pcts, sorted(pcts))
        self.assertEqual((pcts[0], pcts[-1]), (0, 100))
        self.assertEqual(got[2]["text"], "Loading Gold first")
        several = self.page("signalsProgress(a[0])", status=dict(run, phase="focus", current=None))
        self.assertEqual(several["text"], "Loading your markets first")
        self.assertEqual(got[3]["text"], "Front months: 0 of 76")
        self.assertEqual(got[6]["text"], "22 of 39 markets checked")
        self.assertEqual(got[7]["text"], "Building the board")


@unittest.skipUnless(NODE, "node is not installed")
class PollTest(unittest.TestCase):
    """refresh.js hands every status to the gate and cannot leave it locked for good."""

    def poll(self, answer):
        """One pollRefreshStatus over `answer` (None: the server does not answer)."""
        return _node_async(
            "const log = [], timers = [];\n"
            "let _refreshPollTimer = null, _refreshPollBusy = false, _refreshPollAgain = false;\n"
            "let _refreshWasRunning = false, liveRefreshRunning = false, _refreshDoneFade = null;\n"
            "let _lastRefreshFinishedAt = '', _appliedFinishedAt = '', _appliedGenDate = '';\n"
            "let _appliedDataVersion = 'V1', _appliedFocusVersion = '';\n"
            "const REFRESH_POLL_IDLE_MS = 60000, REFRESH_POLL_RUNNING_MS = 1000, "
            "REFRESH_POLL_RETRY_MS = 3000;\n"
            "const fetch = async () => { if (!a[0]) throw new Error('gone'); "
            "return { json: async () => a[0] }; };\n"
            "const setTimeout = (f, ms) => { timers.push(ms); return 1; }, clearTimeout = () => {};\n"
            "const renderRefreshProgress = () => {}, signalsLocked = () => a[1];\n"
            "const setSignalStatus = s => log.push(s.state);\n"
            "const applyRefreshedData = async s => log.push('apply ' + s.data_version);\n"
            "const applyRefreshedMarkets = async k => log.push('markets ' + k);\n"
            + _js("refresh.js", "pollRefreshStatus")
            + "pollRefreshStatus().then(() => console.log(JSON.stringify([log, timers.pop()])));\n",
            *answer)

    def test_the_gate_hears_first(self):
        self.assertEqual(self.poll([{"state": "done", "data_version": "V2", "finished_at": "t"},
                                    True])[0], ["done", "apply V2"])
        self.assertEqual(self.poll([{"state": "running"}, True]), [["running"], 1000])

    def test_a_read_that_fails_is_no_answer(self):
        # Taken as "idle" it would open the gate in the middle of a run; and while the gate is
        # closed the next read does not wait a minute.
        self.assertEqual(self.poll([None, True]), [[], 3000])
        self.assertEqual(self.poll([None, False]), [[], 60000])


@unittest.skipUnless(NODE, "node is not installed")
class AppliedBeforeRepaintTest(unittest.TestCase):
    def test_the_board_counts_as_applied_when_it_is_repainted(self):
        # The repaint asks the gate, and a repaint that fails must not leave it closed.
        out = _node_async(
            "const window = { __CONFIG__: {} }, seen = [];\n"
            "let _appliedDataVersion = 'V1', _appliedGenDate = '', catCache = {};\n"
            "const console_ = console; const resetScreenerData = () => {}, "
            "bumpDataReloadNonce = () => {}, reloadRefreshedConfig = async () => {}, "
            "ensureScreenerData = async () => true, loadCategory = async () => {};\n"
            "console.warn = () => {};\n"
            "const repaintReloadedData = async () => { seen.push(_appliedDataVersion); "
            "throw new Error('chart'); };\n"
            + _js("refresh.js", "applyRefreshedData")
            + "applyRefreshedData({ data_version: 'V2' }).then(() => "
              "console_.log(JSON.stringify([seen, _appliedDataVersion])));\n")
        self.assertEqual(out, [["V2"], "V2"])


if __name__ == "__main__":
    unittest.main()

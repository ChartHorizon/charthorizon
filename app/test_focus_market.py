"""The markets on screen first: a background refresh fetches them completely before anything else,
writes them into the stored board at once, and the open page takes them over in place. One market on
Futures, Seasonals and Charts (the selected one), three on Macro Shift.

Three parts: the page reports its markets and the server keeps it (ff_data/active_market.json), the
generator gathers them in a phase of its own (phase "focus"), the page swaps them in (refresh.js). No
network, no real subprocess; the page's half runs in node and is skipped without it.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from datetime import timedelta
from unittest import mock

import commodity_dashboard as cd
import fetch_yfinance as fy
import start
import yahoo_gateway as yg
from test_cache_reuse import _ReuseBase
from test_live_bar import NODE, _node
from test_priority_gather import KEYS, _StoredBoardBase
from test_update_notice import _Handler

FOCUS = KEYS[1]           # not the first market, so "first" is not the order of the list
ACTIVE = os.path.join("ff_data", "active_market.json")
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


# ── the server keeps the selection ──────────────────────────────────────────────────────────

class ActiveMarketEndpointTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)

    def post(self, body, origin="http://127.0.0.1:8000"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        h = _Handler("/api/active-market", raw, {"Host": "127.0.0.1:8000", "Origin": origin})
        h.do_POST()
        return h.sent[-1]

    def stored(self):
        with open(ACTIVE, encoding="utf-8") as f:
            return json.load(f)["keys"]

    def test_the_selection_is_kept_for_the_next_refresh(self):
        for keys in (["gold"], ["es_sp500", "nq_nasdaq", "ym_dow"], ["wti_crude"]):
            self.assertEqual(self.post({"keys": keys}), (200, {"keys": keys}))
            self.assertEqual(self.stored(), keys)
        self.assertEqual(os.listdir("ff_data"), ["active_market.json"])      # no temp left

    def test_anything_but_a_market_key_is_a_400(self):
        for body in (b"not json", {}, [1], {"keys": None}, {"keys": "gold"}, {"keys": []},
                     {"keys": [7]}, {"keys": [""]}, {"keys": ["gold", "../gold"]},
                     {"keys": ["Gold"]}, {"keys": ["a" * 41]}, {"keys": ["a", "b", "c", "d"]}):
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertFalse(os.path.exists(ACTIVE))

    def test_a_foreign_site_cannot_set_it(self):
        self.assertEqual(self.post({"keys": ["gold"]}, origin="https://evil.example")[0], 403)
        self.assertFalse(os.path.exists(ACTIVE))

    def test_a_failed_write_is_a_500(self):
        with mock.patch.object(start.atomic_replace, "replace_with_retry",
                               side_effect=OSError("read-only")):
            self.assertEqual(self.post({"keys": ["gold"]})[0], 500)
        self.assertEqual(os.listdir("ff_data"), [])

    def test_a_refresh_starts_without_the_previous_runs_focus(self):
        start._write_progress(state="done", focus_keys=["gold"], focus_version="20260101000000")
        with mock.patch.object(start, "_run_locked_refresh"):
            self.assertTrue(start.start_background_refresh("auto").get("started"))
        self.addCleanup(start.release_refresh_lock)
        progress = start._read_progress()
        self.assertIsNone(progress["focus_keys"])
        self.assertIsNone(progress["focus_version"])


# ── the generator fetches them first ─────────────────────────────────────────────────────────

class _FocusBase(_StoredBoardBase):
    """A stored board one session behind the fake Yahoo's frames, and a selection."""

    def setUp(self):
        super().setUp()
        self.stored = self.stored_board(volume_end=self.cutoff - timedelta(days=1))
        rows = [{"key": k, "score": 9, "last": None} for k in KEYS]
        with open(os.path.join("ff_data", "screener.json"), "w", encoding="utf-8") as f:
            json.dump(rows, f)
        self.select(FOCUS)
        self.addCleanup(fy.disable_cache_reuse)

    def select(self, *keys):
        with open(ACTIVE, "w", encoding="utf-8") as f:
            json.dump({"keys": keys}, f)

    def screener(self):
        with open(os.path.join("ff_data", "screener.json"), encoding="utf-8") as f:
            return json.load(f)

    def run_focus(self, workers=1, on_focus=cd.write_focus_markets, on_first_pass=lambda d: None):
        with self.gather_env(workers):
            return cd.gather_commodity_data(count=6, on_first_pass=on_first_pass,
                                            on_focus=on_focus)

    def symbols_of(self, key):
        cfg = dict(self.markets[key], _key=key)
        cands = cd.build_total_volume_contract_candidates(
            cfg, lookback_months=cd.YF_LIQUID_CONTINUOUS_LOOKBACK_MONTHS,
            forward_months=cd.YF_LIQUID_CONTINUOUS_FORWARD_MONTHS,
            max_contracts=cd.YF_LIQUID_CONTINUOUS_MAX_CONTRACTS)
        return ({c["yf_symbol"] for c in cands + self.cands[key]} | {cfg["yf_continuous"]})


class FocusGatherTest(_FocusBase):
    def test_every_request_of_the_market_comes_before_any_other(self):
        self.run_focus(workers=4)
        own = self.symbols_of(FOCUS)
        mine = [i for i, (sym, _p) in enumerate(self.requests) if sym in own]
        self.assertGreater(len(mine), 8)
        self.assertEqual(mine, list(range(len(mine))))

    def test_nothing_is_asked_twice(self):
        self.run_focus(workers=4)
        self.assertEqual(len(self.requests), len(set(self.requests)))

    def test_the_run_still_brings_every_market_in_board_order(self):
        seen = []
        dataset = self.run_focus(workers=4, on_first_pass=seen.append)
        self.assertEqual(list(dataset), KEYS)
        self.assertEqual([list(d) for d in seen], [KEYS])
        # The market's own entry is final: the first pass shows it whole, not lead and next only.
        self.assertIs(seen[0][FOCUS], dataset[FOCUS])
        self.assertGreater(sum(1 for c in dataset[FOCUS]["contracts"] if c["available"]), 2)

    def test_the_market_is_on_disk_before_the_fronts_begin(self):
        fronts = []
        real = cd._gather_fronts

        def spy(items, *a, **kw):
            fronts.append(([k for k, _c in items], self.written()[FOCUS], self.progress()))
            return real(items, *a, **kw)
        with mock.patch.object(cd, "_gather_fronts", spy):
            self.run_focus()
        keys, market, progress = fronts[0]
        self.assertEqual(keys, [k for k in KEYS if k != FOCUS])
        cc = market["continuous_contract"]
        self.assertEqual(cc["history"][-1]["date"], self.cutoff.isoformat())
        self.assertEqual(cc["total_volume_series"][-1]["date"], self.cutoff.isoformat())
        self.assertEqual(market["calendar_spread_series"][-1]["date"], self.cutoff.isoformat())
        self.assertTrue(all(c["last"] == 1.5 for c in market["contracts"] if c["available"]))
        self.assertEqual(progress["focus_keys"], [FOCUS])
        self.assertRegex(progress["focus_version"], r"^\d{14}$")
        self.assertEqual(progress["state"], "running")

    def test_the_other_markets_of_the_category_are_untouched(self):
        during = []
        self.run_focus(on_focus=lambda entries: during.append(
            (cd.write_focus_markets(entries), self.written(), self.screener())))
        _version, board, rows = during[0]
        self.assertEqual(list(board), KEYS)
        for k in KEYS:
            (self.assertNotEqual if k == FOCUS else self.assertEqual)(board[k], self.stored[k])
        self.assertEqual([r["key"] for r in rows], KEYS)
        for r in rows:
            (self.assertNotEqual if r["key"] == FOCUS else self.assertEqual)(r["score"], 9)

    def test_progress_names_the_market_and_counts_it(self):
        calls = []
        real = cd._write_refresh_progress

        def recorder(**fields):
            calls.append(dict(fields))
            real(**fields)
        with mock.patch.object(cd, "_write_refresh_progress", recorder):
            self.run_focus(workers=2)
        phases = [c["phase"] for c in calls if c.get("phase")]
        self.assertEqual((phases[0], phases[1], phases[-1]), ("focus", "fronts", "rest"))
        focus = next(c for c in calls if c.get("phase") == "focus")
        self.assertEqual(focus["current"], self.markets[FOCUS]["display_name"])
        self.assertEqual(max(c.get("done") or 0 for c in calls), len(KEYS))

    def test_the_complete_board_is_the_one_a_run_without_a_selection_writes(self):
        def board(focus):
            shutil.rmtree(os.path.join("ff_data", "contract_history"), ignore_errors=True)
            self.stored_board(volume_end=self.cutoff - timedelta(days=1))
            (self.select(FOCUS) if focus else os.unlink(ACTIVE))
            with mock.patch.object(fy._yf_client._local, "client", fy.YahooFinanceClient()), \
                    mock.patch.object(fy, "_existing_seasonal_years", None), \
                    self.gather_env(2):
                cd.run_generator(True)
            self.assertEqual("First what is on screen" in self.output, focus)
            markets = self.written()
            for market in markets.values():
                # Describes what the run found on disk, which is the focus write's entry here.
                market["continuous_contract"].pop("data_quality")
            return markets
        self.assertEqual(board(True), board(False))


class SeveralMarketsTest(_FocusBase):
    """Macro Shift draws three markets, so three come first."""
    PAIR = [KEYS[2], KEYS[1]]           # in the order of the page, not of the board

    def setUp(self):
        super().setUp()
        self.select(*self.PAIR)

    def test_their_requests_come_before_any_other_and_once(self):
        self.run_focus(workers=4)
        own = self.symbols_of(KEYS[1]) | self.symbols_of(KEYS[2])
        mine = [i for i, (sym, _p) in enumerate(self.requests) if sym in own]
        self.assertGreater(len(mine), 16)
        self.assertEqual(mine, list(range(len(mine))))
        self.assertEqual(len(self.requests), len(set(self.requests)))

    def test_they_are_fetched_side_by_side(self):
        # Each waits for the other inside its own gather: one after the other would time out.
        real, both = cd._gather_one_market, threading.Barrier(2, timeout=20)

        def meet(key, *a, **kw):
            if key in self.PAIR:
                both.wait()
            return real(key, *a, **kw)
        written = mock.Mock()
        with mock.patch.object(cd, "_gather_one_market", meet):
            self.run_focus(workers=4, on_focus=written)
        self.assertEqual(list(written.call_args[0][0]), self.PAIR)

    def test_they_are_written_and_announced_in_one_go(self):
        during = []
        self.run_focus(workers=4, on_focus=lambda entries: during.append(
            (cd.write_focus_markets(entries), self.written(), self.screener(), self.progress())))
        self.assertEqual(len(during), 1)
        version, board, rows, progress = during[0]
        self.assertEqual((progress["focus_keys"], progress["focus_version"]), (self.PAIR, version))
        self.assertIs(progress["focus_signals"], True)
        self.assertEqual(list(board), KEYS)
        self.assertEqual([r["key"] for r in rows], KEYS)
        for k, row in zip(KEYS, rows):
            (self.assertNotEqual if k in self.PAIR else self.assertEqual)(board[k], self.stored[k])
            (self.assertNotEqual if k in self.PAIR else self.assertEqual)(row["score"], 9)

    def test_the_run_still_brings_every_market_in_board_order(self):
        seen = []
        dataset = self.run_focus(workers=4, on_first_pass=seen.append)
        self.assertEqual(list(dataset), KEYS)
        self.assertEqual([list(d) for d in seen], [KEYS])
        for k in self.PAIR:
            self.assertIs(seen[0][k], dataset[k])

    def test_one_that_fails_does_not_hold_the_others_back(self):
        real, failed = cd._gather_one_market, []

        def flaky(key, *a, **kw):
            if key == KEYS[1] and not failed:
                failed.append(key)
                raise RuntimeError("boom")
            return real(key, *a, **kw)
        written = mock.Mock()
        with mock.patch.object(cd, "_gather_one_market", flaky):
            dataset = self.run_focus(workers=4, on_focus=written)
        self.assertEqual(list(written.call_args[0][0]), [KEYS[2]])
        self.assertEqual(list(dataset), KEYS)
        self.assertTrue(dataset[KEYS[1]]["continuous_contract"]["history"])

    def test_a_market_picked_twice_or_gone_is_left_out(self):
        self.select(FOCUS, FOCUS, "wheat_of_1987")
        written = mock.Mock()
        self.run_focus(on_focus=written)
        self.assertEqual(list(written.call_args[0][0]), [FOCUS])

    def test_every_category_file_takes_its_own(self):
        dataset = self.run_focus(on_focus=None)
        other = dict(dataset[KEYS[2]], config=dict(dataset[KEYS[2]]["config"], category="Metals"))
        metals = os.path.join("ff_data", "data_metals.json")
        with open(metals, "w", encoding="utf-8") as f:
            json.dump({"platinum": "kept", KEYS[2]: self.stored[KEYS[2]]}, f)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(cd.write_focus_markets({FOCUS: dataset[FOCUS], KEYS[2]: other}))
        with open(metals, encoding="utf-8") as f:
            written = json.load(f)
        self.assertEqual(written["platinum"], "kept")
        self.assertNotEqual(written[KEYS[2]], self.stored[KEYS[2]])
        with open(os.path.join("ff_data", "data_energy.json"), encoding="utf-8") as f:
            energy = json.load(f)
        self.assertNotEqual(energy[FOCUS], self.stored[FOCUS])
        self.assertEqual(energy[KEYS[2]], self.stored[KEYS[2]])    # not its file any more
        self.assertEqual(self.progress()["focus_keys"], [FOCUS, KEYS[2]])


class NoFocusTest(_FocusBase):
    """Everything that is no selection is an ordinary refresh."""

    def assert_ordinary(self, **kw):
        written = mock.Mock()
        dataset = self.run_focus(on_focus=written, **kw)
        written.assert_not_called()
        self.assertEqual(list(dataset), KEYS)
        self.assertEqual(self.requests[0], (self.lead[KEYS[0]], "5y"))      # the fronts, as ever

    def test_no_file(self):
        os.unlink(ACTIVE)
        self.assert_ordinary()

    def test_a_market_that_no_longer_exists(self):
        self.select("wheat_of_1987")
        self.assert_ordinary()

    def test_a_broken_file(self):
        for raw in ("", "[]", "{\"keys\": 1}", "{\"keys\": [[1], 2]}", "{\"keys\""):
            with open(ACTIVE, "w", encoding="utf-8") as f:
                f.write(raw)
            self.assertEqual(cd._selected_markets(self.stored), [])
        self.assert_ordinary()

    def test_no_board_to_write_into(self):
        os.unlink(os.path.join("ff_data", "data_energy.json"))
        self.assert_ordinary()

    def test_a_foreground_run_has_no_page_to_serve(self):
        with self.gather_env(1), mock.patch.object(cd, "generate_html"), \
                mock.patch.object(cd, "write_focus_markets") as written:
            cd.run_generator(False)
        written.assert_not_called()
        self.assertEqual(self.requests[0], (self.lead[KEYS[0]], "5y"))


class FocusFailureTest(_FocusBase):
    def test_a_failing_gather_leaves_the_market_to_the_board(self):
        real, calls = cd._gather_one_market, []

        def flaky(key, *a, **kw):
            calls.append(key)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return real(key, *a, **kw)
        written = mock.Mock()
        with mock.patch.object(cd, "_gather_one_market", flaky):
            dataset = self.run_focus(on_focus=written)
        written.assert_not_called()
        self.assertEqual(calls[0], FOCUS)
        self.assertEqual(calls.count(FOCUS), 2)
        self.assertTrue(dataset[FOCUS]["continuous_contract"]["history"])
        self.assertIn("boom", self.output)

    def test_an_answer_without_prices_is_not_the_markets_last_word(self):
        real, calls = cd._gather_one_market, []

        def empty_first(key, *a, **kw):
            k, entry = real(key, *a, **kw)
            calls.append(key)
            if len(calls) == 1:
                entry["continuous_contract"]["history"] = []
            return k, entry
        written = mock.Mock()
        with mock.patch.object(cd, "_gather_one_market", empty_first):
            dataset = self.run_focus(on_focus=written)
        written.assert_not_called()
        self.assertTrue(dataset[FOCUS]["continuous_contract"]["history"])

    def test_a_rate_limit_during_it_is_not_the_markets_last_word_either(self):
        limited, real, fronts = [True], cd._gather_fronts, []

        def over_by_then(items, *a, **kw):
            limited[0] = False
            fronts.extend(k for k, _cfg in items)
            return real(items, *a, **kw)
        written = mock.Mock()
        with mock.patch.object(yg._instance, "cooldown_active", lambda: limited[0]), \
                mock.patch.object(cd, "_gather_fronts", over_by_then):
            dataset = self.run_focus(on_focus=written)
        written.assert_not_called()
        self.assertEqual(fronts, KEYS)                   # the market is fetched with the others
        self.assertEqual(list(dataset), KEYS)

    def test_a_failing_write_keeps_what_was_fetched(self):
        def broken(entries):
            raise OSError("disk full")
        dataset = self.run_focus(on_focus=broken)
        self.assertIn("disk full", self.output)
        self.assertEqual(list(dataset), KEYS)
        self.assertEqual(len(self.requests), len(set(self.requests)))       # not fetched again

    def test_a_category_file_without_the_market_is_left_alone(self):
        entry = self.run_focus(on_focus=None)[FOCUS]
        path = os.path.join("ff_data", "data_energy.json")
        others = {k: v for k, v in self.stored.items() if k != FOCUS}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(others, f)
        self.assertIsNone(cd.write_focus_markets({FOCUS: entry}))
        self.assertEqual(self.written(), others)
        self.assertIsNone(self.progress().get("focus_version"))

    def test_an_unreadable_screener_does_not_hold_the_market_back(self):
        entry = self.run_focus(on_focus=None)[FOCUS]
        with open(os.path.join("ff_data", "screener.json"), "w", encoding="utf-8") as f:
            f.write("{")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(cd.write_focus_markets({FOCUS: entry}))
        self.assertNotEqual(self.written()[FOCUS], self.stored[FOCUS])


class FocusSettleTest(_FocusBase):
    def test_the_market_never_ends_before_what_is_stored(self):
        # On a settle evening the market's own newest bar can still be thin, so its own vote is the
        # session before. The stored board may already hold that bar on the whole board's vote.
        entry = self.run_focus(on_focus=None)[FOCUS]
        self.stored[FOCUS]["continuous_contract"]["history"] = [
            dict(r) for r in entry["continuous_contract"]["history"]]
        with open(os.path.join("ff_data", "data_energy.json"), "w", encoding="utf-8") as f:
            json.dump(self.stored, f)
        with mock.patch.object(cd, "_board_settled_eod_date",
                               lambda d: self.cutoff - timedelta(days=1)):
            cd.write_focus_markets({FOCUS: entry})
        self.assertEqual(self.written()[FOCUS]["continuous_contract"]["history"][-1]["date"],
                         self.cutoff.isoformat())


class FocusReuseTest(_ReuseBase):
    """The second start on one settle: the stored board already shows everything."""

    def run_twice(self, second_has_new_cot):
        with self.gather_env(workers=2):
            cd.run_generator(True)
        with open(ACTIVE, "w", encoding="utf-8") as f:
            json.dump({"keys": [FOCUS]}, f)
        status = {"should_refresh": second_has_new_cot, "release_date": None,
                  "report_date": None, "reason": "test"}
        written = mock.Mock()
        del self.requests[:]
        with mock.patch.object(fy._yf_client._local, "client", fy.YahooFinanceClient()), \
                mock.patch.object(fy, "_existing_seasonal_years", None), \
                self.gather_env(workers=2), \
                mock.patch.object(cd, "_cot_refresh_status", lambda: status), \
                mock.patch.object(cd, "_stored_cot_series_by_code", lambda: {"x": []}):
            dataset = cd.gather_commodity_data(on_first_pass=lambda d: None, on_focus=written)
        self.assertEqual(list(dataset), KEYS)
        return written

    def test_nothing_new_is_not_written_again(self):
        self.run_twice(second_has_new_cot=False).assert_not_called()

    def test_a_new_cot_report_is(self):
        self.run_twice(second_has_new_cot=True).assert_called_once()


# ── the page ────────────────────────────────────────────────────────────────────────────────

def _js(name, *functions):
    with open(os.path.join(WEB, name), encoding="utf-8") as fh:
        source = fh.read()
    return "\n".join(re.search(r"^(async )?function %s\(.*?^}" % f, source, re.S | re.M).group(0)
                     for f in functions) + "\n"


@unittest.skipUnless(NODE, "node is not installed")
class ReportActiveMarketsTest(unittest.TestCase):
    """What the page tells the server. `steps` run in one task each: the report goes out after the
    task, for whatever is on screen then."""

    def reported(self, steps, card=False, automated=False, default="corn", page="overview"):
        return _node_async(
            "const INDEX = { gold: {}, silver: {}, corn: {}, wheat: {} }, sent = [];\n"
            "const _isCardMode = () => a[1], navigator = { webdriver: a[2] };\n"
            "let currentKey = a[3], page = a[4], smtState = { a: 'gold', b: 'silver', c: 'corn' };\n"
            "const activePage = () => page;\n"
            "const fetch = (url, o) => { sent.push([url, o.method, JSON.parse(o.body).keys]); "
            "return Promise.resolve(); };\nlet _reportedMarkets = a[3], _reportTimer = null;\n"
            + _js("core.js", "marketsOnScreen", "reportActiveMarkets")
            + "const pick = key => { currentKey = key; reportActiveMarkets(); };\n"
              "const open = id => { page = id; reportActiveMarkets(); };\n"
              "const smt = (slot, key) => { smtState[slot] = key; reportActiveMarkets(); };\n"
              "(async () => { for (const step of a[0]) { eval(step); "
              "await new Promise(r => setTimeout(r, 5)); } console.log(JSON.stringify(sent)); })();\n",
            steps, card, automated, default, page)

    def keys(self, *args, **kw):
        return [keys for _url, _method, keys in self.reported(*args, **kw)]

    def test_each_switch_is_reported_once(self):
        self.assertEqual(self.reported(["pick('gold')", "pick('gold')", "pick('wheat')"]),
                         [["/api/active-market", "POST", ["gold"]],
                          ["/api/active-market", "POST", ["wheat"]]])

    def test_macro_shift_reports_its_three_and_leaving_it_the_selected_one(self):
        self.assertEqual(
            self.keys(["pick('wheat')", "open('smt')", "smt('b', 'wheat')", "open('screener')",
                       "open('settings')"]),
            [["wheat"], ["gold", "silver", "corn"], ["gold", "wheat", "corn"], ["wheat"]])

    def test_a_market_drawn_twice_is_named_once(self):
        self.assertEqual(self.keys(["smt('b', 'gold')"], page="smt"), [["gold", "corn"]])

    def test_a_start_that_reopens_macro_shift_sends_one_report(self):
        # boot.js draws the selected market and then reopens the last tab, in one task: two requests
        # could arrive the other way round and leave the wrong selection in the file.
        self.assertEqual(self.keys(["pick('wheat'); open('smt')"]), [["gold", "silver", "corn"]])

    def test_the_default_market_of_an_empty_profile_is_no_selection(self):
        self.assertEqual(self.keys(["pick('corn')", "open('settings')"]), [])

    def test_a_card_page_and_an_automated_browser_report_nothing(self):
        self.assertEqual(self.keys(["pick('gold')"], card=True), [])
        self.assertEqual(self.keys(["pick('gold')", "open('smt')"], automated=True), [])

    def test_an_unknown_market_is_not_reported(self):
        self.assertEqual(self.keys(["pick('nope')"]), [])


@unittest.skipUnless(NODE, "node is not installed")
class ApplyRefreshedMarketsTest(unittest.TestCase):
    def applied(self, page="overview", current="gold", payload=None, keys=("gold",),
                drawn=("gold", "silver", "corn")):
        """Run applyRefreshedMarkets(keys, 'V2') over a loaded board; what it left behind."""
        source = (
            "const INDEX = { gold: { slug: 'metals' }, silver: { slug: 'metals' }, "
            "corn: { slug: 'agriculture' } };\n"
            "const DATA_DIR = 'ff_data', log = [], files = [];\n"
            "const catCache = { metals: { gold: 'old', silver: 'kept' }, "
            "agriculture: { corn: 'old', wheat: 'kept' } };\n"
            "let screenerData = [{ key: 'silver', score: 1 }, { key: 'gold', score: 0 }, "
            "{ key: 'corn', score: 0 }];\n"
            "let currentKey = a[1], _overviewDataDirty = false, _appliedFocusVersion = '', "
            "_shownFocusVersion = '', smtState = { a: a[4][0], b: a[4][1], c: a[4][2] };\n"
            "const activePage = () => a[0];\n"
            "const PAGES = ['seasonals', 'screener', 'forex', 'smt'].map(id => "
            "({ id, load: () => log.push('load ' + id) }));\n"
            "const loadCategory = async slug => catCache[slug];\n"
            "const ensureScreenerData = async () => true;\n"
            "const refreshOverviewChart = async () => log.push('chart');\n"
            "const renderFuturesHeat = () => log.push('heat'), renderFxSection = () => {};\n"
            "const renderWatchlist = () => log.push('watchlist');\n"
            "const restartLiveLayer = () => log.push('live');\n"
            "const fetch = async url => { files.push(url); return { ok: true, json: async () => "
            "url.includes('screener') ? [{ key: 'silver', score: 7 }, { key: 'gold', score: 3 }, "
            "{ key: 'corn', score: 2 }] : a[2][url.includes('metals') ? 'metals' : 'agriculture'] }; };\n"
            + _js("refresh.js", "_marketIsDrawn", "repaintReloadedData", "applyRefreshedMarkets")
            + "applyRefreshedMarkets(a[3], 'V2').then(() => console.log(JSON.stringify("
              "{ cat: catCache.metals, corn: catCache.agriculture, rows: screenerData, "
              "dirty: _overviewDataDirty, log, files: files.length, applied: _appliedFocusVersion, "
              "shown: _shownFocusVersion })));\n")
        fresh = {"metals": {"gold": "new", "silver": "other"}, "agriculture": {"corn": "new"}}
        return _node_async(source, page, current, dict(fresh, **(payload or {})), list(keys), list(drawn))

    def test_only_that_market_is_swapped_in(self):
        out = self.applied()
        self.assertEqual(out["cat"], {"gold": "new", "silver": "kept"})
        self.assertEqual(out["corn"], {"corn": "old", "wheat": "kept"})
        self.assertEqual([r["score"] for r in out["rows"]], [1, 3, 0])
        self.assertEqual((out["applied"], out["shown"], out["files"]), ("V2", "V2", 2))

    def test_three_are_swapped_in_with_one_repaint(self):
        out = self.applied(page="smt", keys=["gold", "silver", "corn"])
        self.assertEqual(out["cat"], {"gold": "new", "silver": "other"})
        self.assertEqual(out["corn"], {"corn": "new", "wheat": "kept"})
        self.assertEqual([r["score"] for r in out["rows"]], [7, 3, 2])
        self.assertEqual(out["log"], ["load smt", "heat", "watchlist", "live"])
        self.assertEqual((out["files"], out["shown"]), (3, "V2"))    # one file per category

    def test_the_chart_on_screen_follows(self):
        out = self.applied()
        self.assertEqual(out["log"], ["chart", "heat", "watchlist", "live"])
        self.assertFalse(out["dirty"])
        self.assertEqual(self.applied(current="corn", keys=["gold", "corn"])["log"][0], "chart")

    def test_another_market_on_screen_is_left_alone(self):
        out = self.applied(current="corn")
        self.assertEqual(out["log"], ["heat", "watchlist"])
        self.assertEqual(out["cat"]["gold"], "new")

    def test_other_tabs(self):
        self.assertEqual(self.applied(page="seasonals")["log"][0], "load seasonals")
        self.assertEqual(self.applied(page="screener", current="corn")["log"][0], "load screener")
        out = self.applied(page="forex")
        self.assertNotIn("load forex", out["log"])
        self.assertTrue(out["dirty"])           # the hidden Futures chart redraws on return

    def test_macro_shift_repaints_for_its_own_markets_only(self):
        self.assertEqual(self.applied(page="smt")["log"][0], "load smt")
        self.assertEqual(self.applied(page="smt", keys=["gold"], drawn=["silver", "corn"])["log"],
                         ["heat", "watchlist"])

    def test_a_file_without_the_market_changes_nothing(self):
        out = self.applied(payload={"metals": {}})
        self.assertEqual((out["cat"]["gold"], out["log"]), ("old", []))
        self.assertEqual((out["applied"], out["shown"]), ("V2", ""))    # its badge stays closed

    def test_one_missing_market_keeps_the_badges_closed(self):
        out = self.applied(payload={"agriculture": {}}, keys=["gold", "corn"])
        self.assertEqual((out["cat"]["gold"], out["corn"]["corn"], out["shown"]), ("new", "old", ""))


def _node_async(source, *args):
    """_node for a source that prints its own result once its promises have settled."""
    out = subprocess.run(
        [NODE, "-e", "const a = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n" + source],
        input=json.dumps(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        universal_newlines=True, timeout=60)
    if out.returncode or not out.stdout.strip():
        raise AssertionError(out.stderr or "nothing printed")
    return json.loads(out.stdout)


if __name__ == "__main__":
    unittest.main()

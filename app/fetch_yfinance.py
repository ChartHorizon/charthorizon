"""yfinance data: OHLCV/contracts/volume/seasonal fetch, calendar spread, continuous.

Split out of commodity_dashboard.py — see CLAUDE.md "Architecture".
"""

import bisect
import logging
import os
import csv
import contextlib
import io
import json
import re
import threading
import urllib.request
import urllib.parse
from datetime import date, datetime, time, timedelta
from dateutil.relativedelta import relativedelta

logging.getLogger("yfinance").setLevel(logging.CRITICAL)  # quiet without per-call stdout redirect

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

try:
    import yfinance as yf
except ImportError:
    yf = None  # The script warns and still generates HTML with placeholders

try:
    from curl_cffi import requests as curl_requests
except ImportError:
    curl_requests = None

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

# ---- cross-module dependencies (from the lower layers) ----
from market_config import (
    SPREAD_LEAD_IN_DAYS,
    SPREAD_MAX_GAP_DAYS,
    SPREAD_ROLL_CONFIRM_DAYS,
    SPREAD_SERIAL_ROLL_DAYS,
    SPREAD_SPIKE_REVERT_PCT,
    YF_CONTRACT_LOOKAHEAD,
    YF_LIQUID_ACTIVE_DAYS_AFTER_EXPIRY,
    YF_LIQUID_ACTIVE_DAYS_BEFORE_EXPIRY,
    YF_LIQUID_CONTINUOUS_EMPTY_STOP,
    YF_LIQUID_CONTINUOUS_FORWARD_MONTHS,
    YF_LIQUID_CONTINUOUS_LOOKBACK_MONTHS,
    YF_LIQUID_CONTINUOUS_MAX_CONTRACTS,
    YF_LIQUID_CONTINUOUS_MIN_VOLUME,
    YF_TOTAL_VOLUME_EMPTY_STOP,
    YF_TOTAL_VOLUME_LOOKAHEAD,
    YF_TOTAL_VOLUME_MAX_CONTRACTS,
    YF_TOTAL_VOLUME_MAX_POINTS,
    YF_PRICE_HISTORY_MAX_POINTS,
    YF_QUOTE_MAX_STALE_DAYS,
    YF_QUOTE_PERIOD,
    YF_QUOTE_TAIL_BARS,
    YF_SETTLED_CONTRACT_TRAILING_BARS,
    CONTRACT_SPECS,
)
from series_utils import (
    BLANK,
    _coerce_iso_date,
    _drop_unsettled_tail,
    _latest_settled_eod_date,
    _round_price,
    _trim_leading_flat,
)
from calendar_utils import compute_expiry
from contracts import build_contract_candidates, build_total_volume_contract_candidates, build_yf_symbol
from local_first_merge import _merge_volume_series
import yahoo_gateway
import dead_symbols
import contract_history_cache
import hourly_bars

__all__ = [
    'YahooFinanceClient',
    '_cached_seasonal_last_year',
    '_clean_contract_history_row',
    '_clean_continuous_history',
    '_contract_is_active_for_day',
    '_contract_is_pre_active_for_day',
    '_drop_spike_revert_outliers',
    '_drop_spread_spike_reverts',
    '_existing_seasonal_years',
    '_expiry_sort_value',
    '_history_row_looks_tradable',
    '_should_refresh_seasonal',
    '_stored_seasonal',
    '_spread_pair',
    '_stabilised_front_chain',
    '_total_volume_rows_from_by_date',
    '_trailing_contiguous_spread',
    '_trailing_same_pair_spread',
    '_yf_client',
    'build_calendar_spread_series',
    'merge_spread_rolls',
    'build_spread_lead_in',
    'build_continuous_contract',
    'fetch_chart_history',
    'fetch_price_chart_history',
    'fetch_seasonal_price_history',
    'fetch_yfinance_liquid_continuous_history',
    'fetch_yfinance_total_volume_series',
    'resolve_settled_contracts',
    'select_yfinance_contracts',
]



# The period of the native `=F` price chart (fetch_price_chart_history). The generator keeps
# that answer in ff_data/contract_history/ beside the single contracts' 5y ones.
CONTINUOUS_CHART_PERIOD = "20y"
# The periods a generator-written file is kept at, i.e. the ones _reused_frame looks for.
_REUSE_PERIODS = (contract_history_cache.PERIOD, CONTINUOUS_CHART_PERIOD)

# Reuse of the files of one settle (contract_history_cache.is_complete_answer). Off unless a
# generator run turned it on for its settle — the server and every script or test that
# imports this module keep asking Yahoo as before. Set once before a run's pool starts and
# cleared after it, so the workers only ever read it; the count is under the lock.
_reuse_lock = threading.Lock()
_reuse = {"cutoff": None, "count": 0}


def enable_cache_reuse(cutoff):
    """Let this process answer a 1d request from the file a previous run wrote for the
    settle `cutoff`, instead of asking Yahoo again (see YahooFinanceClient._reused_frame)."""
    with _reuse_lock:
        _reuse["cutoff"] = cutoff
        _reuse["count"] = 0


def disable_cache_reuse():
    with _reuse_lock:
        _reuse["cutoff"] = None


def cache_reuse_cutoff():
    """The settle reuse is on for, or None."""
    return _reuse["cutoff"]


def cache_reuse_count():
    """How many answers have been read from the files since reuse was enabled."""
    return _reuse["count"]


def _frame_from_rows(rows):
    """A Yahoo-shaped daily frame (Open/High/Low/Close/Volume on a date index) rebuilt from a
    file's rows, so every reader of a frame — quote(), chart_history(), _settlement_rows —
    works on it unchanged. The rows are the generator's own ingest rows (chart_history), and
    rebuilding them changes nothing: the rounding and both trims are idempotent. None when a
    row cannot be read; the caller then asks Yahoo."""
    def num(value):
        return float("nan") if value is None else float(value)
    try:
        import pandas as pd
        index = pd.DatetimeIndex([date.fromisoformat(str(r["date"])[:10]) for r in rows])
        return pd.DataFrame({
            "Open": [num(r["open"]) for r in rows],
            "High": [num(r["high"]) for r in rows],
            "Low": [num(r["low"]) for r in rows],
            "Close": [num(r["close"]) for r in rows],
            "Volume": [num(r.get("volume")) for r in rows],
        }, index=index)
    except (ImportError, KeyError, TypeError, ValueError, AttributeError):
        return None


def session_is_unfilled(frame, day):
    """True when `frame` holds a bar for `day` that Yahoo has not filled in yet
    (contract_history_cache.is_unfilled_bar)."""
    if frame is None or frame.empty:
        return False
    for stamp, row in frame.tail(YF_QUOTE_TAIL_BARS).iterrows():
        if stamp.date() == day:
            return contract_history_cache.is_unfilled_bar(
                {name.lower(): row[name] for name in ("Open", "High", "Low", "Close", "Volume")})
    return False


def load_kept_answer(symbol, period, cutoff):
    """The frame of the file a run kept for (symbol, period), when it is a complete answer
    for the settle `cutoff` (contract_history_cache.is_complete_answer) and its rows can be
    read; else None. The one test of "may this file stand in for a request", shared by the
    reader (_reused_frame) and the generator's writer, which keeps such a file unchanged."""
    try:
        with open(contract_history_cache.cache_path(symbol, period), encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return None
    if not contract_history_cache.is_complete_answer(payload, cutoff):
        return None
    return _frame_from_rows(payload["history"])


# Approximate calendar span of each yfinance `period` string, for the run cache's
# superset lookup. Only the ORDER matters — a request is served from any cached frame
# that covers at least as much ground, sliced back to the requested window.
_PERIOD_DAYS = {
    "1d": 1, "5d": 5, "10d": 10, "1mo": 31, "3mo": 93, "6mo": 186,
    "1y": 366, "2y": 731, "5y": 1827, "10y": 3653, "20y": 7305, "max": 10 ** 7,
}


class YahooFinanceClient:
    """Small adapter layer: caching, quiet failures and a consistent result format."""

    def __init__(self):
        self._ticker_cache = {}
        self._quote_cache = {}
        self._history_cache = {}
        self._reused_keys = set()   # (symbol, period, interval) this client read from a file

    def _ticker(self, symbol):
        if yf is None:
            return None
        if symbol not in self._ticker_cache:
            # The shared impersonating session — the generator ran on a bare Ticker
            # until 2026-08-22 and took 89 rate-limit rejections in one night.
            session = yahoo_gateway.gateway().session()
            self._ticker_cache[symbol] = (
                yf.Ticker(symbol, session=session) if session is not None
                else yf.Ticker(symbol))
        return self._ticker_cache[symbol]

    def _cached_superset(self, symbol, period, interval):
        """A frame already cached for this symbol that covers at least `period`, sliced
        back to the requested window. Returns None when nothing qualifies.

        This is what stops the same contract being pulled twice per refresh: quote()
        and the liquid-continuous scan ask for different periods on 254 shared symbols,
        and the exact-key cache can never bridge that."""
        want = _PERIOD_DAYS.get(period)
        if want is None:
            return None
        best_span, best_frame = None, None
        for (sym, per, iv), frame in self._history_cache.items():
            if sym != symbol or iv != interval:
                continue
            have = _PERIOD_DAYS.get(per)
            if have is None or have < want:
                continue
            if best_span is None or have < best_span:    # tightest qualifying frame
                best_span, best_frame = have, frame
        if best_frame is None or getattr(best_frame, "empty", True):
            return best_frame
        cutoff = best_frame.index.max() - timedelta(days=want)
        return best_frame[best_frame.index >= cutoff]

    # ── Explicit hand-off between pool threads ──────────────────────────────
    # Each thread owns a private client (yfinance Tickers are not thread-safe), so a
    # frame one thread fetched is invisible to the next. These methods let a phase
    # export what it fetched and the next phase seed it — no shared, locked cache.
    # Cached frames are never mutated in place (quote() slices with .tail,
    # _cached_superset slices by mask), so the same frame object may sit in two caches.

    def cached_history(self, symbol, period, interval="1d"):
        """The cached frame for this key, or one sliced from a longer cached frame,
        else None. Never issues a request."""
        frame = self._history_cache.get((symbol, period, interval))
        if frame is not None:
            return frame
        return self._cached_superset(symbol, period, interval)

    def cached_quote(self, symbol):
        """The cached quote dict for this symbol, or None. Never issues a request."""
        q = self._quote_cache.get(symbol)
        return dict(q) if q is not None else None

    def cache_snapshot(self):
        return (frozenset(self._history_cache), frozenset(self._quote_cache))

    def cache_added_since(self, snapshot):
        """Only the entries cached after `snapshot` was taken."""
        hist_keys, quote_keys = snapshot
        return {
            "history": {k: v for k, v in list(self._history_cache.items())
                        if k not in hist_keys},
            "quotes": {k: dict(v) for k, v in list(self._quote_cache.items())
                       if k not in quote_keys},
        }

    def seed(self, cached):
        """Adopt a `cache_added_since` result. Never overwrites an entry this client
        already holds."""
        for k, v in (cached.get("history") or {}).items():
            self._history_cache.setdefault(k, v)
        for k, v in (cached.get("quotes") or {}).items():
            self._quote_cache.setdefault(k, dict(v))

    def _history(self, symbol, period, interval="1d", quiet=False):
        cache_key = (symbol, period, interval)
        if cache_key in self._history_cache:
            return self._history_cache[cache_key]

        superset = self._cached_superset(symbol, period, interval)
        if superset is not None:
            return superset            # derived; not re-cached (it would duplicate memory)

        reused = self._reused_frame(symbol, period, interval)
        if reused is not None:
            return reused

        ticker = self._ticker(symbol)
        if ticker is None:
            return None

        # yfinance noise is silenced via its logger (CRITICAL at import). We no longer
        # redirect process-global stdout/stderr here — that is unsafe when markets are
        # fetched concurrently (Task 8). `quiet` is kept for call-site compatibility.
        # Through the gateway: rate-capped, and a 429 backs off and retries instead of
        # surfacing as an empty result the caller silently accepts. A declined call
        # (bucket exhausted or breaker open) returns None with no exception — that
        # None is deliberately NOT cached below, so the next call retries once the
        # budget recovers instead of permanently memoising the miss. ticker.history()
        # itself returns a DataFrame, possibly empty but never None, so None here
        # unambiguously means "the gateway declined", not "Yahoo had no data".
        hist = yahoo_gateway.gateway().call(
            lambda: ticker.history(period=period, interval=interval),
            priority=yahoo_gateway.PRIORITY_BULK,
        )
        if interval == "1d" and hourly_bars.needs_hours(symbol, hist):
            # The hours are part of this answer: cut bars on their own would replace the whole
            # ones already stored, so a declined request here declines the lot.
            start = hourly_bars.request_start(symbol, contract_history_cache.eastern_now().date())
            hours = yahoo_gateway.gateway().call(
                lambda: ticker.history(start=start, interval="1h"),
                priority=yahoo_gateway.PRIORITY_BULK,
            )
            if hours is None:
                return None
            if not hours.empty:
                hist = hourly_bars.rebuild(symbol, hist, hours)
        if hist is not None:
            self._history_cache[cache_key] = hist
        return hist

    def _reused_frame(self, symbol, period, interval):
        """The answer a previous run kept for this settle (enable_cache_reuse), cut to
        `period`, else None. Read from a file at the smallest kept period that covers the
        request, and cached like a fetched frame, so later reads and the hand-off to the
        next phase work as they always have. A `max` request is never answered: no file
        covers it."""
        cutoff = _reuse["cutoff"]
        want = _PERIOD_DAYS.get(period)
        if cutoff is None or interval != "1d" or want is None:
            return None
        for kept in _REUSE_PERIODS:
            if _PERIOD_DAYS[kept] < want:
                continue
            frame = load_kept_answer(symbol, kept, cutoff)
            if frame is None:
                continue
            key = (symbol, kept, interval)
            self._history_cache[key] = frame
            self._reused_keys.add(key)
            with _reuse_lock:
                _reuse["count"] += 1
            return frame if kept == period else self._cached_superset(symbol, period, interval)
        return None

    def answered_from_cache(self, symbol, period=contract_history_cache.PERIOD):
        """True when this client read `symbol`'s answer from a file instead of asking."""
        return (symbol, period, "1d") in self._reused_keys

    def asked_since(self, snapshot):
        """True when an answer cached after `snapshot` came from Yahoo, not from a file."""
        return any(key not in snapshot[0] and key not in self._reused_keys
                   for key in list(self._history_cache))

    def quote(self, yf_symbol, quiet=False):
        if yf_symbol in self._quote_cache:
            return dict(self._quote_cache[yf_symbol])
        if yf is None:
            return dict(BLANK)

        try:
            hist = self._history(yf_symbol, period=YF_QUOTE_PERIOD,
                                 interval="1d", quiet=quiet)
            if hist is None:
                # None means the GATEWAY DECLINED (bucket below the priority floor, or
                # the breaker open) — it is not an answer about this symbol, so it must
                # not be memoised as one. Same rule _history already applies to its own
                # cache: the breaker stays open for 90 s after an exhausted retry, and
                # caching BLANK here would drop every contract first quoted inside that
                # window (available: False) for the whole run, long after the budget
                # recovered.
                return dict(BLANK)
            if hist.empty:
                # A real, empty answer from Yahoo — cache it, as before.
                self._quote_cache[yf_symbol] = dict(BLANK)
                return dict(BLANK)
            # Only the tail is needed (last two settled bars). Without this we would
            # iterate ~1250 rows per contract in Python for a two-row answer.
            hist = hist.tail(YF_QUOTE_TAIL_BARS)

            # Build settled-EoD rows, then quote off the last *settled* bar — never a
            # still-forming pre-settle print (same rule as chart_history).
            rows = []
            for idx, row in hist.iterrows():
                o, h, l, c = row["Open"], row["High"], row["Low"], row["Close"]
                if any(v != v for v in (o, h, l, c)):
                    continue
                rows.append({
                    "date": idx.strftime("%Y-%m-%d"),
                    "open": _round_price(float(o)), "high": _round_price(float(h)),
                    "low": _round_price(float(l)), "close": _round_price(float(c)),
                    "volume": int(row["Volume"]) if "Volume" in row and row["Volume"] == row["Volume"] else None,
                })
            rows = _drop_unsettled_tail(rows)
            if not rows:
                self._quote_cache[yf_symbol] = dict(BLANK)
                return dict(BLANK)
            # Delisted/dark contract gate (see YF_QUOTE_MAX_STALE_DAYS). While the quote
            # period was "10d", a contract Yahoo no longer prints simply came back empty
            # and fell out above; at "5y" it returns its whole history and would quote
            # off its last print — reported as available with a months-old change, in the
            # running for the FRONT badge on stale volume, and suppressing
            # _choose_fresh_or_previous_contracts (which only fires on available: False).
            # _drop_unsettled_tail strips bars that are too new; this strips too old.
            last_bar = _coerce_iso_date(rows[-1]["date"])
            if last_bar is None or (date.today() - last_bar).days > YF_QUOTE_MAX_STALE_DAYS:
                self._quote_cache[yf_symbol] = dict(BLANK)
                return dict(BLANK)

            last_close = rows[-1]["close"]
            prev_close = rows[-2]["close"] if len(rows) >= 2 else last_close
            change = last_close - prev_close
            change_pct = (change / prev_close * 100) if prev_close else 0.0
            volume = rows[-1]["volume"]

            out = {
                "last": _round_price(last_close),
                "change": _round_price(change),
                "change_pct": round(change_pct, 2),
                "volume": volume,
                "open_interest": None,
                "available": True,
                "source": "yfinance",
            }
            self._quote_cache[yf_symbol] = out
            return dict(out)
        except yahoo_gateway.RateLimitedError as e:
            # Same reasoning as the `hist is None` decline above: a 429 says nothing
            # about this symbol, so it is never memoised as an answer about it.
            if not quiet:
                print(f"   ⚠  yfinance {yf_symbol}: {e}")
            return dict(BLANK)
        except Exception as e:
            if not quiet:
                print(f"   ⚠  yfinance {yf_symbol}: {e}")
            self._quote_cache[yf_symbol] = dict(BLANK)
            return dict(BLANK)

    def chart_history(self, yf_continuous, period="5y", quiet=False, raise_errors=False):
        """`raise_errors` (default False, keyword-only in spirit — always pass it by
        name): when True, ANY failure — a rate limit, a gateway decline, or a plain
        transient error (DNS blip, connection reset, a parse crash) — is raised
        instead of swallowed into `[]`. The dead-symbol scan (the only caller that
        passes True) needs this: `_note_contract_result` may only run after a request
        that genuinely SUCCEEDED and genuinely returned zero rows, per
        dead_symbols.record_empty's contract. Silently returning `[]` on ANY error
        would let a transient failure on an expired contract get memoized as purged
        for REPROBE_DAYS, exactly like the rate-limit case this whole file is built
        around avoiding. The other three callers (main chart, seasonal history, total
        volume) never touch the memo, so they keep the old default: degrade to `[]`
        and move on."""
        if yf is None:
            return []
        try:
            hist = self._history(yf_continuous, period=period, interval="1d", quiet=quiet)
        except yahoo_gateway.RateLimitedError:
            # A throttled fetch is NOT an empty contract. Let it surface so the caller
            # (the dead-symbol scan, in particular) never memoizes it as purged.
            raise
        except Exception as e:
            if raise_errors:
                raise
            if not quiet:
                print(f"   ⚠  chart history {yf_continuous}: {e}")
            return []

        # `hist is None` and `hist.empty` look identical to a caller that only checks
        # truthiness, but they are NOT the same thing — resist the urge to fold this
        # back into one check. `_history` returns None specifically when the gateway
        # DECLINED the call outright (token bucket exhausted or circuit breaker open):
        # ordinary steady-state throttling under load, raised as no exception at all.
        # `hist.empty` is Yahoo's own answer that this contract genuinely has no rows.
        # Collapsing "declined" into `[]` here would let the dead-symbol memo
        # (dead_symbols.py, wired in via _note_contract_result below) record a
        # merely-throttled contract as permanently purged — the one mistake the whole
        # memo exists to prevent. So a decline is raised, matching the RateLimitedError
        # path above, and only a genuinely empty DataFrame takes the `return []` path.
        if hist is None:
            raise yahoo_gateway.RateLimitedError(
                f"{yf_continuous}: gateway declined the request (bucket exhausted or breaker open)")
        if hist.empty:
            return []

        try:
            # Column-wise, not iterrows(): one Series per row made this ~26 ms for a 5y
            # contract, which a refresh hid behind Yahoo's rate limit and a run that reads
            # its answers back from ff_data/contract_history (no network wait) did not —
            # ~440 contracts per run. Same values, same order (test_cache_reuse.RowBuildTest).
            dates = hist.index.strftime("%Y-%m-%d")
            cols = [hist[name].tolist() for name in ("Open", "High", "Low", "Close", "Volume")]
            out = []
            for day, o, h, l, c, v in zip(dates, *cols):
                if o != o or h != h or l != l or c != c:  # NaN-Check
                    continue
                out.append({
                    "date": day,
                    "open": _round_price(float(o)),
                    "high": _round_price(float(h)),
                    "low": _round_price(float(l)),
                    "close": _round_price(float(c)),
                    "volume": int(v) if v == v else None,
                })
            return _drop_unsettled_tail(_trim_leading_flat(out))
        except Exception as e:
            if raise_errors:
                raise
            if not quiet:
                print(f"   ⚠  chart history {yf_continuous}: {e}")
            return []


class _ThreadLocalYahooClient:
    """Each thread gets its own YahooFinanceClient. The client's caches + yfinance
    Ticker objects are not safe to share across the Task 8 fetch pool, so we never do."""
    def __init__(self):
        self._local = threading.local()

    def _client(self):
        c = getattr(self._local, "client", None)
        if c is None:
            c = YahooFinanceClient()
            self._local.client = c
        return c

    def __getattr__(self, name):
        return getattr(self._client(), name)

_yf_client = _ThreadLocalYahooClient()


DEAD_SYMBOLS_PATH = os.path.join("ff_data", "yf_dead_symbols.json")

# Loaded once per generator run (gather_commodity_data), saved once at the end. A plain
# dict shared by the refresh's worker threads: every write here is a single-key dict
# assignment or pop, atomic under CPython's GIL, so two threads racing the same symbol
# can only ever interleave into "last write wins" — never a torn/partial entry. The
# worst case is one thread's record_empty or pop being clobbered by another's, which
# costs one extra request on the *next* refresh, never a wrong result on this one.
_dead_memo = {}


def load_dead_memo(path=DEAD_SYMBOLS_PATH):
    _dead_memo.clear()
    _dead_memo.update(dead_symbols.load(path))
    return _dead_memo


def save_dead_memo(path=DEAD_SYMBOLS_PATH):
    dead_symbols.save(path, _dead_memo)


def _skip_dead_contract(contract, today=None):
    """True if this candidate is a symbol Yahoo has purged — skip it without a request."""
    symbol = contract.get("yf_symbol")
    if not symbol:
        return False
    return dead_symbols.is_dead(_dead_memo, symbol, today or date.today())


def _note_contract_result(contract, rows, today=None):
    """Record the outcome of a SUCCESSFUL contract-history request. Must never be called
    from an exception handler, and never for a RateLimitedError decline — see
    dead_symbols.record_empty and the `hist is None` branch in chart_history for why."""
    symbol = contract.get("yf_symbol")
    if not symbol:
        return
    today = today or date.today()
    if rows:
        _dead_memo.pop(symbol, None)          # it is serving again; forget the memo
        return
    dead_symbols.record_empty(_dead_memo, symbol, contract.get("expiry"), today)


def fetch_chart_history(yf_continuous, period=CONTINUOUS_CHART_PERIOD):
    """
    Fetches daily OHLC + volume history for a yfinance chart symbol.
    ~20 years of daily data -> Daily/Weekly/Monthly/Quarterly and all ranges can be
    derived client-side (the maximized "Charts" tab needs the deep tail for its higher
    timeframes; the Futures tab still only renders up to its 5Y range).

    Returns: list of {date, open, high, low, close, volume}
    """
    try:
        return _yf_client.chart_history(yf_continuous, period=period)
    except yahoo_gateway.RateLimitedError:
        # This is the single main-chart fetch, not a dead-symbol scan candidate — a
        # decline here has nothing to memoize. Local-first merge (commodity_dashboard.py)
        # already treats an empty fresh fetch as "keep the stored history", same as any
        # other failed fetch, so returning [] is the pre-existing safe behaviour.
        return []


def fetch_price_chart_history(cfg, period=CONTINUOUS_CHART_PERIOD):
    """Loads the main chart history through the configured yfinance symbol."""
    symbol = cfg.get("yf_continuous")
    return symbol, fetch_chart_history(symbol, period=period)


def _drop_spike_revert_outliers(history, jump=0.06, neighbor_tol=0.03):
    """Drops single-day spike-and-revert bad prints from a daily price series.

    A bar is removed only when it is an isolated round-trip spike: its close
    deviates from BOTH neighbours by >= ``jump`` while the two neighbours agree
    within ``neighbor_tol`` (the price returns to where it was). Sustained moves
    and genuine V-reversals — where the next day does NOT return to the pre-spike
    level — are kept, so real volatility is never smoothed away. Conservative by
    design: only obvious Yahoo glitches are dropped and nothing is synthesised.
    """
    rows = list(history or [])
    if len(rows) < 3:
        return rows
    keep = [True] * len(rows)
    for i in range(1, len(rows) - 1):
        try:
            p0 = float(rows[i - 1]["close"])
            p1 = float(rows[i]["close"])
            p2 = float(rows[i + 1]["close"])
        except (TypeError, ValueError, KeyError):
            continue
        if p0 <= 0 or p1 <= 0 or p2 <= 0:
            continue
        dev_prev = abs(p1 - p0) / p0
        dev_next = abs(p1 - p2) / p2
        neighbours_agree = abs(p2 - p0) / p0 <= neighbor_tol
        is_local_extreme = (p1 - p0) * (p1 - p2) > 0
        if dev_prev >= jump and dev_next >= jump and neighbours_agree and is_local_extreme:
            keep[i] = False
    return [r for r, k in zip(rows, keep) if k]


def _clean_continuous_history(history):
    """The native =F price history as the board writes it: every row normalised
    (_clean_contract_history_row, incomplete candles rejected), one bar per date in date
    order, the newest YF_PRICE_HISTORY_MAX_POINTS kept, isolated spike-and-revert prints
    dropped. One definition for the complete run (fetch_yfinance_liquid_continuous_history)
    and a first run's first pass, so the board the dashboard opens on draws the same series
    the complete run replaces it with."""
    by_date = {}
    for row in history or []:
        clean = _clean_contract_history_row(row)
        if clean:
            clean["source"] = "yfinance_continuous_fallback"
            by_date[clean["date"]] = clean
    rows = [by_date[day] for day in sorted(by_date)]
    return _drop_spike_revert_outliers(rows[-YF_PRICE_HISTORY_MAX_POINTS:])


def fetch_seasonal_price_history(cfg, fallback_history=None):
    """Loads the longest available yfinance history for seasonal tendency charts: the market's
    spot series where it names one (`yf_seasonal`), else its continuous future. A spot market gets
    the spot series or nothing: the caller's fallback is the future's price history, another and
    much shorter series, which must not be stored under the spot's name."""
    symbol = cfg.get("yf_continuous")
    if cfg.get("yf_seasonal"):
        symbol, fallback_history = cfg["yf_seasonal"], None
    if not symbol:
        return fallback_history or []
    try:
        raw = _yf_client.chart_history(symbol, period="max", quiet=True)
    except yahoo_gateway.RateLimitedError:
        # A single continuous symbol, not a dead-symbol scan candidate — nothing to
        # memoize on a decline. Fall back to whatever was already stored, same as a
        # too-short fresh fetch does below.
        raw = []
    if cfg.get("yf_seasonal"):
        # Taken as it comes: the 42 days the spike filter took out of the three spot series were all
        # real (^RUT 1987-10-20, bitcoin 2021-05-20, ether 2022-11-09). It is built for a future's bad
        # prints; a tenfold one still falls to the curves' own filter (_seasonal_distinct_curves). And
        # no scrap of a series, which would replace the whole one stored.
        return raw if len(raw) >= 260 else []
    history = _drop_spike_revert_outliers(raw)
    if len(history) >= max(260, len(fallback_history or [])):
        return history
    return fallback_history or history or []


_existing_seasonal_years = None


def _stored_seasonal(key, data_dir="ff_data"):
    """(most recent year as a string, `seasonal_symbol`) of a market's stored seasonal history."""
    global _existing_seasonal_years
    if _existing_seasonal_years is None:
        _existing_seasonal_years = {}
        try:
            names = os.listdir(data_dir)
        except OSError:
            names = []
        for name in names:
            if not (name.startswith("data_") and name.endswith(".json")):
                continue
            # Per file, and per entry: data_quality.json matches data_*.json and carries plain
            # strings at its top level. One try/except around the whole scan raised on the first of
            # them and skipped every file listed after it, so those markets pulled their entire
            # seasonal history again on every refresh (35 of 39 on 2026-09-11).
            try:
                with open(os.path.join(data_dir, name), encoding="utf-8") as f:
                    payload = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            for k, v in payload.items():
                if not isinstance(v, dict):
                    continue
                sh = (v.get("continuous_contract") or {}).get("seasonal_history") or []
                if sh:
                    _existing_seasonal_years[k] = (
                        str(sh[-1].get("date", ""))[:4], v["continuous_contract"].get("seasonal_symbol"))
    return _existing_seasonal_years.get(key) or (None, None)


def _cached_seasonal_last_year(key, data_dir="ff_data"):
    """Most recent year present in the previously stored seasonal history for a market."""
    yr = _stored_seasonal(key, data_dir)[0]
    return int(yr) if yr and yr.isdigit() else None


def _should_refresh_seasonal(key, data_dir="ff_data", symbol=None):
    """Seasonal tendency barely changes year to year, so the expensive
    full-history fetch only runs about once a year: when there is no cached
    seasonal yet, or on the first update after a session of the new year has
    settled. Otherwise the cached series is reused (handled in the
    merge-with-existing step). The settle decides, not the calendar: from New Year's
    Day to that settle Yahoo has nothing newer, and every run asked for all of it again.

    `symbol` is the market's `yf_seasonal`. A stored history that is not that series (a board
    from before the market had one, or the future's history standing in for a failed fetch) is
    due at once."""
    last_year = _cached_seasonal_last_year(key, data_dir)
    if last_year is None or _stored_seasonal(key, data_dir)[1] != symbol:
        return True
    return last_year < _latest_settled_eod_date().year


def fetch_yfinance_total_volume_series(cfg, period="5y", count=YF_TOTAL_VOLUME_MAX_CONTRACTS):
    """Builds a daily continuous-volume series by summing available Yahoo contracts."""
    if yf is None or cfg.get("chart_format") == "dxy_index_proxy":
        return []

    by_date = {}
    active_contracts = 0
    empty_streak = 0
    candidates = build_total_volume_contract_candidates(cfg, max_contracts=count)
    if not candidates:
        candidates = build_contract_candidates(cfg, count=YF_TOTAL_VOLUME_LOOKAHEAD)

    for contract in candidates:
        symbol = contract.get("yf_symbol")
        if not symbol:
            continue
        try:
            rows = _yf_client.chart_history(symbol, period=period, quiet=True)
        except yahoo_gateway.RateLimitedError:
            # Not the dead-symbol scan (that's fetch_yfinance_liquid_continuous_history)
            # — this loop never touches the memo, so a decline is just a skip.
            continue
        found_volume = False
        for row in rows:
            day = str(row.get("date") or "")[:10]
            volume = row.get("volume")
            if not day or volume is None:
                continue
            try:
                volume_int = int(volume)
            except (TypeError, ValueError):
                continue
            if volume_int <= 0:
                continue
            item = by_date.setdefault(day, {"volume": 0, "symbols": set()})
            item["volume"] += volume_int
            item["symbols"].add(symbol)
            found_volume = True

        if found_volume:
            active_contracts += 1
            empty_streak = 0
        else:
            empty_streak += 1
            if active_contracts and empty_streak >= YF_TOTAL_VOLUME_EMPTY_STOP:
                break

    out = []
    for day in sorted(by_date):
        item = by_date[day]
        out.append({
            "date": day,
            "volume": int(item["volume"]),
            "source": "yfinance_contract_sum",
            "method": "summed_yfinance_single_contract_histories",
            "contract_count": len(item["symbols"]),
        })
    return out[-YF_TOTAL_VOLUME_MAX_POINTS:]


def _clean_contract_history_row(row, day=None):
    """Normalizes one yfinance OHLC row and rejects incomplete candles."""
    if not row:
        return None
    day = day or str(row.get("date") or "")[:10]
    if not day:
        return None
    try:
        o = float(row.get("open"))
        h = float(row.get("high"))
        l = float(row.get("low"))
        c = float(row.get("close"))
    except (TypeError, ValueError):
        return None
    if any(v != v for v in (o, h, l, c)):
        return None
    volume = row.get("volume")
    try:
        volume_int = int(volume) if volume is not None else 0
    except (TypeError, ValueError):
        volume_int = 0
    return {
        "date": day,
        "open": _round_price(o),
        "high": _round_price(h),
        "low": _round_price(l),
        "close": _round_price(c),
        "volume": volume_int,
    }


def _history_row_looks_tradable(row):
    if not row:
        return False
    volume = row.get("volume") or 0
    if volume < YF_LIQUID_CONTINUOUS_MIN_VOLUME:
        return False
    flat = row.get("open") == row.get("high") == row.get("low") == row.get("close")
    return not flat


def _contract_is_active_for_day(contract, day):
    """
    Keeps the volume-led selector from choosing very far deferred contracts.

    Yahoo often no longer serves the exact contract that was active several
    years ago, while still returning prices for later expiries on those dates.
    Without this guard a 2025 contract could become the "highest volume" candle
    in 2024 simply because the true 2024 contract is no longer available.
    """
    exp = _coerce_iso_date(contract.get("expiry"))
    row_day = _coerce_iso_date(day)
    if not exp or not row_day:
        return True
    if row_day > exp + timedelta(days=YF_LIQUID_ACTIVE_DAYS_AFTER_EXPIRY):
        return False
    if row_day < exp - timedelta(days=YF_LIQUID_ACTIVE_DAYS_BEFORE_EXPIRY):
        return False
    return True


def _contract_is_pre_active_for_day(contract, day):
    """True for a row that is only *too early* for the activity window (not expired).

    These deferred rows are deliberately kept out of the volume-led selection (see
    `_contract_is_active_for_day`), but the calendar spread needs them as a possible
    NEXT leg: the month following the lead contract is regularly more than
    `YF_LIQUID_ACTIVE_DAYS_BEFORE_EXPIRY` away from its own expiry (e.g. with gold's
    lead at GCZ26, the next tradable month GCG27 only enters the window a week before
    GCQ26 dies). Without them the spread has nothing to pair the lead against and falls
    back to the nearest, dying expiry.
    """
    exp = _coerce_iso_date(contract.get("expiry"))
    row_day = _coerce_iso_date(day)
    if not exp or not row_day:
        return False
    return row_day < exp - timedelta(days=YF_LIQUID_ACTIVE_DAYS_BEFORE_EXPIRY)


def _total_volume_rows_from_by_date(by_date, method):
    out = []
    for day in sorted(by_date):
        item = by_date[day]
        out.append({
            "date": day,
            "volume": int(item["volume"]),
            "source": "yfinance_contract_sum",
            "method": method,
            "contract_count": len(item["symbols"]),
        })
    return out[-YF_TOTAL_VOLUME_MAX_POINTS:]


def _expiry_sort_value(row):
    exp = _coerce_iso_date(row.get("expiry"))
    return exp.toordinal() if exp else 99999999


def _drop_spread_spike_reverts(rows, pct=SPREAD_SPIKE_REVERT_PCT):
    """Drop a single-day calendar-spread value that spikes away from both
    neighbours and reverts the next day (a bad single-contract print), leaving a
    gap. The tolerance scales with the front price so near-zero spreads in
    low-priced markets aren't over-cut."""
    if len(rows) < 3:
        return rows
    keep = [True] * len(rows)
    for i in range(1, len(rows) - 1):
        prev, cur, nxt = rows[i - 1], rows[i], rows[i + 1]
        tol = pct * abs(float(cur.get("front_close") or 0.0))
        if tol <= 0:
            continue
        d_in = cur["spread"] - prev["spread"]
        d_out = nxt["spread"] - cur["spread"]
        spike = abs(d_in) > tol and abs(d_out) > tol and (d_in > 0) != (d_out > 0)
        reverts = abs(nxt["spread"] - prev["spread"]) <= tol
        if spike and reverts:
            keep[i] = False
    return [r for i, r in enumerate(rows) if keep[i]]


def _trailing_contiguous_spread(rows, max_gap_days=SPREAD_MAX_GAP_DAYS):
    """Keep only the most recent run of spread points with no gap larger than
    ``max_gap_days``. Yahoo only serves the current front contracts, so dates
    before they became the real front/next come out sparse/gappy — everything
    before the last such gap is dropped so only currently-traded months remain."""
    if len(rows) < 2:
        return rows
    start = 0
    for i in range(len(rows) - 1, 0, -1):
        d_cur = _coerce_iso_date(rows[i]["date"])
        d_prev = _coerce_iso_date(rows[i - 1]["date"])
        if d_cur and d_prev and (d_cur - d_prev).days > max_gap_days:
            start = i
            break
    return rows[start:]


def _front_proof(contracts, first_day_by_symbol):
    """-> proven(chain_index, day): is that month KNOWN to be the front if it led on that day?

    Yahoo purges a month within days of its expiry, and from then on the volume lead of an
    older session is picked among the survivors: the S&P's March contract, which took over on
    2026-12-14, read as the front from September 21 on once December was gone (180 days, the
    activity window). So a lead counts as known only when every month listed before it had
    expired by that day or is in this run's data for it.

    `contracts` is the scanned chain in order, `first_day_by_symbol` the first day each contract
    has rows for (absent = Yahoo served nothing). A month older than the chain's first one was
    never asked for, so nothing up to that one's expiry is provable.
    """
    chain = [(c.get("chain_index"), str(c.get("expiry") or ""),
              first_day_by_symbol.get(c.get("contract_symbol"))) for c in contracts or []]
    begins = chain[0][1] if chain else ""

    def proven(chain_index, day):
        if chain_index is None or not begins or day <= begins:
            return False
        return all((expiry and expiry < day) or (first and first <= day)
                   for index, expiry, first in chain if index < chain_index)
    return proven


def _stabilised_front_chain(day_leads, confirm_days=SPREAD_ROLL_CONFIRM_DAYS, proven=None):
    """Turn the raw per-day volume lead into a front that rolls once, forward only.

    Mid-roll the two nearest months trade almost equally, and the lead flips back and
    forth between them on consecutive sessions — brent printed
    X26 / V26x8 / X26 / V26x2 / X26 over two weeks. Taken literally that is five front
    changes, which chops the pane (which shows one contract pair) into one- and two-day
    slivers. So a higher lead is adopted only when it HOLDS for `confirm_days` sessions,
    and the front never moves back to an earlier month: a real roll is one-way.

    `day_leads` is [(day, chain_index), …] in date order; returns {day: chain_index}.
    A lone forward print therefore costs nothing, where a plain ratchet would have
    latched onto brent's stray 2026-08-05 X26 print and held it for the next eight
    sessions in which V26 was clearly the traded month.

    One-way holds for real rolls only. A lead read while a nearer month was missing (`proven`,
    see _front_proof) is no roll, so the front starts afresh on the first day that can be known.
    Until 2026-12-26 it did not: with WTI's expired months purged, March led February on some
    autumn sessions, and the front stayed on March while February traded twice its volume.
    """
    out, current, known = {}, None, False
    for i, (day, lead) in enumerate(day_leads):
        was_known, known = known, proven is None or proven(lead, day)
        if known and not was_known:
            current = None
        if current is None:
            current = lead
        elif lead > current:
            window = [l for _, l in day_leads[i:i + confirm_days]]
            if len(window) == confirm_days and all(l >= lead for l in window):
                current = lead
        out[day] = current
    return out


def _spread_pair(row):
    return (row.get("front_contract"), row.get("next_contract"))


def _trailing_same_pair_spread(rows):
    """Keep the trailing run that measures the CURRENT front/next pair — nothing older.

    A spliced series is not one indicator: each roll swaps in a different pair, and with
    it a different horizon, so the line steps to a new level for reasons that have
    nothing to do with the market (euro's Mar-Sep pair sat near -0.011 while the
    current Sep-Dec pair trades near -0.004). Plotted together the older segments own
    the y-axis and flatten the spread the reader is actually looking at. So the series
    is the spread of the pair that trades TODAY, starting on the day that pair became
    front/next.

    The day after a roll that is a single point, and it is meant to be: the series starts
    over at every roll (since 2026-09-12: only the current front month's
    spread, no data on earlier pairs). Until then ONE preceding pair rode along while the
    new run was under 10 points, and drawn beside the new one, at an unrelated level behind
    the break, it read as a broken line (sugar, 2026-09-09: Oct/Mar at -0.99, Mar/May at
    +0.63).
    """
    if not rows:
        return rows
    pair = _spread_pair(rows[-1])
    start = len(rows) - 1
    while start > 0 and _spread_pair(rows[start - 1]) == pair:
        start -= 1
    return rows[start:]


def build_calendar_spread_series(candidates_by_date, deferred_by_date=None, settled_by_date=None,
                                 proven=None):
    """The calendar spread of the pair trading today: `_all_pair_spread_rows` cut to ONE pair
    (see `_trailing_same_pair_spread`), then to the most recent contiguous block within it,
    since even a single pair comes out gappy once Yahoo stops serving one of its legs on
    individual days."""
    return _current_pair_spread(
        _all_pair_spread_rows(candidates_by_date, deferred_by_date, settled_by_date, proven))


def _current_pair_spread(rows):
    return _trailing_contiguous_spread(_trailing_same_pair_spread(rows))[-YF_TOTAL_VOLUME_MAX_POINTS:]


def build_spread_lead_in(series, rows_by_symbol):
    """The spread of the pair in `series` on the sessions BEFORE its first row, as
    [{date, spread, front_contract, next_contract}].

    The series starts over at every roll, so the pane had one point the day after. Both legs
    were listed long before that, and a refresh loads their whole history anyway: this is the
    same pair read back over at most SPREAD_LEAD_IN_DAYS, never an earlier pair, and only as
    far as the days are unbroken.

    It is handed out beside the series, never inside it. The screener, the 3/3 log and card
    mode read a row of `calendar_spread_series` as "the front pair of that day", which this pair
    was not yet. `rows_by_symbol` is {contract symbol: its raw daily rows}.
    """
    if not series:
        return []
    front, nxt = _spread_pair(series[-1])
    first_day, last_day = str(series[0]["date"]), _coerce_iso_date(series[-1]["date"])
    since = (last_day - timedelta(days=SPREAD_LEAD_IN_DAYS)).isoformat()

    def closes(symbol):
        out = {}
        for raw in rows_by_symbol.get(symbol) or []:
            # A settled, untraded bar counts: the settlement is that day's real price. 0 is not.
            row = _clean_contract_history_row(raw)
            if row and row["close"] > 0 and since <= row["date"] < first_day:
                out[row["date"]] = row["close"]
        return out

    front_closes, next_closes = closes(front), closes(nxt)
    rows = [{"date": day, "spread": round(front_closes[day] - next_closes[day], 6),
             "front_contract": front, "next_contract": nxt, "front_close": front_closes[day]}
            for day in sorted(front_closes.keys() & next_closes.keys())]
    rows = _drop_spread_spike_reverts(rows)
    rows = _trailing_contiguous_spread(rows + [series[0]])[:-1]
    return [{k: r[k] for k in ("date", "spread", "front_contract", "next_contract")} for r in rows]


def provable_spread_rows(rows, contracts, proven):
    """The rows the archive may keep: the front is known to have led that day (`proven`, see
    _front_proof) and the next month is the one listed right after it.

    The pane shows one pair and does not mind a day it cannot prove; an archive would keep the
    wrong pair for good. The second half matters as much as the first: with the euro's June,
    September and December months purged, March 2026 was paired with March 2027.
    """
    position = {c.get("contract_symbol"): i for i, c in enumerate(contracts or [])}
    out = []
    for r in rows or []:
        front, nxt = position.get(r["front_contract"]), position.get(r["next_contract"])
        if front is None or nxt != front + 1:
            continue
        if proven(contracts[front].get("chain_index"), r["date"]):
            out.append({k: r[k] for k in ("date", "spread", "front_contract", "next_contract")})
    return out


def spread_roll_day(front, contracts, rows_by_symbol, continuous_rows):
    """The first session on which `front` led for good (volume, held for SPREAD_ROLL_CONFIRM_DAYS),
    as "YYYY-MM-DD", or None when that day cannot be known.

    While the old month is on file its own volume answers it. Yahoo purges it within days of the
    expiry, and then the native `=F` series (`continuous_rows`) stands in: it settles on the nearest
    month and carries that month's volume until it expires. Checked on 2026-12-26 against the 19
    markets whose old month could still be read: the same day on every one.

    Two limits, both ending in None rather than in a guess:
      * `=F` speaks for the NEAREST month only. Any other month before `front` has to be on file.
      * Some `=F` series also walk through months this market's chain does not list (the
        currencies' and metals' monthly contracts). Theirs counts only in the
        SPREAD_SERIAL_ROLL_DAYS before the old month expires, when it is the nearest one for sure.
    The roll must also be seen happening: a month already ahead on the first known day took over
    earlier.
    """
    def by_day(rows):
        out = {}
        for raw in rows or []:
            row = _clean_contract_history_row(raw)
            if row and row["close"] > 0:
                out[row["date"]] = row
        return out

    position = next((i for i, c in enumerate(contracts) if c.get("contract_symbol") == front), None)
    if not position or any(not c.get("expiry") for c in contracts[:position + 1]):
        return None
    months = [(str(c["expiry"]), by_day(rows_by_symbol.get(c.get("contract_symbol"))))
              for c in contracts[:position + 1]]
    lead, continuous = months[position][1], by_day(continuous_rows)

    def nearest(day):
        return next(((expiry, rows) for expiry, rows in months if expiry >= day), (None, {}))

    judged = [(nearest(day)[1][day]["close"], bar["close"])
              for day, bar in continuous.items() if day in nearest(day)[1]]
    # Two listed months a month apart leave no room for an unlisted one between them.
    monthly = (_coerce_iso_date(months[position][0]) - _coerce_iso_date(months[position - 1][0])).days <= 35
    follows_chain = monthly or (bool(judged) and sum(a == b for a, b in judged) >= 0.8 * len(judged))

    def in_span(rows, day):
        return bool(rows) and min(rows) <= day <= max(rows)

    def leads(day):
        """True / False, or None when the day cannot be judged."""
        if day <= months[0][0]:
            return None                       # older months were never asked for
        nearer = [(expiry, rows) for expiry, rows in months[:position] if expiry >= day]
        volume = lead[day]["volume"]
        for n, (expiry, rows) in enumerate(nearer):
            if day in rows:
                ahead = volume > rows[day]["volume"]
            elif n == 0 and day in continuous and (
                    follows_chain or (_coerce_iso_date(expiry) - _coerce_iso_date(day)).days <= SPREAD_SERIAL_ROLL_DAYS):
                # Equal = the expiring month's last bar, which already carries the new one's volume.
                ahead = 0 < volume >= continuous[day]["volume"]
            else:
                return None
            if not ahead:
                return False
        return True

    # A session one of the months simply has no bar for says nothing either way.
    days = [day for day in sorted(lead) if not any(
        expiry >= day and in_span(rows, day) and day not in rows for expiry, rows in months[:position])]
    verdicts = [leads(day) for day in days]
    known = len(days)
    while known and verdicts[known - 1] is not None:
        known -= 1
    for i in range(known, len(days)):
        window = verdicts[i:i + SPREAD_ROLL_CONFIRM_DAYS]
        if len(window) == SPREAD_ROLL_CONFIRM_DAYS and all(window):
            return days[i] if not all(verdicts[known:i]) else None
    return None


def spread_rolls(front, contracts, rows_by_symbol, continuous_rows):
    """[{date, front_contract}] of every roll up to `front` that can still be known, oldest first.

    Walks back from the current front. A month the next front had already overtaken by the day it
    passed its predecessors never was the front and is left out. The first unknown day ends the
    walk: with it, whether an earlier month led at all is a guess.
    """
    symbols = [c.get("contract_symbol") for c in contracts]
    rolls = []
    for symbol in reversed(symbols[:symbols.index(front) + 1] if front in symbols else []):
        day = spread_roll_day(symbol, contracts, rows_by_symbol, continuous_rows)
        if day is None:
            break
        if not rolls or day < rolls[0]["date"]:
            rolls.insert(0, {"date": day, "front_contract": symbol})
    return rolls


def merge_spread_rolls(fresh, stored, front):
    """The stored rolls plus this run's, up to the current front, oldest first.

    A known roll is kept for good: Yahoo purges the old month, and a later run can no longer tell,
    or sees only the end of a roll that went back and forth. So the earlier answer stands too.
    Without a front (no spread, or a series stored before it named its pair) there is no list.
    """
    if not front:
        return []

    def month(symbol):
        return symbol[-2:], symbol[-3]        # ZCH27 -> ("27", "H"); the month codes are alphabetical

    days = {}
    for roll in list(stored or []) + list(fresh or []):
        symbol = roll["front_contract"]
        if month(symbol) <= month(front):
            days[symbol] = min(roll["date"], days.get(symbol, roll["date"]))
    rolls = []
    for symbol in sorted(days, key=month, reverse=True):
        if not rolls or days[symbol] < rolls[0]["date"]:
            rolls.insert(0, {"date": days[symbol], "front_contract": symbol})
    return rolls


def _all_pair_spread_rows(candidates_by_date, deferred_by_date=None, settled_by_date=None,
                          proven=None):
    """Front-minus-next calendar spread per day (negative = contango), across every roll.

    Front = the LEAD contract that day — the one carrying the most reported volume —
    next = the nearest expiry strictly after the front. Spread = front_close - next_close.
    Anchoring the front leg to volume (not just nearest expiry) keeps the spread on the
    actively-traded month: liquidity rolls forward before expiry, so the nearest calendar
    month can be nearly dead (e.g. mid-June gold trades August, not June) and a
    nearest-expiry front would measure an illiquid, stale leg.

    `deferred_by_date` maps a day to its NEAREST month still outside the volume-led
    activity window (`_contract_is_pre_active_for_day`) and supplies the NEXT leg when the
    lead is the farthest *active* month. That is the normal case, not an edge case: with gold's
    lead at GCZ26 the following month GCG27 sits ~190 days from its own expiry and is not
    an active candidate yet, so without the deferred pool the spread used to drop back
    onto the dying GCQ26 (1.3k lots) instead of the 250k-lot lead. Deferred rows are only
    ever the next leg — never the front — so the volume-led front stands unchanged.

    ONE active leg is therefore enough. Widely spaced contract months can put every other
    month outside the window permanently: sugar trades Mar/May/Jul/Oct, so the step from
    SBV26 (expiry Sep 30) to SBH27 (Feb 26) is five months and the market never has two
    active legs on the same day — it had no spread series AT ALL until the deferred month
    was allowed to be the partner. The spread then spans the real gap to the next LISTED
    month, which for such a market is exactly what a calendar spread is.

    `settled_by_date` maps a day to {chain_index: row} for months that SETTLED without trading
    that day. It is the last resort for the next leg and nothing else: never a front, never a
    volume candidate. Deferred Treasury months are the case: ZFH27 settled every session after
    the 2026-08-28 roll but traded on three of ten, so the 5Y spread built from traded rows had
    two points by 09-11. An exchange settlement is that day's real price, not a fill.

    The spread is computed for EVERY day on which the lead month and its immediate
    successor both print — liquidity is deliberately NOT gated past picking the lead.
    When no leg reports positive volume (thinly-traded deferred months on Yahoo — BTC
    monthly, USD Index), the front falls back to the nearest expiry so the spread never
    goes missing. `legs` is expiry-sorted, so ties in volume break toward the nearer
    expiry, and a spurious far-month volume print can at worst cost that one day, never
    strand the series on a far contract. Real settled closes only (no synthetic fill); a
    spike-revert pass drops single bad prints.
    """
    rows = []
    deferred_by_date = deferred_by_date or {}
    settled_by_date = settled_by_date or {}
    # Which chain positions this market actually lists, over the whole window. The next
    # leg is picked from THIS set, so the pairing is a property of the market and not of
    # whatever printed on a given day — see `_chain_successor`. A month that only ever
    # settled is listed too: it is the exchange's next month, traded or not.
    listed_chain = sorted({r.get("chain_index")
                           for rows_ in candidates_by_date.values() for r in rows_
                           if r.get("chain_index") is not None and r.get("close") is not None}
                          | {r.get("chain_index") for r in deferred_by_date.values()
                             if r.get("chain_index") is not None and r.get("close") is not None}
                          | {c for day_rows in settled_by_date.values() for c in day_rows})

    def _chain_successor(c):
        i = bisect.bisect_right(listed_chain, c)
        return listed_chain[i] if i < len(listed_chain) else None

    # Pass 1: the raw volume lead per day, then stabilised into a roll that only ever
    # moves forward and only once confirmed (see `_stabilised_front_chain`).
    legs_by_day, day_leads = {}, []
    for day in sorted(candidates_by_date):
        legs = sorted((r for r in candidates_by_date[day] if r.get("close") is not None),
                      key=_expiry_sort_value)
        if not legs:
            continue
        lead = max(legs, key=lambda r: (r.get("roll_basis_volume") or 0))
        if (lead.get("roll_basis_volume") or 0) <= 0:
            lead = legs[0]   # no volume anywhere → nearest active expiry
        chain = lead.get("chain_index")
        if chain is None:
            continue
        legs_by_day[day] = legs
        day_leads.append((day, chain))
    front_by_day = _stabilised_front_chain(day_leads, proven=proven)

    for day, _raw_lead in day_leads:
        legs = legs_by_day[day]
        chain = front_by_day[day]
        front = next((r for r in legs if r.get("chain_index") == chain), None)
        if front is None:
            continue   # the settled front did not print today
        # NEXT is the month that follows the front in the chain THIS MARKET LISTS — active
        # if it is one, otherwise the deferred row for that day. Never a month further out
        # than that: Yahoo leaves thin deferred months dark on individual days, and
        # substituting the next-but-one there made the pane alternate between two
        # different horizons from day to day (6EH26-6EU26 at -0.0088 against
        # 6EH26-6EZ26 at -0.0125, flipping on consecutive sessions). A day whose successor
        # has no print is dropped instead; the trailing-contiguity pass then decides how
        # far back the clean run reaches.
        #
        # The successor comes from `listed_chain` rather than being chain+1, so a month
        # Yahoo never serves does not silently cost the market its whole series — with a
        # hard chain+1 a single thin month going dark for one run (ETHV26, ~13 print days)
        # emptied Ethereum's spread completely. Pairing stays stable either way because
        # the choice is made once per market, not per day.
        target = _chain_successor(chain)
        if target is None:
            continue
        nxt = next((r for r in legs if r.get("chain_index") == target), None)
        if nxt is None:
            deferred = deferred_by_date.get(day)
            if (deferred is not None and deferred.get("close") is not None
                    and deferred.get("chain_index") == target):
                nxt = deferred
        if nxt is None:
            nxt = settled_by_date.get(day, {}).get(target)    # settled, not traded
        if nxt is None:
            continue
        rows.append({
            "date": day,
            "spread": round(float(front["close"]) - float(nxt["close"]), 6),
            "front_contract": front.get("contract_symbol"),
            "next_contract": nxt.get("contract_symbol"),
            "front_close": round(float(front["close"]), 6),
            "next_close": round(float(nxt["close"]), 6),
            "source": "yfinance_liquid_contracts",
        })
    return _drop_spread_spike_reverts(rows)


def fetch_yfinance_liquid_continuous_history(
    cfg,
    fallback_history=None,
    period="5y",
    count=YF_LIQUID_CONTINUOUS_MAX_CONTRACTS,
):
    """
    Builds a custom continuous chart from single-contract histories.

    For every trading date, the candle is selected from the available contract
    with the highest reported volume. That avoids front-month charts staying in
    a stale/illiquid contract until expiry and removes many spotty gaps that
    appear in the generic Yahoo continuous symbols.

    Returns (history, total volume, calendar spread, spread extras). The extras are
    {"archive": proven days of every pair (provable_spread_rows),
     "lead_in": the current pair before it became front/next (build_spread_lead_in),
     "rolls": the days a new month took the volume lead, as far as they are known (spread_rolls)}.
    """
    no_extras = {"archive": [], "lead_in": [], "rolls": []}
    if yf is None:
        return fallback_history or [], [], [], no_extras
    # Index-proxy markets (USD Index): keep the price chart on the Yahoo cash/index
    # series (the ICE futures continuous DX=F is delisted) and skip the volume-led
    # overlay + summed-contract volume pane. The real ICE single contracts ARE still
    # fetched below so the front-next calendar spread can be built (see the
    # is_index_proxy branch after the spread).
    is_index_proxy = cfg.get("chart_format") == "dxy_index_proxy"

    candidates = build_total_volume_contract_candidates(
        cfg,
        lookback_months=YF_LIQUID_CONTINUOUS_LOOKBACK_MONTHS,
        forward_months=YF_LIQUID_CONTINUOUS_FORWARD_MONTHS,
        max_contracts=count,
    )
    if not candidates:
        return fallback_history or [], [], [], no_extras

    rows_by_symbol = {}      # {contract symbol: its rows as served}; for the spread extras
    candidates_by_date = {}
    deferred_by_date = {}    # not-yet-active months; next-leg pool for the calendar spread
    settled_by_date = {}     # {day: {chain_index: row}}: settled but untraded; next leg only
    total_by_date = {}
    active_contracts = 0
    empty_streak = 0

    for contract in candidates:
        symbol = contract.get("yf_symbol")
        if not symbol:
            continue
        if _skip_dead_contract(contract):
            continue                       # Yahoo purged this one; no request
        try:
            rows = _yf_client.chart_history(symbol, period=period, quiet=True, raise_errors=True)
        except Exception:
            # A RateLimitedError (real 429 or gateway decline), or any other
            # transient fetch/parse error on this one contract: no rows, and
            # deliberately NOT memoized. record_empty's contract requires a request
            # that genuinely SUCCEEDED with zero rows — an error proves nothing about
            # whether the contract still exists, so widen the catch from just
            # RateLimitedError to Exception rather than let a DNS blip or a parse
            # crash on an expired contract get memoized for REPROBE_DAYS same as a
            # real purge.
            continue
        # Second layer, because no exception-type classification can catch every
        # shape of a 429: if Yahoo ever answers an empty-but-successful frame DURING
        # an outage instead of erroring, `rows` looks like a legitimate empty result.
        # Gate the memo write on the breaker being closed — a night with a rate-limit
        # outage then records nothing, costing one extra scan next run, which is
        # exactly the conservative trade dead_symbols.py's own header asks for.
        if not yahoo_gateway.gateway().cooldown_active():
            _note_contract_result(contract, rows)
        if rows:
            rows_by_symbol[contract.get("contract_symbol")] = rows
        found_tradable = False
        for row in rows:
            clean = _clean_contract_history_row(row)
            if not clean:
                continue
            day = clean["date"]
            volume = clean.get("volume") or 0
            if volume > 0:
                item = total_by_date.setdefault(day, {"volume": 0, "symbols": set()})
                item["volume"] += int(volume)
                item["symbols"].add(symbol)

            is_active = _contract_is_active_for_day(contract, day)
            if not _history_row_looks_tradable(clean):
                # No trade that day, but the exchange still settled the month. Such a row
                # never enters the volume-led selection and is never a front; it may only be
                # the calendar spread's NEXT leg (see `build_calendar_spread_series`). An
                # untraded bar at 0 is not a price.
                chain = contract.get("chain_index")
                if (chain is not None and clean["close"] > 0
                        and (is_active or _contract_is_pre_active_for_day(contract, day))):
                    settled_by_date.setdefault(day, {})[chain] = {
                        "contract_symbol": contract.get("contract_symbol"),
                        "chain_index": chain,
                        "close": clean["close"],
                    }
                continue
            # Not active yet (only too early, not expired) → keep it aside as a possible
            # NEXT leg for the calendar spread; it stays out of the volume-led selection.
            if not is_active and not _contract_is_pre_active_for_day(contract, day):
                continue

            found_tradable = found_tradable or is_active
            enriched = dict(clean)
            enriched.update({
                "source": "yfinance_liquid_contract",
                "yf_symbol": symbol,
                "contract_symbol": contract.get("contract_symbol"),
                "chain_index": contract.get("chain_index"),
                "contract_label": contract.get("delivery_month_label") or contract.get("label"),
                "delivery_month": contract.get("delivery_month"),
                "expiry": contract.get("expiry"),
                "roll_basis": "highest_volume",
                "roll_basis_volume": int(volume),
            })
            if is_active:
                candidates_by_date.setdefault(day, []).append(enriched)
            else:
                # Only the NEAREST deferred month per day is ever needed as a next leg,
                # and every deferred expiry lies beyond every active one that day (active
                # = within YF_LIQUID_ACTIVE_DAYS_BEFORE_EXPIRY of expiry, deferred = past
                # it), so this row always sits after the front. Keeping one instead of the
                # whole far chain saves ~8k rows per market on monthly-expiry contracts.
                prev = deferred_by_date.get(day)
                if prev is None or _expiry_sort_value(enriched) < _expiry_sort_value(prev):
                    deferred_by_date[day] = enriched

        if found_tradable:
            active_contracts += 1
            empty_streak = 0
        else:
            empty_streak += 1
            # Only stop once we have already collected data AND hit a long run of
            # empty contracts. Candidates run oldest-first, so a block of missing
            # old expiries (no longer served by Yahoo) must NOT abort the newer
            # part of the chain. Use a generous threshold for that reason.
            if active_contracts and empty_streak >= YF_LIQUID_CONTINUOUS_EMPTY_STOP:
                break

    # Calendar spread (front-next): front = the lead (highest-volume) contract, next =
    # the nearest expiry after it — see the helper. Computed whenever a lead month and a
    # following month exist.
    proven = _front_proof(candidates, {
        sym: min(str(r.get("date") or "")[:10] for r in rows) for sym, rows in rows_by_symbol.items()})
    spread_rows = _all_pair_spread_rows(candidates_by_date, deferred_by_date, settled_by_date, proven)
    calendar_spread_series = _current_pair_spread(spread_rows)
    spread_extras = {
        "archive": provable_spread_rows(spread_rows, candidates, proven),
        "lead_in": build_spread_lead_in(calendar_spread_series, rows_by_symbol),
        # An index proxy's price series is the cash index and says nothing about any month.
        "rolls": spread_rolls(calendar_spread_series[-1]["front_contract"], candidates, rows_by_symbol,
                              [] if is_index_proxy else fallback_history) if calendar_spread_series else [],
    }

    if is_index_proxy:
        # Price stays the cash/index proxy (raw fallback); no stitched continuous and
        # no summed-contract volume pane — only the calendar spread is added.
        return fallback_history or [], [], calendar_spread_series, spread_extras

    # Native Yahoo front-month continuous (=F) only. The manipulated volume-led
    # overlay was removed: Yahoo's front-month series is the reliable source, and
    # the stitched overlay was the cause of the spotty rolls. The individual
    # contracts are still fetched above for the volume pane and the calendar
    # spread below — just not used to stitch the price chart.
    history = _clean_continuous_history(fallback_history)

    contract_total_volume = _total_volume_rows_from_by_date(
        total_by_date,
        "summed_yfinance_single_contract_histories_for_volume_led_continuous",
    )
    # A summed single-contract volume series should never sit materially below
    # the generic continuous symbol's own volume. When Yahoo omits an active
    # expiry (CAD often misses the Sep/Mar contracts), the sum collapses into
    # tiny far-deferred prints. Merge against the original continuous history
    # so the volume pane stays dense and useful instead of showing false gaps.
    total_volume = _merge_volume_series(
        [],
        contract_total_volume,
        fallback_history=fallback_history,
    )
    return history, total_volume, calendar_spread_series, spread_extras


def build_continuous_contract(cfg, yf_symbol, history, total_volume_series=None):
    """Packs the main chart history cleanly into the data model."""
    root = cfg.get("yf_root") or ""
    chart_format = cfg.get("chart_format", "continuous_front_month")
    label = cfg.get("chart_label") or (f"{root}1! Continuous Contract" if root else "Continuous Contract")
    method = cfg.get("chart_method", "Yahoo Finance Continuous Front-Month Future")
    return {
        "format": chart_format,
        "label": label,
        "yf_symbol": yf_symbol,
        "tv_symbol": cfg.get("tv_symbol"),
        "risk_symbol": cfg.get("risk_symbol"),
        "risk_role": cfg.get("risk_role"),
        "source": "yfinance",
        "roll_method": method,
        "history": history or [],
        "total_volume_series": total_volume_series or [],
    }


def _same_settle(a, b):
    """Two prints of the same settlement: equal up to float noise, never a tick apart."""
    return abs(a - b) <= max(1e-9, abs(b) * 1e-7)


def _settlement_rows(frame):
    """{date, close} for every priced bar of a raw Yahoo frame — what resolve_settled_contracts
    matches against. Deliberately NOT through _drop_unsettled_tail: before the settle, that judges
    the newest bar by volume against the contract's own last 20 sessions, and an expiring spot
    month fails it on a genuinely settled day (SIU26 on 2026-09-10: 138 lots after a busy August)
    — the very bar its =F series settled on, so silver, copper and soybeans went unresolved. Raw
    is safe for a match: only dates the continuous series already holds as settled are compared."""
    rows = []
    if frame is None or getattr(frame, "empty", True):
        return rows
    for idx, row in frame.iterrows():
        close = row.get("Close")
        if close is None or close != close:
            continue
        rows.append({"date": idx.strftime("%Y-%m-%d"), "close": _round_price(float(close))})
    return rows


def _settled_contract_candidates(cfg, contracts, last_day):
    """The contracts an `=F` series may have settled on at `last_day`, in the order they are
    tried: every listed contract, nearest expiry first (quote() read them this run, so a
    second read costs no request), then the calendar months around `last_day` that the
    listed chain skips. Yahoo settles `=F` on the nearest month the exchange lists, and that
    is often not one this market's chain carries — GC=F settles on September gold while the
    chain is Feb/Apr/Jun/Aug/Oct/Dec. A month whose last trading day lies before `last_day`
    cannot have settled on it and is never asked for."""
    listed = sorted(
        (c for c in (contracts or []) if c.get("yf_symbol")),
        key=lambda c: (c.get("expiry") or "9999-12-31", c["yf_symbol"]))
    out = [c["yf_symbol"] for c in listed]
    root, exchange = cfg.get("yf_root"), cfg.get("yf_exchange")
    if root and exchange:
        rule = CONTRACT_SPECS.get(cfg.get("_key", ""), {}).get("expiry_rule")
        first = date(last_day.year, last_day.month, 1)
        for offset in (0, 1, 2, 3, -1):
            month = first + relativedelta(months=offset)
            expiry = compute_expiry(rule, month.year, month.month) if rule else None
            if expiry is not None and expiry < last_day:
                continue
            symbol = build_yf_symbol(root, exchange, month.year, month.month)
            if symbol not in out:
                out.append(symbol)
    today = date.today()
    return [s for s in out if not dead_symbols.is_dead(_dead_memo, s, today)]


def resolve_settled_contracts(cfg, history, contracts, fetch=None):
    """Which single contract each trailing settled bar of a native `=F` series IS, as
    {date: yf_symbol}.

    The live overlay needs it. One Yahoo answer for an `=F` chart prices its settled bars
    off the nearest contract and its still-forming bar off the next one: checked on
    2026-09-11, all 12 markets split that way (SB=F settled on SBV26 at 18.73 while its
    forming bar was SBH27 at 19.15; coffee's forming bar sat 9.8 % below its own settled
    series). Spliced onto the chart, that bar drew a roll that is not in the market, so the
    overlay polls the contract found here instead.

    Found by matching settlements: a candidate's close on a bar's date equals the series'
    close there. Several trailing bars are placed, not only the last, because the written
    series can end a bar or two earlier — see _settled_contract_for_history. A failed or
    throttled read is skipped and never memoised; finding nothing leaves the series without
    a live candle, never with a wrong one. `fetch` is injectable for the offline tests."""
    if not str(cfg.get("yf_continuous") or "").endswith("=F"):
        return {}                     # an index quote (DX-Y.NYB) is one instrument
    trailing = []
    for row in (history or [])[-YF_SETTLED_CONTRACT_TRAILING_BARS:]:
        day = _coerce_iso_date(row.get("date"))
        close = row.get("close")
        if day is not None and close is not None:
            trailing.append((day.isoformat(), float(close)))
    if not trailing:
        return {}
    if fetch is None:
        def fetch(symbol):
            # Asked at the period the generator keeps (one request either way, Yahoo throttles
            # requests, not bytes), so a probe of a month the chain skips is kept for the next
            # run of this settle like every other answer; only its last month is read.
            if _yf_client._history(symbol, contract_history_cache.PERIOD) is None:
                # the gateway declined: no answer about this symbol
                raise yahoo_gateway.RateLimitedError(f"{symbol}: gateway declined the request")
            return _settlement_rows(_yf_client.cached_history(symbol, "1mo"))
    last_day = trailing[-1][0]
    found = {}
    for symbol in _settled_contract_candidates(cfg, contracts, date.fromisoformat(last_day)):
        if last_day in found:
            break
        try:
            rows = fetch(symbol) or []
        except Exception:
            continue
        closes = {str(r.get("date"))[:10]: r.get("close") for r in rows}
        for day, close in trailing:
            other = closes.get(day)
            if day not in found and other is not None and _same_settle(float(other), close):
                found[day] = symbol
    return found


def select_yfinance_contracts(cfg, count=6, offline=False):
    """
    Selects the first `count` Yahoo contracts with real price data.
    Front-month symbols that are no longer listed are skipped quietly.

    `offline=True` never asks Yahoo: a symbol without a cached quote counts as
    unavailable (the caller seeded the client from an earlier phase).
    """
    candidates = build_contract_candidates(cfg, count=max(YF_CONTRACT_LOOKAHEAD, count))
    selected = []
    skipped = []

    for c in candidates:
        if offline:
            data = _yf_client.cached_quote(c["yf_symbol"]) or dict(BLANK)
        else:
            data = _yf_client.quote(c["yf_symbol"], quiet=True)
        if data.get("available"):
            c.update(data)
            selected.append(c)
            if len(selected) >= count:
                break
        else:
            skipped.append(c)

    if len(selected) < count:
        for c in skipped:
            c.update(dict(BLANK))
            selected.append(c)
            if len(selected) >= count:
                break

    # Offline (a first pass) "skipped" means "not fetched yet", not missing or expired:
    # every market would report it, so say nothing.
    if not offline:
        if skipped:
            print(f"   · Yahoo: {len(selected)}/{len(candidates)} contracts selected, {len(skipped)} missing/expired skipped")
        else:
            print(f"   ✓ Yahoo: {len(selected)}/{len(candidates)} contracts available")

    # Sort chronologically; backfilled empty months could otherwise be out of order.
    selected.sort(key=lambda c: (c.get("year", 0), c.get("month", 0)))
    return selected[:count]

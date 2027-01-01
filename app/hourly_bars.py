"""Open, high and low of a daily bar, taken from its hours where Yahoo cuts the daily bar short.

Since the session of 2026-11-09 Yahoo's daily bars of the bitcoin future (BTC=F and its single
contracts) carry the open, high and low of the last minutes of the session only: a median
range of under 1 % on days that traded 4 to 6 %. The close is still the settlement and the
volume the session's, and the hourly bars are whole. Ether, on the same exchange and hours, is
not affected, which is what the session rules below were checked against.

Both processes that ask Yahoo for daily bars use this: the generator (fetch_yfinance) and the
web server (start.py), which loads it before the launcher has installed anything. So nothing
outside the stdlib is imported here; the frames that come in bring their own pandas.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

import contract_history_cache

__all__ = ["LOOKBACK_DAYS", "needs_hours", "request_start", "rebuild"]

# Yahoo root -> the first session whose daily bar is cut short. The bars before it are whole.
CUT_SHORT_SINCE = {"BTC": date(2026, 11, 9)}
_SYMBOL = re.compile(r"^([A-Z0-9]+?)(?:=F|[FGHJKMNQUVXZ]\d{2}\.CME)$")

# Yahoo serves hourly bars for the last 730 days only, and refuses a request that starts on the
# very edge of that window outright instead of cutting it.
LOOKBACK_DAYS = 728

# A bar is taken as cut short when it spans less than this share of what its hours traded.
# Measured over the first 33 sessions: cut bars reach 0.42 at most, whole ones 0.56 at least.
# A whole bar that differs a little from its hours is Yahoo's to keep: around a roll the hours
# of an `=F` symbol can follow the next contract a day before the daily bar does.
MIN_SHARE = 0.5


def _cut_since(symbol) -> date | None:
    match = _SYMBOL.match(symbol or "")
    return CUT_SHORT_SINCE.get(match.group(1)) if match else None


def needs_hours(symbol, daily) -> bool:
    """True when `daily`, Yahoo's daily frame for `symbol`, reaches into the cut sessions."""
    since = _cut_since(symbol)
    if since is None or daily is None or daily.empty:
        return False
    return daily.index[-1].date() >= since


def request_start(symbol, today: date) -> str:
    """The `start` of the hourly request: the evening the first cut session opened."""
    return max(_cut_since(symbol) - timedelta(days=1),
               today - timedelta(days=LOOKBACK_DAYS)).isoformat()


def _session_of(stamp) -> date | None:
    """The daily bar an hour (New York time) belongs to, None for the weekend's.

    A session opens at 18:00 the evening before. Friday's ends at 17:00 and Monday's opens on
    Sunday at 18:00; Yahoo has no daily bar for what crypto trades in between. A holiday has
    none either, and its hours open the next session's bar."""
    day, weekday = stamp.date(), stamp.weekday()
    if weekday == 5 or (weekday == 4 and stamp.hour >= 17) or (weekday == 6 and stamp.hour < 18):
        return None
    if stamp.hour >= 18:
        day += timedelta(days=1)
    while not contract_history_cache._is_session_day(day):
        day += timedelta(days=1)
    return day


def _session_ranges(hourly, settles) -> dict:
    """{session date: (open, high, low)} of the hourly frame.

    `settles` is [(date, close)] of the daily bars, oldest first. Yahoo prints the last settle
    into an hour's high or low now and then, far from what traded, so an extreme that is
    exactly that price does not count; the hour's open and close do."""
    out = {}
    i, last_settle = 0, None
    columns = [hourly[name].tolist() for name in ("Open", "High", "Low", "Close")]
    for stamp, o, h, l, c in zip(hourly.index.tz_convert("America/New_York"), *columns):
        if o != o or h != h or l != l or c != c:        # NaN
            continue
        day = _session_of(stamp)
        if day is None:
            continue
        while i < len(settles) and settles[i][0] < day:
            last_settle = settles[i][1]
            i += 1
        if h == last_settle:
            h = max(o, c)
        if l == last_settle:
            l = min(o, c)
        if day in out:
            first, high, low = out[day]
            out[day] = (first, max(high, h), min(low, l))
        else:
            out[day] = (o, h, l)
    return out


def rebuild(symbol, daily, hourly):
    """`daily` with the open, high and low of every cut bar taken from `hourly`; close and
    volume stay Yahoo's. The bar's own high and low count too: they were traded, and on a
    Friday they reach a little past 17:00. The frame handed in is not changed."""
    since = _cut_since(symbol)
    days = [stamp.date() for stamp in daily.index]
    opens, highs, lows, closes = [daily[name].tolist() for name in ("Open", "High", "Low", "Close")]
    ranges = _session_ranges(hourly, list(zip(days, closes)))
    for i, day in enumerate(days):
        if day < since or day not in ranges:
            continue
        if opens[i] == highs[i] == lows[i] == 0:
            continue            # not filled in yet: the callers drop it, and its 0 is no low
        first, high, low = ranges[day]
        if highs[i] - lows[i] < MIN_SHARE * (high - low):
            opens[i], highs[i], lows[i] = first, max(high, highs[i]), min(low, lows[i])
    return daily.assign(Open=opens, High=highs, Low=lows)

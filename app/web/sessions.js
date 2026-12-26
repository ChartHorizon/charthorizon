// ── Trading hours: is the market on screen open, since when and for how long ──
// The box in the chart heads (Futures and Charts). Worked out here from the exchanges' schedules,
// never fetched: a quote feed says open or closed at best, not when that changes. Everything is
// computed for the moment asked, so a page left open and an old install stay right.
//
// Hours checked 2026-12-26 against ICE Futures U.S.'s own list and, for the CME group, against 60
// days of 5-minute bars. Times are New York; '-' = the evening before the trade date, 'L' = London
// time (sugar, coffee and cocoa open by London's clock: an hour later in New York during the weeks
// in which only one of the two is on summer time).
const SESSION_GROUPS = {
  equity:    { venue: 'CME Globex', hours: [['-18:00', '17:00']] },
  fx:        { venue: 'CME Globex', hours: [['-18:00', '17:00']] },
  rates:     { venue: 'CME Globex', hours: [['-18:00', '17:00']] },
  metals:    { venue: 'CME Globex', hours: [['-18:00', '17:00']] },          // energy too
  grains:    { venue: 'CME Globex', hours: [['-20:00', '08:45'], ['09:30', '14:20']] },
  livestock: { venue: 'CME Globex', hours: [['09:30', '14:05']] },
  dairy:     { venue: 'CME Globex', hours: [['-18:00', '17:00']], fridayClose: '14:55' },
  crypto:    { venue: 'CME Globex', nonstop: true },                         // Sat 05:00 to Sat 03:00
  usdx:      { venue: 'ICE Futures U.S.', hours: [['-20:00', '17:00']], mondayOpen: '-18:00' },
  sugar:     { venue: 'ICE Futures U.S.', hours: [['L08:30', '13:00']] },
  coffee:    { venue: 'ICE Futures U.S.', hours: [['L09:15', '13:30']] },
  cocoa:     { venue: 'ICE Futures U.S.', hours: [['L09:45', '13:30']] },
  cotton:    { venue: 'ICE Futures U.S.', hours: [['-21:00', '14:20']] },
  juice:     { venue: 'ICE Futures U.S.', hours: [['08:00', '14:00']] }
};
const MARKET_SESSION_GROUP = {
  es_sp500: 'equity', nq_nasdaq: 'equity', ym_dow: 'equity', rty_russell: 'equity',
  eur_fx: 'fx', gbp_fx: 'fx', cad_fx: 'fx', jpy_fx: 'fx', chf_fx: 'fx', aud_fx: 'fx', nzd_fx: 'fx',
  zb_tbond: 'rates', zn_10y: 'rates', zf_5y: 'rates', zt_2y: 'rates',
  wti_crude: 'metals', brent_crude: 'metals', natural_gas: 'metals', gasoline: 'metals',
  gold: 'metals', silver: 'metals', copper: 'metals', platinum: 'metals',
  corn: 'grains', wheat: 'grains', soybeans: 'grains', soybean_oil: 'grains',
  live_cattle: 'livestock', feeder_cattle: 'livestock', lean_hogs: 'livestock', class_iii_milk: 'dairy',
  bitcoin: 'crypto', ethereum: 'crypto', usdx: 'usdx',
  sugar: 'sugar', coffee: 'coffee', cocoa: 'cocoa', cotton: 'cotton', orange_juice: 'juice'
};

// What a holiday does to a trade date: null = no session, 'HH:MM' = the last session closes then,
// absent = regular. Rules instead of a table per year, so no install runs out of holidays. The
// exchanges confirm their times about two weeks ahead and do change them; the box says so.
const _NO_AGS_SOFTS = { grains: null, livestock: null, dairy: null, sugar: null, coffee: null, cocoa: null, cotton: null, juice: null };
const _HALT = { ..._NO_AGS_SOFTS, equity: '13:00', rates: '13:00', metals: '14:30' };
const _FRIDAY_HALT = { ..._HALT, metals: '13:00', fx: '13:00' };             // nothing reopens until Sunday
const _ALL_CLOSED = { ..._NO_AGS_SOFTS, equity: null, rates: null, metals: null, fx: null, usdx: null };
const HOLIDAY_HOURS = {
  newYear: _ALL_CLOSED, goodFriday: _ALL_CLOSED, christmas: _ALL_CLOSED,
  mlk: _HALT, presidents: _HALT, labor: _HALT, juneteenth: _HALT,
  memorial: { ..._HALT, usdx: '14:30' },
  independence: { ..._HALT, rates: '14:30' },
  thanksgiving: { ..._HALT, usdx: '13:15' },
  dayAfterThanksgiving: { equity: '13:15', rates: '13:15', metals: '14:45', fx: '14:45', usdx: '13:15',
    grains: '13:05', livestock: '13:05', dairy: '13:05', cotton: '13:30', juice: '13:30' },
  christmasEve: { equity: '13:15', rates: '13:15', metals: '13:45', fx: '13:45', usdx: '13:45',
    grains: '13:05', livestock: '13:05', dairy: '13:05', coffee: '13:05', cocoa: '13:05', cotton: '13:05', juice: '13:05' }
};
const HOLIDAY_NAMES = {
  newYear: 'New Year', mlk: 'MLK Day', presidents: 'Presidents Day', goodFriday: 'Good Friday',
  memorial: 'Memorial Day', juneteenth: 'Juneteenth', independence: 'July 4', labor: 'Labor Day',
  thanksgiving: 'Thanksgiving', dayAfterThanksgiving: 'Thanksgiving', christmasEve: 'Christmas',
  christmas: 'Christmas', london: 'UK holiday'
};

// Trade dates are 'YYYY-MM-DD' strings, stepped in UTC: a calendar, no clock involved.
const _DAY_MS = 86400000;
const _isoDay = ms => new Date(ms).toISOString().slice(0, 10);
const _shiftDay = (day, n) => _isoDay(Date.parse(day) + n * _DAY_MS);
const _weekday = day => new Date(Date.parse(day)).getUTCDay();   // 0 = Sunday
const _ymd = (y, m, d) => _isoDay(Date.UTC(y, m - 1, d));
// The nth weekday of a month; n = -1 is the last one.
function _nthWeekday(y, m, weekday, n) {
  if (n < 0) { const last = _ymd(y, m + 1, 0); return _shiftDay(last, -((_weekday(last) - weekday + 7) % 7)); }
  const first = _ymd(y, m, 1);
  return _shiftDay(first, (weekday - _weekday(first) + 7) % 7 + (n - 1) * 7);
}
function _easterSunday(y) {
  const a = y % 19, b = Math.floor(y / 100), c = y % 100, d = b >> 2, e = b % 4;
  const g = Math.floor((b - Math.floor((b + 8) / 25) + 1) / 3), h = (19 * a + b - d - g + 15) % 30;
  const l = (32 + 2 * e + 2 * (c >> 2) - h - c % 4) % 7, m = Math.floor((a + 11 * h + 22 * l) / 451);
  const n = h + l - 7 * m + 114;
  return _ymd(y, Math.floor(n / 31), n % 31 + 1);
}
// Saturday -> the Friday before, Sunday -> the Monday after.
const _observedDay = day => _shiftDay(day, { 6: -1, 0: 1 }[_weekday(day)] || 0);

const _holidayYears = {};
// {day: kind} for one year. 'london' marks the UK bank holidays on which New York still trades.
function tradingHolidays(y) {
  if (_holidayYears[y]) return _holidayYears[y];
  const easter = _easterSunday(y), map = {};
  const london = [_shiftDay(easter, 1), _nthWeekday(y, 5, 1, 1), _nthWeekday(y, 8, 1, -1)];
  // Boxing Day and the substitutes for a 25th / 26th on a weekend.
  const xmas = _weekday(_ymd(y, 12, 25));
  ({ 5: [28], 6: [27, 28], 0: [26, 27] }[xmas] || [26]).forEach(d => london.push(_ymd(y, 12, d)));
  const newYear = _ymd(y, 1, 1);
  if (_weekday(newYear) === 6) london.push(_ymd(y, 1, 3));
  london.forEach(day => { map[day] = 'london'; });
  // A New Year's Day on a Saturday is not made up for: the Friday before trades normally.
  if (_weekday(newYear) !== 6) map[_observedDay(newYear)] = 'newYear';
  const thanksgiving = _nthWeekday(y, 11, 4, 4), christmas = _observedDay(_ymd(y, 12, 25));
  const eve = _ymd(y, 12, 24);
  if (eve !== christmas && _weekday(eve) % 6) map[eve] = 'christmasEve';
  Object.assign(map, {
    [_nthWeekday(y, 1, 1, 3)]: 'mlk', [_nthWeekday(y, 2, 1, 3)]: 'presidents',
    [_shiftDay(easter, -2)]: 'goodFriday', [_nthWeekday(y, 5, 1, -1)]: 'memorial',
    [_observedDay(_ymd(y, 6, 19))]: 'juneteenth', [_observedDay(_ymd(y, 7, 4))]: 'independence',
    [_nthWeekday(y, 9, 1, 1)]: 'labor', [thanksgiving]: 'thanksgiving',
    [_shiftDay(thanksgiving, 1)]: 'dayAfterThanksgiving', [christmas]: 'christmas'
  });
  return (_holidayYears[y] = map);
}
const _holidayOn = day => tradingHolidays(Number(day.slice(0, 4)))[day] || null;

// A wall-clock time in a zone as a moment. The offset is read off the first guess and once more
// off the result, which settles the hours around a clock change.
const _zoneFmts = {};
function zonedTime(day, hhmm, zone) {
  const fmt = _zoneFmts[zone] || (_zoneFmts[zone] = new Intl.DateTimeFormat('en-US', { timeZone: zone,
    hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }));
  const wall = Date.parse(`${day}T${hhmm}:00Z`);
  const offset = ms => {
    const p = {};
    fmt.formatToParts(new Date(ms)).forEach(x => { p[x.type] = x.value; });
    return Date.parse(`${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}:00Z`) - ms;
  };
  return wall - offset(wall - offset(wall));
}
function _sessionMoment(day, spec) {
  if (spec[0] === '-') return zonedTime(_shiftDay(day, -1), spec.slice(1), 'America/New_York');
  if (spec[0] === 'L') return zonedTime(day, spec.slice(1), 'Europe/London');
  return zonedTime(day, spec, 'America/New_York');
}

// The sessions of one trade date, in order: {day, open, close, holiday}. `holiday` names what
// changed the hours of that date, null on a regular one.
function sessionsOn(groupName, day) {
  const group = SESSION_GROUPS[groupName], wd = _weekday(day);
  if (group.nonstop) {   // one long session a week, through holidays; the pause is Saturday's
    return wd !== 6 ? [] : [{ day, holiday: null, open: _sessionMoment(day, '05:00'), close: _sessionMoment(_shiftDay(day, 7), '03:00') }];
  }
  if (wd === 0 || wd === 6) return [];
  const kind = _holidayOn(day), before = _holidayOn(_shiftDay(day, -1));
  let hours = group.hours.map(h => [...h]), changed = false;
  if (wd === 1 && group.mondayOpen) hours[0][0] = group.mondayOpen;
  if (wd === 5 && group.fridayClose) hours[hours.length - 1][1] = group.fridayClose;
  const rules = wd === 5 && (kind === 'juneteenth' || kind === 'independence') ? _FRIDAY_HALT : HOLIDAY_HOURS[kind];
  if (rules && groupName in rules) {
    if (rules[groupName] === null) return [];
    hours[hours.length - 1][1] = rules[groupName];
    changed = true;
  }
  if (kind === 'london' && ['sugar', 'coffee', 'cocoa'].includes(groupName)) { hours[0][0] = '07:30'; changed = true; }
  // The evening of these holidays stays shut, so the next date starts in the morning.
  if (groupName === 'grains' && ['newYear', 'independence', 'thanksgiving', 'christmas'].includes(before)) { hours = hours.slice(1); changed = true; }
  if (groupName === 'cotton' && before === 'thanksgiving') { hours[0][0] = '08:00'; changed = true; }
  if (groupName === 'cotton' && before === 'christmas') { hours[0][0] = '07:30'; changed = true; }
  const holiday = changed ? HOLIDAY_NAMES[kind && kind !== 'london' ? kind : before || kind] : null;
  return hours.map(([open, close]) => ({ day, holiday, open: _sessionMoment(day, open), close: _sessionMoment(day, close) }));
}

// {open, since, until, holiday, venue} at a moment, or null for a market without a schedule. The last
// answer per group is kept: it holds until its own `until`.
const _sessionAnswers = {};
function marketSession(key, now = Date.now()) {
  const groupName = MARKET_SESSION_GROUP[key];
  if (!groupName) return null;
  const kept = _sessionAnswers[groupName];
  if (kept && kept.since <= now && now < kept.until) return kept;
  return (_sessionAnswers[groupName] = _findSession(groupName, now));
}
function _findSession(groupName, now) {
  const venue = SESSION_GROUPS[groupName].venue, today = _isoDay(now), list = [];
  for (let i = -14; i <= 9; i++) list.push(...sessionsOn(groupName, _shiftDay(today, i)));
  const next = list.findIndex(s => s.close > now);
  if (next < 1) return null;
  const s = list[next], prev = list[next - 1];
  if (s.open <= now) return { open: true, since: s.open, until: s.close, holiday: s.holiday, venue };
  // Closed: a date without any session in between names the break before a shortened one does.
  let holiday = null;
  for (let day = _shiftDay(prev.day, 1); day < s.day && !holiday; day = _shiftDay(day, 1)) {
    const kind = _holidayOn(day), rules = HOLIDAY_HOURS[kind];
    if (rules && rules[groupName] === null) holiday = HOLIDAY_NAMES[kind];
  }
  return { open: false, since: prev.close, until: s.open, holiday: holiday || prev.holiday || s.holiday, venue };
}

// "1 d 7 h", "5 h 12 min", "42 min": rounded up, so it never reads zero before the change.
function fmtSpan(ms) {
  const min = Math.max(1, Math.ceil(ms / 60000)), h = Math.floor(min / 60), d = Math.floor(h / 24);
  return d ? `${d} d ${h % 24} h` : h ? `${h} h ${min % 60} min` : `${min} min`;
}

let _hoursTimer = null;
// Fill the elements of one chart head ('overview' or 'bigchart'): the box and its one-line version,
// of which the head's width shows one. They repaint every 10 s from the key kept on the element.
function renderMarketHours(kind, key) {
  if (_isCardMode()) return;
  document.querySelectorAll(`[data-market-hours="${kind}"]`).forEach(el => {
    el.dataset.key = key || '';
    _paintMarketHours(el);
  });
  if (!_hoursTimer) _hoursTimer = setInterval(() => {
    if (!document.hidden) document.querySelectorAll('[data-market-hours]').forEach(_paintMarketHours);
  }, 10000);
}
function _paintMarketHours(el) {
  const now = Date.now(), s = marketSession(el.dataset.key, now);
  el.hidden = !s;
  if (!s) return;
  const zone = resolveTimezone();
  const short = ms => new Intl.DateTimeFormat('en-US', { timeZone: zone, weekday: 'short', hour: 'numeric', minute: '2-digit' }).format(ms).replace(',', '');
  const long = ms => new Intl.DateTimeFormat('en-US', { timeZone: zone, weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' }).format(ms);
  const word = s.open ? 'Open' : 'Closed', left = `${s.open ? 'closes' : 'opens'} in ${fmtSpan(s.until - now)}`;
  const pct = Math.min(100, Math.max(0, (now - s.since) / (s.until - s.since) * 100)).toFixed(1);
  const state = `<span class="mh-state"><i class="mh-dot"></i>${word}</span>`, countdown = `<span class="mh-left">${left}</span>`;
  const track = `<span class="mh-track"><i style="width:${pct}%"></i></span>`;
  const html = el.classList.contains('line') ? state + track + countdown
    : `<div class="mh-top">${state}${countdown}</div>${track}`
      + `<div class="mh-ends"><span>${short(s.since)}</span>${s.holiday ? `<span class="mh-holiday">${s.holiday}</span>` : ''}<span>${short(s.until)}</span></div>`;
  if (el._html === html) return;
  el._html = html;
  el.innerHTML = html;
  el.classList.toggle('open', s.open);
  const full = `${s.venue}: ${word.toLowerCase()} since ${long(s.since)}, ${s.open ? 'closes' : 'opens'} ${long(s.until)}.`
    + (s.holiday ? ` ${s.holiday}: the usual holiday hours, the exchange may set others.` : '');
  el.title = full;
  el.setAttribute('aria-label', `Market ${word.toLowerCase()}, ${left}. ${full}`);
}

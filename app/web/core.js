
// ff_data/config.js is GENERATED data, and a refresh killed mid-write could leave it
// empty or truncated (fixed at the source in 1.2.3: the generator writes atomically and
// start.py regenerates an incomplete one on the next launch). This dereference is the
// first line of the first module, so a broken file threw here — before INDEX, before
// every module below, before boot.js. Nothing was left to lift the cold-start splash,
// so it hung on the 60s inline net in index.html and then uncovered a blank, dead page,
// on every start from then on. Files written by older versions are
// still out there, so keep the page alive long enough to say what to do about it.
if (!window.__CONFIG__ || !window.__CONFIG__.index) {
  window.__CONFIG_BROKEN = true;   // boot.js reads this and holds the splash on the message
  window.__CONFIG__ = { index: {}, dataDir: 'ff_data', dataVersion: '', firstKey: null };
  var _brokenPhase = document.getElementById('bootSplashPhase');
  if (_brokenPhase) _brokenPhase.textContent = 'Market data is incomplete — restart ChartHorizon to rebuild it';
  var _brokenDots = document.querySelector('.boot-splash-dots');
  if (_brokenDots) _brokenDots.style.display = 'none';   // .boot-splash-dots is display:flex; [hidden] would not win
}

const INDEX = window.__CONFIG__.index;          // lightweight: metadata only per market
const DATA_DIR = window.__CONFIG__.dataDir;  // folder with the category JSON files
const DATA_VERSION = window.__CONFIG__.dataVersion;
const WATCHLIST_KEY = "charthorizon.watchlist.v1";
const ACTIVE_PAGE_KEY = "charthorizon.activePage.v1"; // remembers active top tab across reloads
const LAST_MARKET_KEY = "charthorizon.lastMarket.v1"; // restore the viewed market across reloads
let currentKey = window.__CONFIG__.firstKey;
let seasonalState = { key: window.__CONFIG__.firstKey };

// Cache for already loaded category data
const catCache = {};   // slug -> { key -> payload }

// Cache-buster bumped on an in-place data reload (see refresh.js). DATA_VERSION is a
// const from config.js, so this nonce is the mutable part appended to data fetches.
let _dataReloadNonce = 0;
function bumpDataReloadNonce() { _dataReloadNonce++; }

// Small stroke icons drawn like the header's own (24-unit grid, round caps, currentColor), so they
// take the colour of the text beside them and look the same on every machine. They replaced emoji,
// which Windows and macOS draw as two different pictures and which ignore the text colour.
const LINE_ICON_PATHS = {
  energy: '<path d="M13 2.5 4.5 13.5H11l-1 8 8.5-11H12z"/>',
  metals: '<path d="M2.5 20.5 4 15h6l1.5 5.5z"/><path d="M12.5 20.5 14 15h6l1.5 5.5z"/><path d="M7.5 11.5 9 6h6l1.5 5.5z"/>',
  agriculture: '<path d="M12 21v-8.5"/><path d="M12 12.5C12 8 9 5 4 5c0 4.5 3 7.5 8 7.5z"/><path d="M12 15.5c0-3.5 2.5-6 7-6 0 3.5-2.5 6-7 6z"/>',
  livestock: '<path d="M3.5 4c.5 3 2.5 5 5.5 5h6c3 0 5-2 5.5-5"/><path d="M8 9v5.5a4 4 0 0 0 8 0V9"/><path d="M10.5 17.5h3"/>',
  softs: '<path d="M4 10h12v4.5a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5z"/><path d="M16 11.5h1.5a2.5 2.5 0 0 1 0 5H16"/><path d="M8 3.5v3M12 3.5v3"/>',
  indices: '<path d="M3 17 9.5 10.5l4 4L21 7"/><path d="M15 7h6v6"/>',
  currencies: '<path d="M4 8h15M15 4l4 4-4 4"/><path d="M20 16H5M9 12l-4 4 4 4"/>',
  bonds: '<path d="M3.5 9 12 4l8.5 5z"/><path d="M6.5 12v5.5M12 12v5.5M17.5 12v5.5"/><path d="M3.5 20.5h17"/>',
  crypto: '<path d="M12 2.5 20.5 7.25v9.5L12 21.5l-8.5-4.75v-9.5z"/><path d="M3.5 7.25 12 12l8.5-4.75M12 12v9.5"/>',
  calendar: '<rect x="3.5" y="5" width="17" height="16" rx="2.5"/><path d="M3.5 10h17M8 2.5v4M16 2.5v4"/>',
  hourglass: '<path d="M6 2.5h12M6 21.5h12"/><path d="M7.5 2.5V5c0 3 4.5 4.5 4.5 7s-4.5 4-4.5 7v2.5M16.5 2.5V5c0 3-4.5 4.5-4.5 7s4.5 4 4.5 7v2.5"/>',
  pencil: '<path d="M15.5 4.5a2.12 2.12 0 0 1 3 3L8 18l-4 1 1-4z"/><path d="M13.5 6.5l3 3"/>',
  lock: '<rect x="5" y="11" width="14" height="9.5" rx="2"/><path d="M8 11V7.5a4 4 0 0 1 8 0V11"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  foldRight: '<rect x="3.5" y="4" width="17" height="16" rx="2.5"/><path d="M15 4v16"/><path d="M8 9.5 10.5 12 8 14.5"/>',
  unfoldLeft: '<rect x="3.5" y="4" width="17" height="16" rx="2.5"/><path d="M15 4v16"/><path d="M10.5 9.5 8 12l2.5 2.5"/>',
};
function lineIcon(name) {
  const paths = LINE_ICON_PATHS[name];
  return paths ? `<svg class="line-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>` : '';
}
const CAT_ICONS = { Energy:'energy', Metals:'metals', Agriculture:'agriculture', 'Livestock/Dairy':'livestock', Softs:'softs', Indices:'indices', Currencies:'currencies', Bonds:'bonds', Crypto:'crypto' };
function catIcon(cat) { return lineIcon(CAT_ICONS[cat]); }
// Sidebar category order: most broadly-followed / popular first. Keep in sync with
// CATEGORY_POPULARITY in generate_html() (Python), which sets the same INDEX order.
const CATEGORY_POPULARITY = ['Indices','Crypto','Metals','Energy','Currencies','Agriculture','Bonds','Softs','Livestock/Dairy'];
// Chart palette — theme-aware. The values mirror the CSS theme tokens (--chart-*)
// so light/dark live in ONE source of truth (styles.css). applyChartTheme() pulls
// the active theme's values on load and on every switch; the literals below are
// the light fallback. Charts are SVG strings built from CHART_THEME.* at render
// time, so repopulating + re-rendering is enough to recolor them.
const CHART_THEME = {
  bg:'#f4f6fa',
  grid:'#c5cdd7',
  gridSoft:'#d9dee5',
  axis:'#aeb8c4',
  text:'#000000',
  bull:'#089981',         // LIGHT fallback (TradingView's light green/red; DARK overrides to its classic pair)
  bullWick:'#089981',
  bear:'#f23645',
  bearWick:'#f23645',
  volume:'#8b98aa',
  volumeBull:'#0ea679',
  volumeBear:'#e53e3e',
  oi:'#52657f',
  oiCftc:'#52657f',       // CFTC report history (baseline)
  oiCme:'#0ea679',        // (unused, kept for theme stability)
  oiYf:'#e8853a',         // yfinance fallback (estimated / lower quality)
  oiSeasonal:'#b45309',   // OI seasonal-tendency overlay (dashed, opt-in; never a card)
  spread:'#7c3aed',       // calendar spread (front - next)
  spreadPremium:'#0ea679', // spread line above 0 (premium); own token, NOT bull — a preset may recolour bull
  spreadDiscount:'#e53e3e', // spread line at or below 0 (discount); green/red like the volume pane
  setupBull:'#16a34a',    // the 3/3 period band; own tokens, NOT bull/bear — "Black on White" paints both black
  setupBear:'#dc2626',
  setupEnd:'#f59e0b',     // the day a 3/3 period ended
  trend:'#000000',        // Macro-Shift user trend lines (black light / white dark)
  season5y:'#1a56db',     // Seasonals curves, each >= 3:1 on its theme's chart ground
  season10y:'#9333ea',
  season15y:'#0b8a63',
  seasonMax:'#c75a12',
  cotLong:'#0b8a63',      // COT bars: net long / above the hedging midpoint (dark: the exported cards' #0ea679)
  cotShort:'#d63a3a'
};
const _CHART_THEME_VARS = {
  bg:'--chart-bg', grid:'--chart-grid', gridSoft:'--chart-grid-soft', axis:'--chart-axis', text:'--chart-text',
  bull:'--chart-bull', bullWick:'--chart-bull-wick', bear:'--chart-bear', bearWick:'--chart-bear-wick',
  volume:'--chart-volume', volumeBull:'--chart-volume-bull', volumeBear:'--chart-volume-bear',
  oi:'--chart-oi', oiCftc:'--chart-oi-cftc', oiCme:'--chart-oi-cme', oiYf:'--chart-oi-yf',
  oiSeasonal:'--chart-oi-seasonal', spread:'--chart-spread',
  spreadPremium:'--chart-spread-premium', spreadDiscount:'--chart-spread-discount',
  setupBull:'--chart-setup-bull', setupBear:'--chart-setup-bear', setupEnd:'--chart-setup-end',
  trend:'--chart-trend',
  season5y:'--chart-season-5y', season10y:'--chart-season-10y', season15y:'--chart-season-15y', seasonMax:'--chart-season-max',
  cotLong:'--chart-cot-long', cotShort:'--chart-cot-short'
};
// Pull the active theme's --chart-* tokens into CHART_THEME (mutates in place).
function applyChartTheme() {
  const s = getComputedStyle(document.documentElement);
  for (const k in _CHART_THEME_VARS) {
    const v = s.getPropertyValue(_CHART_THEME_VARS[k]).trim();
    if (v) CHART_THEME[k] = v;
  }
}


// ── Chart style options (companion to CHART_THEME; read by every candle surface) ──
// `border`: candle-body outline. null = none (stroke == fill); a hex string = that colour;
// 'darken' = a darker shade of the fill colour (candlePaint() resolves it per candle).
const CHART_STYLE_DEFAULT = { candle: 'filled', wick: 'thin', width: 'normal', grid: 'normal', border: null };
let CHART_STYLE = { ...CHART_STYLE_DEFAULT };

// ── Candle painting: ONE definition, used by every surface that draws candles ──
// Up and down are NOT always separated by colour. The built-in "Black on White"
// preset paints bull and bear the same black and tells them apart purely by the
// hollow up-body, so a renderer that reads CHART_THEME.bull/bear and ignores
// CHART_STYLE collapses into a single black mass — which is exactly what the
// Macro-Shift and Weekly-Outlook charts did until 2026-09-01, and what the
// TradingView widget did with its candleStyle-only overrides. Never pick candle
// colours at the call site; ask candlePaint().
function chartDarkenHex(hex) {
  const m = /^#?([0-9a-fA-F]{6})$/.exec(hex || '');
  if (!m) return hex || '#000000';
  const n = parseInt(m[1], 16), d = v => Math.max(0, Math.round(v * 0.66));
  return '#' + ((1 << 24) | (d((n >> 16) & 255) << 16) | (d((n >> 8) & 255) << 8) | d(n & 255)).toString(16).slice(1);
}
// Body fill / outline / wick for one candle, resolved from CHART_STYLE + CHART_THEME.
// A hollow body is `fill:'none'`, so callers MUST draw the wick as two guarded
// segments (above and below the body) — a single high→low line shows straight
// through a hollow body.
function candlePaint(up) {
  const hollow = CHART_STYLE.candle === 'hollow';
  const border = CHART_STYLE.border;      // null | hex | 'darken'
  const col = up ? CHART_THEME.bull : CHART_THEME.bear;
  const stroke = !border ? col : (border === 'darken' ? chartDarkenHex(col) : border);
  return {
    hollow, border,
    fill: (hollow && up) ? 'none' : col,
    stroke,
    strokeW: border ? 1 : (hollow ? 1 : 0.5),
    // Wicks follow the body outline whenever one is set, else their own wick colour.
    wick: border ? stroke : (up ? CHART_THEME.bullWick : CHART_THEME.bearWick),
    wickW: CHART_STYLE.wick === 'thick' ? 2 : CHART_STYLE.wick === 'medium' ? 1.5 : 1,
  };
}
// Body width as a fraction of one x-slot.
function candleWidthFactor() {
  return CHART_STYLE.width === 'narrow' ? 0.55 : CHART_STYLE.width === 'wide' ? 0.85 : 0.7;
}
// Close-only polyline for the 'line' candle style — the one style that replaces the
// bodies entirely. `pts` = [{x, y}]; returns '' when there is nothing to draw.
function candleLinePath(pts) {
  let d = '';
  for (const p of pts) {
    if (!Number.isFinite(p.y)) continue;
    d += `${d ? 'L' : 'M'}${p.x.toFixed(1)} ${p.y.toFixed(1)}`;
  }
  return d ? `<path d="${d}" fill="none" stroke="${CHART_THEME.bull}" stroke-width="1.5"/>` : '';
}

// ── COT bar layout: ONE definition, used by every surface that draws the COT pane ──
// Every bar stands on its report's collection date — the CFTC's "as of" day, the same
// `date` the OI pane puts its point on — so a bar and the OI point of the same report are
// always one above the other.
//
// Until then the interior bars were spread evenly between the first and the last (2026-09-01:
// weekly reports land 4, 5 or 6 candles apart, and the uneven gaps read as a ragged comb).
// Since 2026-12-16 the CFTC reports positions twice a week, Monday and Wednesday, so the
// gaps alternate 2 and 3 trading days by design, and evening them out moved bars off their
// dates by days: corn's report of Mon 2026-12-14 stood ~2.7 sessions early at 6M, its
// 2026-12-08 one 3.5. The gaps are the schedule now, not noise to smooth away. Do NOT
// return to an even division either — of the span or of the pane width (the older bug,
// where a series that starts 2021-06-08 was stretched across a 20y pane).
//
// `xs` = true x per report, ascending. Returns them unchanged plus the smallest gap between
// two neighbouring reports, which the bar width is derived from, so a Monday and a Wednesday
// bar never overlap. Reports that snap to the same candle (a range too coarse to separate
// them) have no gap to measure; then the caller's fallback step stands.
function cotBarLayout(xs, fallbackStep) {
  let step = Infinity;
  for (let i = 1; i < xs.length; i++) {
    const gap = xs[i] - xs[i - 1];
    if (gap > 0 && gap < step) step = gap;
  }
  return { xs: xs.slice(), step: Number.isFinite(step) ? step : fallbackStep };
}

// ── COT Hedging Program: ONE definition, shared by every surface that draws or reads it ──
// The program reads the net against the MIDPOINT of its own trailing window, never against
// zero. The side of zero is a per-market constant — commercials are the natural seller in a
// producer-hedged market and the natural buyer in the Treasuries — which is exactly why the
// plain COT-net signal was dropped from the score on 2026-08-29; the side of the midpoint is
// what moves. Drawn against zero, the pane says the opposite of the verdict beside it on
// every structurally one-sided market (the pound's net is long all year and its column reads
// bearish; USDX's is short all year and reads bullish).
//
// `cot_hedge` in screener.json is this same read at 182 days (`_screener_cot_hedge_signal`,
// screener.py). Keep the two in step: the Futures/Charts pane may widen the window to the
// selected 12M range, but anything reporting the screener's verdict draws the 6M one. On screen
// every bar is read against the window up to its own report (cotHedgeRows); an exported card has
// one level for its whole window.
//
// Anchored on the series' OWN last report, never on today — a store that has not been
// refreshed for a while is then read like a fresh one, the way the generator reads it.
const COT_HEDGE_WINDOW_DAYS = 182;   // 6 months: the window the screener's COT Hedging column reports

// The net of one CFTC report: `cot_net` where the fetch recorded one, the commercial book
// otherwise. Which cohort that is varies per market (`cot_label`) — see screener.py.
function cotNetOf(row) {
  return (row && row.cot_net !== undefined && row.cot_net !== null) ? row.cot_net : (row && row.comm_net);
}

// The reports inside the trailing `days` window, ascending. `series` must be sorted
// (normalizeCotSeries).
function cotHedgeWindow(series, days) {
  if (!series || !series.length) return [];
  const last = new Date(series[series.length - 1].date);
  if (isNaN(last)) return [];
  // In UTC, like the report dates themselves: 182 days are 26 weekly reports exactly, and counted
  // in local time a change to or from summer time in between dropped the oldest one.
  const cutoff = new Date(last);
  cutoff.setUTCDate(cutoff.getUTCDate() - (days || COT_HEDGE_WINDOW_DAYS));
  return series.filter(d => { const dt = new Date(d.date); return dt >= cutoff && dt <= last; });
}

// min / max / midpoint of a window's nets — the level the bars are coloured against.
// null when the window carries no reading at all.
function cotHedgeLevels(rows) {
  const vals = (rows || []).map(cotNetOf).filter(v => v !== null && v !== undefined && Number.isFinite(Number(v))).map(Number);
  if (!vals.length) return null;
  const min = Math.min(...vals), max = Math.max(...vals);
  return { min, max, threshold: (min + max) / 2 };
}

// The levels report `i` was read against on its own day: the window ends at that report, not at
// the newest one. A chart that reaches further back than the window needs this per bar. Against
// today's midpoint a third of a year's reports take the other colour than the signal had then.
function cotHedgeAt(series, i, days) {
  return cotHedgeLevels(cotHedgeWindow(series.slice(0, i + 1), days));
}

// The reports `visible` lets through, each with the midpoint it was read against (`mid`). Pass the
// full series: a clipped one would give the first bars a shorter window.
function cotHedgeRows(series, visible, days) {
  const rows = [];
  series.forEach((row, i) => {
    const net = cotNetOf(row);
    if (net === null || net === undefined || !visible(row)) return;
    rows.push({ ...row, mid: cotHedgeAt(series, i, days).threshold });
  });
  return rows;
}

// The dashed midpoint under those bars: it steps halfway between two reports, so every bar stands
// on its own level, and runs on to the pane's edge at the newest one.
function cotHedgeLevelPath(xs, ys, x0, x1) {
  let d = `M${x0.toFixed(1)},${ys[0].toFixed(1)}`;
  for (let i = 1; i < xs.length; i++) d += `H${((xs[i - 1] + xs[i]) / 2).toFixed(1)}V${ys[i].toFixed(1)}`;
  return `<path d="${d}H${x1}" fill="none" stroke="${CHART_THEME.bull}" stroke-dasharray="4,3"/>`;
}

// The editable color tokens (order is only for robustness; UI groups live in settings.js).
const CHART_COLOR_TOKENS = [
  '--chart-bg', '--chart-grid', '--chart-grid-soft', '--chart-axis', '--chart-text',
  '--chart-bull', '--chart-bull-wick', '--chart-bear', '--chart-bear-wick',
  '--chart-volume', '--chart-volume-bull', '--chart-volume-bear',
  '--chart-oi', '--chart-oi-cftc', '--chart-oi-cme', '--chart-oi-yf',
  '--chart-spread', '--chart-spread-premium', '--chart-spread-discount', '--chart-trend'
];

const CHART_PRESETS_KEY = 'ch_chart_presets.v1';
const CHART_TZ_KEY = 'ch_timezone.v1';

// Card mode: presets and styles are NOT applied, so the exported PNGs
// stay stable no matter what the user has picked on screen.
function _isCardMode() {
  try { return !!new URLSearchParams(location.search).get('card'); } catch (e) { return false; }
}

// Paper cards (`?card=…&paper=1`): the chart on newsprint instead of in the app's palette (press
// ink on a cool sheet, one green and one vermilion for bull/bear), for a card that is printed or
// set into a light page. Card mode only: the in-app export never sees it.
const PAPER_CARD_COLORS = {
  '--chart-bg': '#fbfbf9', '--chart-grid': '#ddd9d0', '--chart-grid-soft': '#ebe8e1',
  '--chart-axis': '#c9c3b6', '--chart-text': '#17150f',
  '--chart-bull': '#39744b', '--chart-bull-wick': '#39744b', '--chart-bear': '#a8503f', '--chart-bear-wick': '#a8503f',
  '--chart-volume': '#8a8274', '--chart-volume-bull': '#39744b', '--chart-volume-bear': '#a8503f',
  '--chart-oi': '#6b6356', '--chart-oi-cftc': '#6b6356', '--chart-oi-cme': '#39744b', '--chart-oi-yf': '#7d641e',
  '--chart-oi-seasonal': '#7d641e',
  '--chart-spread': '#7d641e', '--chart-spread-premium': '#39744b', '--chart-spread-discount': '#a8503f',
  '--chart-trend': '#17150f',
  '--up': '#39744b', '--down': '#a8503f', '--up-text': '#39744b', '--down-text': '#a8503f', '--accent': '#7d641e',
};
function _isPaperCard() {
  try { return _isCardMode() && new URLSearchParams(location.search).get('paper') === '1'; } catch (e) { return false; }
}

// Read-only colored built-in presets shipped per theme, IN ADDITION to "Standard".
// "Standard" is the only built-in with colors:null (= CSS defaults); these carry explicit colors.
const THEME_BUILTIN_PRESETS = {
  light: [
    {
      // The light theme's candles until 2026-12-13, kept for anyone who read up/down by them.
      id: 'blue_coral_light', name: 'Blue/Coral', builtin: true,
      style: { border: 'darken' },
      colors: { '--chart-bull': '#6b89f0', '--chart-bull-wick': '#91a6f1', '--chart-bear': '#f3795f', '--chart-bear-wick': '#f3a08f' },
    },
    {
      id: 'black_on_white', name: 'Black on White', builtin: true,
      style: { candle: 'hollow', wick: 'thin', width: 'normal', grid: 'normal' },
      colors: {
        '--chart-bg': '#ffffff', '--chart-grid': '#d9d9d9', '--chart-grid-soft': '#ececec',
        '--chart-axis': '#a8a8a8', '--chart-text': '#000000',
        '--chart-bull': '#000000', '--chart-bull-wick': '#000000', '--chart-bear': '#000000', '--chart-bear-wick': '#000000',
        '--chart-volume': '#9a9a9a', '--chart-volume-bull': '#6b6b6b', '--chart-volume-bear': '#000000',
        '--chart-oi': '#555555', '--chart-oi-cftc': '#555555', '--chart-oi-cme': '#777777', '--chart-oi-yf': '#999999',
        '--chart-spread': '#444444', '--chart-trend': '#000000',
      },
    },
    {
      id: 'green_black_light', name: 'Green/Black', builtin: true,
      style: { candle: 'filled', wick: 'thin', width: 'normal', grid: 'normal', border: '#000000' },
      colors: {
        '--chart-bg': '#e8e8e8', '--chart-grid': '#cfcfcf', '--chart-grid-soft': '#dcdcdc',
        '--chart-axis': '#b0b0b0', '--chart-text': '#111111',
        '--chart-bull': '#43a047', '--chart-bull-wick': '#000000', '--chart-bear': '#000000', '--chart-bear-wick': '#000000',
        '--chart-volume': '#9a9a9a', '--chart-volume-bull': '#43a047', '--chart-volume-bear': '#000000',
        '--chart-oi': '#555555', '--chart-oi-cftc': '#555555', '--chart-oi-cme': '#43a047', '--chart-oi-yf': '#b06a1f',
        '--chart-spread': '#5a3fb0', '--chart-trend': '#000000',
      },
    },
  ],
  dark: [
    {
      id: 'green_white_on_black', name: 'Green on Black', builtin: true,
      style: { candle: 'hollow', wick: 'thin', width: 'normal', grid: 'normal' },
      colors: {
        '--chart-bg': '#000000', '--chart-grid': '#1a1a1a', '--chart-grid-soft': '#121212',
        '--chart-axis': '#333333', '--chart-text': '#cccccc',
        '--chart-bull': '#2ecc40', '--chart-bull-wick': '#2ecc40', '--chart-bear': '#ffffff', '--chart-bear-wick': '#ffffff',
        '--chart-volume': '#444444', '--chart-volume-bull': '#2ecc40', '--chart-volume-bear': '#cfcfcf',
        '--chart-oi': '#8a8a8a', '--chart-oi-cftc': '#8a8a8a', '--chart-oi-cme': '#2ecc40', '--chart-oi-yf': '#e8853a',
        '--chart-spread': '#b388ff', '--chart-trend': '#ffffff',
      },
    },
  ],
};
const STANDARD_PRESET = { id: 'standard', name: 'Standard', builtin: true, colors: null, style: null };
// Deep clone so the canonical constants are never aliased into the mutable store.
function _clonePreset(p) { return JSON.parse(JSON.stringify(p)); }
function _builtinPresetsFor(theme) { return (THEME_BUILTIN_PRESETS[theme] || []).map(_clonePreset); }
// Standard keeps CSS-default colours; the light variant draws candle outlines a shade darker than
// the fill (border:'darken') for definition on the light background. Dark Standard stays plain.
function _standardFor(theme) {
  const std = _clonePreset(STANDARD_PRESET);
  if (theme === 'light') std.style = { border: 'darken' };
  return std;
}

function _defaultPresetStore() {
  const mk = (theme) => ({ activeId: 'standard', presets: [_standardFor(theme), ..._builtinPresetsFor(theme)] });
  return { light: mk('light'), dark: mk('dark') };
}

// Read the preset store defensively (broken/missing JSON -> defaults; Standard enforced).
function loadPresetStore() {
  try {
    const raw = JSON.parse(localStorage.getItem(CHART_PRESETS_KEY) || 'null');
    if (!raw || !raw.light || !raw.dark) return _defaultPresetStore();
    for (const th of ['light', 'dark']) {
      const t = raw[th];
      if (!t || !Array.isArray(t.presets) || !t.presets.length) { raw[th] = _defaultPresetStore()[th]; continue; }
      // Keep only the user's own presets (ids are always 'p_…', see newPreset); regenerate built-ins
      // canonically so new/renamed/removed built-ins propagate and a retired built-in id is NOT kept
      // around as a stray "custom".
      const customs = t.presets.filter(p => p && typeof p.id === 'string' && p.id.startsWith('p_'));
      t.presets = [_standardFor(th), ..._builtinPresetsFor(th), ...customs];
      if (!t.presets.some(p => p && p.id === t.activeId)) t.activeId = 'standard';
    }
    return raw;
  } catch (e) { return _defaultPresetStore(); }
}

function savePresetStore(store) {
  try { localStorage.setItem(CHART_PRESETS_KEY, JSON.stringify(store)); } catch (e) {}
}

function getActivePreset(theme = currentTheme()) {
  const store = loadPresetStore();
  const t = store[theme] || store.light;
  return t.presets.find(p => p.id === t.activeId) || t.presets[0];
}

// Apply the active preset's inline vars + CHART_STYLE WITHOUT redrawing (for the
// initial load, before the other modules / the DOM are ready).
function applyActivePresetVars() {
  const root = document.documentElement;
  if (_isCardMode()) {
    CHART_COLOR_TOKENS.forEach(tok => root.style.removeProperty(tok));
    if (_isPaperCard()) Object.entries(PAPER_CARD_COLORS).forEach(([tok, v]) => root.style.setProperty(tok, v));
    CHART_STYLE = { ...CHART_STYLE_DEFAULT };
    applyChartTheme();
    return;
  }
  const preset = getActivePreset();
  if (!preset || !preset.colors) {
    CHART_COLOR_TOKENS.forEach(tok => root.style.removeProperty(tok));
    CHART_STYLE = { ...CHART_STYLE_DEFAULT, ...((preset && preset.style) || {}) };   // colours=CSS defaults, but honour style (e.g. Standard's border)
  } else {
    CHART_COLOR_TOKENS.forEach(tok => {
      const v = preset.colors[tok];
      if (v) root.style.setProperty(tok, v); else root.style.removeProperty(tok);
    });
    CHART_STYLE = { ...CHART_STYLE_DEFAULT, ...(preset.style || {}) };
  }
  applyChartTheme();
}

// As above + redraw the visible charts (after a theme switch / settings change).
function applyActivePreset() { applyActivePresetVars(); rerenderThemedCharts(); }

// ── Timezone (header clock only) ──
function getTimezone() {
  try { return localStorage.getItem(CHART_TZ_KEY) || 'auto'; } catch (e) { return 'auto'; }
}
function setTimezone(tz) {
  try { localStorage.setItem(CHART_TZ_KEY, tz || 'auto'); } catch (e) {}
}
function resolveTimezone() {
  const tz = getTimezone();
  if (tz && tz !== 'auto') return tz;
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'America/New_York'; }
  catch (e) { return 'America/New_York'; }
}

// ── Theme mode: Light / Dark / System (persisted; the visible charts repaint) ──
const THEME_MODE_KEY = 'ch_theme_mode';
function currentTheme() {   // the RESOLVED theme (data-theme); unchanged contract
  return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
}
// Stored mode; falls back to the legacy explicit ch_theme, else 'system'.
function getThemeMode() {
  try {
    const m = localStorage.getItem(THEME_MODE_KEY);
    if (m === 'light' || m === 'dark' || m === 'system') return m;
    const legacy = localStorage.getItem('ch_theme');
    if (legacy === 'light' || legacy === 'dark') return legacy;
  } catch (e) {}
  return 'system';
}
function _systemPrefersDark() {
  try { return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches); }
  catch (e) { return false; }
}
function resolveTheme(mode) {
  if (mode === 'dark') return 'dark';
  if (mode === 'light') return 'light';
  return _systemPrefersDark() ? 'dark' : 'light';   // 'system'
}
// Runtime: resolve the current mode, set data-theme, repaint everything.
function applyThemeMode() {
  document.documentElement.setAttribute('data-theme', resolveTheme(getThemeMode()));
  applyActivePreset();
}
// Persist a mode and apply it. Never called in card-mode.
function setThemeMode(mode) {
  const m = (mode === 'light' || mode === 'dark') ? mode : 'system';
  try { localStorage.setItem(THEME_MODE_KEY, m); localStorage.removeItem('ch_theme'); } catch (e) {}
  applyThemeMode();
  if (typeof refreshSettingsThemeUI === 'function') refreshSettingsThemeUI();
}
// Explicit light/dark (header toggle, key 't') — leaves 'system'.
function setTheme(theme) { setThemeMode(theme === 'dark' ? 'dark' : 'light'); }
function toggleTheme() { setTheme(currentTheme() === 'dark' ? 'light' : 'dark'); }
// Repaint the Futures (overview) chart + heatmap from the current CHART_THEME.
// SVG colors are baked in at render time, so a repaint is what actually recolors them.
function repaintOverviewThemed() {
  if (typeof chartState !== 'undefined' && chartState.key) {
    const meta = INDEX[chartState.key];
    const cat = meta && catCache[meta.slug];
    if (cat && cat[chartState.key] && typeof loadChart === 'function') {
      loadChart(cat[chartState.key]);
      renderCurveLine(cat[chartState.key], frontContractIndex(cat[chartState.key].contracts));   // its colors are baked in too
    }
  }
  if (typeof renderFuturesHeat === 'function') renderFuturesHeat();
}
// Set when the theme changes while the Futures tab is hidden. Every other tab
// self-heals via its PAGES `load`, but overview has `load: null`, so switchPage()
// consumes this flag to repaint the chart when the Futures tab is shown again.
let _overviewThemeDirty = false;
// Set when a board refresh lands while the Futures tab is hidden. That reload replaces every
// contract object — including the lazily-fetched chart_history hanging off them — so the
// chart left standing on the hidden tab is drawn from data the cache no longer holds, and it
// kept showing pre-refresh bars until the user clicked a market. switchPage() consumes this
// on the way back and re-establishes the chart from the refreshed category.
let _overviewDataDirty = false;
// Same idea for a market picked on Seasonals or Charts while the Futures tab was hidden:
// the three tabs share one selection (see setActiveMarket), but switchCommodity() measures
// the container it draws into, and a hidden page is 0px wide — so the Futures tab redraws
// on the way back in, not at the moment of the click.
let _overviewMarketDirty = false;
// Same idea for the Forex tab's TradingView pair chart: its theme is baked in at
// creation, so a theme switch while Forex is hidden must re-mount it on return.
let _fxThemeDirty = false;
// Repaint the chart surface that is currently visible so its SVG colors follow the
// new theme (CSS-styled surfaces recolor on their own via the tokens).
function rerenderThemedCharts() {
  try {
    if (!document.getElementById('overviewPage')?.hidden) repaintOverviewThemed();
    else _overviewThemeDirty = true;
    if (!document.getElementById('seasonalsPage')?.hidden && typeof renderSeasonalsPage === 'function') renderSeasonalsPage();
    if (!document.getElementById('smtPage')?.hidden && typeof renderSmtCharts === 'function') renderSmtCharts();
    if (!document.getElementById('screenerWeekly')?.hidden && typeof renderWeeklyOutlook === 'function') renderWeeklyOutlook();
    if (!document.getElementById('forexPage')?.hidden) {
      if (typeof repaintFxThemed === 'function') repaintFxThemed();
    } else if (typeof fxPairState !== 'undefined' && fxPairState) _fxThemeDirty = true;
    if (!document.getElementById('toolsPage')?.hidden && typeof reloadToolsCalendar === 'function') reloadToolsCalendar();
    if (!document.getElementById('bigchartPage')?.hidden && typeof repaintBigChartThemed === 'function') repaintBigChartThemed();
  } catch (e) { console.warn('theme rerender failed', e); }
}
// Initial theme: head script already set data-theme; re-assert from the stored mode
// (skip in card-mode, which is locked to dark), then populate CHART_THEME/CHART_STYLE
// WITHOUT a full repaint (DOM/other modules not ready; boot.js does the first render).
if (!_isCardMode()) document.documentElement.setAttribute('data-theme', resolveTheme(getThemeMode()));
applyActivePresetVars();
// Live-follow the OS when in 'system' mode (never in card-mode).
try {
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
    if (_isCardMode() || getThemeMode() !== 'system') return;
    document.documentElement.setAttribute('data-theme', resolveTheme('system'));
    applyActivePreset();
    if (typeof refreshSettingsThemeUI === 'function') refreshSettingsThemeUI();
  });
} catch (e) {}

function readWatchlist() {
  try {
    const raw = JSON.parse(localStorage.getItem(WATCHLIST_KEY) || '[]');
    const unique = [];
    for (const key of raw) {
      // This runs while core.js loads, before forex.js has defined isFxPairKey / fxPairLegsValid:
      // calling them here threw, the catch below returned [], and every reload started on an empty
      // watchlist (the next add then saved over the stored one). A pair is kept as written here;
      // renderWatchlist checks its legs once every file has loaded.
      const isPair = typeof key === 'string' && key.startsWith('fxpair:');
      const valid = isPair || !!INDEX[key];
      if (valid && !unique.includes(key)) unique.push(key);
    }
    return unique;
  } catch (e) {
    return [];
  }
}

let watchlist = readWatchlist();

function saveWatchlist() {
  localStorage.setItem(WATCHLIST_KEY, JSON.stringify(watchlist));
}

// Single source of truth for top-level pages. To add a page: add an entry here,
// a <section id="<id>Page"> below, and a nav button — switchPage / activePage /
// saved-page restore all derive from this list (no more parallel lists to miss). The keys 1-8
// follow this order, so it has to match the nav's.
const PAGES = [
  { id: 'overview',  load: null },
  { id: 'bigchart',  load: () => openBigChart() },   // beside Futures: the same market, maximized
  { id: 'forex',     load: () => openForex() },
  { id: 'screener',  load: () => openScreener() },
  { id: 'seasonals', load: () => renderSeasonalsPage() },
  { id: 'smt',       load: () => openSmt() },
  { id: 'tools',     load: () => openTools() },
  { id: 'settings',  load: () => openSettings() },
];
const PAGE_IDS = new Set(PAGES.map(p => p.id));

function switchPage(page) {
  const target = PAGE_IDS.has(page) ? page : 'overview';
  try { localStorage.setItem(ACTIVE_PAGE_KEY, target); } catch (e) {}
  // The Charts tab is a fixed-to-viewport, no-scroll surface: lock page scroll and hide the
  // risk-notice footer (which otherwise pushes the page past one screen). CSS does the rest.
  document.body.classList.toggle('bigchart-tab', target === 'bigchart');
  if (typeof startLiveLayer === 'function') {
    // Screener too: startLiveLayer self-gates to the Weekly Outlook via _liveLayerPage().
    // Charts (bigchart) starts here for the tab-return case and restarts again from
    // selectBigChartMarket(), which is where its cfg first exists (openBigChart is async).
    if (target === 'overview' || target === 'smt' || target === 'screener' || target === 'bigchart') startLiveLayer();
    else stopLiveLayer();
  }
  // Carry the shared market selection into the tab being opened (see setActiveMarket).
  if (currentKey && INDEX[currentKey]) {
    if (target === 'seasonals') seasonalState.key = currentKey;
    // Set before openBigChart() runs from the PAGES load hook below — it reads this first.
    if (target === 'bigchart' && typeof bigChartState !== 'undefined') bigChartState.key = currentKey;
  }
  document.querySelectorAll('[data-page-tab]').forEach(tab => {
    const active = tab.dataset.pageTab === target;
    tab.classList.toggle('active', active);
    if (active) {
      tab.setAttribute('aria-current', 'page');
      // Below 900px the tab bar is a row of its own and scrolls sideways once the tabs outgrow it;
      // bring the one you are on into view rather than leaving it past the edge.
      const bar = tab.parentElement;
      if (bar && bar.scrollWidth > bar.clientWidth) tab.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    } else tab.removeAttribute('aria-current');
  });
  for (const p of PAGES) {
    const el = document.getElementById(p.id + 'Page');
    if (el) el.hidden = p.id !== target;
  }
  const activeP = PAGES.find(p => p.id === target);
  if (activeP && activeP.load) activeP.load();
  reportActiveMarkets();              // Macro Shift has three of its own
  if (target === 'overview' && _overviewMarketDirty) {
    // A market picked on Seasonals or Charts while this tab was hidden. This supersedes the
    // other two flags: switchCommodity() re-establishes the chart from the category and
    // draws it in the current theme anyway.
    _overviewMarketDirty = false;
    _overviewDataDirty = false;
    _overviewThemeDirty = false;
    switchCommodity(currentKey);
  } else if (target === 'overview' && (_overviewDataDirty || _overviewThemeDirty)) {
    // Data wins over theme: refreshOverviewChart() repaints in the new theme either way,
    // and unlike a bare repaint it re-fetches a contract history the refresh threw away.
    const _needsData = _overviewDataDirty;
    _overviewDataDirty = false;
    _overviewThemeDirty = false;
    if (_needsData && typeof refreshOverviewChart === 'function') refreshOverviewChart();
    else repaintOverviewThemed();
  }
  // openForex() already rebuilt the heatmap with the current theme; just re-mount the
  // open TradingView pair chart so it follows the theme switched while Forex was hidden.
  if (target === 'forex' && _fxThemeDirty) { _fxThemeDirty = false; if (typeof remountFxPairChart === 'function') remountFxPairChart(); }
  renderWatchlist();
  window.scrollTo({ top: 0, behavior: scrollMotion() });
}

function activePage() {
  for (const p of PAGES) {
    if (p.id !== 'overview' && document.getElementById(p.id + 'Page')?.hidden === false) return p.id;
  }
  return 'overview';
}

// "Skip to content" (the first Tab stop, index.html): past the header and the 39-market sidebar
// into the open tab's own content, where the next Tab lands on its first control.
function skipToContent(e) {
  if (e) e.preventDefault();
  const page = document.querySelector('.page-view:not([hidden])');
  if (!page) return;
  const target = page.querySelector('main, .screener-wrap, .forex-wrap, .tools-wrap, .smt-wrap, .settings-wrap') || page;
  if (!target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
  target.focus();
}

// A list re-rendered through innerHTML drops keyboard focus with the element it replaces — picking
// a contract with Enter re-renders the forward curve, sorting re-renders the screener. Call before
// the render, run the result after it: focus returns to the element carrying the same
// data-focus-key, if focus was inside the container at all.
function keepFocusIn(container) {
  const el = document.activeElement;
  const key = container && el && el !== container && container.contains(el) ? el.dataset.focusKey : null;
  return () => { if (key) container.querySelector(`[data-focus-key="${CSS.escape(key)}"]`)?.focus(); };
}

// ── Flyouts opened from a button (Charts tab: + Indicators, the drawing tools, visibility) ──
// The button says whether it is expanded, the first entry takes focus, the arrow keys walk the
// entries, and Esc closes the flyout and hands focus back. `btnSel` is a selector and not the
// element, because the toolbars rebuild their buttons.
function openFlyout(fly, btnSel, close) {
  document.querySelector(btnSel)?.setAttribute('aria-expanded', 'true');
  const items = () => [...fly.querySelectorAll('button, input, select')].filter(b => !b.disabled);
  fly.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); return; }
    if ((e.key !== 'ArrowDown' && e.key !== 'ArrowUp') || !e.target.matches('button')) return;
    e.preventDefault();
    const list = items(), i = list.indexOf(e.target) + (e.key === 'ArrowDown' ? 1 : -1);
    list[(i + list.length) % list.length]?.focus();
  });
  items()[0]?.focus({ preventScroll: true });
}
function removeFlyout(id, btnSel) {
  const fly = document.getElementById(id);
  if (!fly) return;
  const hadFocus = fly.contains(document.activeElement);
  fly.remove();
  const btn = document.querySelector(btnSel);
  if (!btn) return;
  btn.setAttribute('aria-expanded', 'false');
  if (hadFocus) btn.focus({ preventScroll: true });
}

// ── In-page questions and notices ──
// window.alert / prompt / confirm are drawn by the browser, not by the page: another program's look
// under a "127.0.0.1:8000 says" heading, and they freeze the whole tab (the live candle and a running
// refresh's progress bar included) until answered. appAsk() is a native <dialog>, which brings its own
// focus trap, Esc and backdrop; appNotice() reports a failure without stopping anything.
// appAsk resolves the trimmed text when `value` is given (null on Cancel), otherwise true / false.
function appAsk({ title, message = '', value = null, confirmLabel = 'OK', danger = false }) {
  return new Promise(resolve => {
    const asksText = value !== null;
    const dlg = document.createElement('dialog');
    dlg.className = 'app-dialog';
    dlg.setAttribute('aria-labelledby', 'appDialogTitle');
    if (message) dlg.setAttribute('aria-describedby', 'appDialogMsg');
    dlg.innerHTML = '<form method="dialog">'
      + `<h2 class="app-dialog-title" id="appDialogTitle">${esc(title)}</h2>`
      + (message ? `<p class="app-dialog-msg" id="appDialogMsg">${esc(message)}</p>` : '')
      + (asksText ? `<input class="app-dialog-input" type="text" value="${esc(value)}" aria-labelledby="appDialogTitle" autocomplete="off" spellcheck="false">` : '')
      + '<div class="app-dialog-actions">'
      + '<button type="button" class="set-btn" data-dialog-cancel>Cancel</button>'
      + `<button type="submit" class="set-btn ${danger ? 'set-btn-danger' : 'set-btn-primary'}">${esc(confirmLabel)}</button>`
      + '</div></form>';
    const input = dlg.querySelector('input');
    const ok = dlg.querySelector('button[type="submit"]');
    const cancel = dlg.querySelector('[data-dialog-cancel]');
    let answer = asksText ? null : false;
    const sync = () => { ok.disabled = asksText && !input.value.trim(); };
    if (input) input.addEventListener('input', sync);
    cancel.addEventListener('click', () => dlg.close());
    dlg.querySelector('form').addEventListener('submit', (e) => {
      e.preventDefault();   // Cancel is type="button", so Enter in the field always means OK
      if (ok.disabled) return;
      answer = asksText ? input.value.trim() : true;
      dlg.close();
    });
    dlg.addEventListener('close', () => { dlg.remove(); resolve(answer); });
    document.body.appendChild(dlg);
    sync();
    dlg.showModal();
    if (input) { input.focus(); input.select(); }
    else (danger ? cancel : ok).focus();   // a destructive question starts on Cancel
  });
}
let _appNoticeTimer = null;
let _appNoticeAction = null;
// `action` ({ label, run }) adds one button beside the text — the Undo of a destructive click.
// Undo instead of asking first: the question would come before every Clear, the slip it guards
// against is rare, and an Undo also covers the Delete key. A notice with an action is a status,
// not an alert, and it does not take focus: the work under it carries on.
function appNotice(text, ms = 7000, action = null) {
  let el = document.getElementById('appNotice');
  if (!el) {
    el = document.createElement('div');
    el.id = 'appNotice';
    el.className = 'app-notice';
    el.hidden = true;
    el.innerHTML = '<span class="app-notice-text"></span>'
      + '<button type="button" class="app-notice-action" hidden></button>'
      + '<button type="button" class="app-notice-close" aria-label="Dismiss">' + lineIcon('close') + '</button>';
    el.querySelector('.app-notice-close').addEventListener('click', () => { el.hidden = true; _appNoticeAction = null; });
    el.querySelector('.app-notice-action').addEventListener('click', () => {
      const act = _appNoticeAction;
      _appNoticeAction = null;
      el.hidden = true;
      clearTimeout(_appNoticeTimer);
      if (act) act.run();
    });
    document.body.appendChild(el);
  }
  _appNoticeAction = action;
  el.setAttribute('role', action ? 'status' : 'alert');
  el.querySelector('.app-notice-text').textContent = text;
  const btn = el.querySelector('.app-notice-action');
  btn.hidden = !action;
  btn.textContent = action ? action.label : '';
  el.hidden = false;
  clearTimeout(_appNoticeTimer);
  _appNoticeTimer = setTimeout(() => { el.hidden = true; _appNoticeAction = null; }, ms);
}
// ── Settled-session dates ──
// The board speaks two date dialects: a bar's 'YYYY-MM-DD' and config's genDate ('Dec 11, 2026',
// _data_as_of_label in the generator). Both name a trading day, never a moment, so they are read
// as local calendar days — `new Date('2026-12-11')` would be UTC midnight, the day before in the
// Americas. Returns null for anything else rather than guessing.
const _BOARD_MONTHS = { Jan:0, Feb:1, Mar:2, Apr:3, May:4, Jun:5, Jul:6, Aug:7, Sep:8, Oct:9, Nov:10, Dec:11 };
function parseBoardDay(value) {
  if (!value) return null;
  if (value instanceof Date) return isNaN(value) ? null : new Date(value.getFullYear(), value.getMonth(), value.getDate());
  const s = String(value).trim();
  let m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
  if (m) return new Date(+m[1], +m[2] - 1, +m[3]);
  m = /^([A-Z][a-z]{2})\w*\.? (\d{1,2}),? (\d{4})$/.exec(s);
  if (m && m[1] in _BOARD_MONTHS) return new Date(+m[3], _BOARD_MONTHS[m[1]], +m[2]);
  return null;
}
// Is this bar still trading? `__live` alone does not say so: on a series that ends before the
// board's settled session, the quote can be that session's last print under the same flag (a Sunday
// showed "Live" over Friday's candle). Only a bar past the settled session is still forming.
function isFormingBar(bar) {
  if (!bar || !bar.__live) return false;
  const day = parseBoardDay(bar.date);
  const settled = parseBoardDay(window.__CONFIG__ && window.__CONFIG__.genDate);
  return !settled || !day || day > settled;
}
function prefersReducedMotion() {
  return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}
// For every scroll the app starts itself: 'smooth' only without the system's reduced-motion setting.
function scrollMotion() { return prefersReducedMotion() ? 'auto' : 'smooth'; }
// "Fri, Dec 11" — the weekday is the point: on a Sunday it says the board is Friday's.
// The year only when the day is far away: a settle is days old, and "Thu, Dec 31, 2026" on
// Jan 2 would widen the header for nothing.
function fmtSettleDay(d) {
  if (!d) return '–';
  const opts = { weekday: 'short', month: 'short', day: 'numeric' };
  if (Math.abs(Date.now() - d.getTime()) > 180 * 86400000) opts.year = 'numeric';
  return d.toLocaleDateString('en-US', opts);
}
// Undo window for a destructive click: long enough to notice what went, short enough that a
// stale Undo does not linger over the next piece of work.
const UNDO_NOTICE_MS = 10000;
// ── Selection state for assistive tech ──
// Segment controls, toggles and the market lists mark their pick with a class (.active / .on),
// which a screen reader never hears. One observer mirrors that class into aria-pressed (buttons
// in a segment) and aria-current (the market you are on), so no renderer has to remember it and
// a new one is covered the day it is written. Attributes only: nothing visible changes, and the
// card-mode PNGs are drawn from SVG, never from these buttons.
// Segments only: the drawing toolbar mixes tools with plain actions (Clear all, Undo), and an
// action announced as a toggle would be wrong, so it stays out; so do the "Hide both" actions.
const ARIA_PRESSED_SELECTOR = '.ctrl-btn, .fx-timeframe-btn, .draw-group-opt, '
  + '.draw-ctx-btn, .draw-ctx-swatch, .smt-chip, .wk-week-btn, .screener-view-tab';
const ARIA_CURRENT_SELECTOR = '.commodity-item';
function _syncSelectionAria(el) {
  if (!el || el.nodeType !== 1) return;
  const on = el.classList.contains('active') || el.classList.contains('on');
  if (el.matches(ARIA_PRESSED_SELECTOR) && !el.closest('.draw-vis-both')) {
    const v = on ? 'true' : 'false';
    if (el.getAttribute('aria-pressed') !== v) el.setAttribute('aria-pressed', v);
  } else if (el.matches(ARIA_CURRENT_SELECTOR)) {
    if (on) { if (el.getAttribute('aria-current') !== 'true') el.setAttribute('aria-current', 'true'); }
    else if (el.hasAttribute('aria-current')) el.removeAttribute('aria-current');
  }
}
function initSelectionAria() {
  const all = `${ARIA_PRESSED_SELECTOR}, ${ARIA_CURRENT_SELECTOR}`;
  document.querySelectorAll(all).forEach(_syncSelectionAria);
  if (typeof MutationObserver !== 'function') return;
  new MutationObserver(records => {
    for (const r of records) {
      if (r.type === 'attributes') { _syncSelectionAria(r.target); continue; }
      r.addedNodes.forEach(n => {
        if (n.nodeType !== 1 || n.namespaceURI === 'http://www.w3.org/2000/svg') return;   // chart SVGs hold no controls
        _syncSelectionAria(n);
        n.querySelectorAll(all).forEach(_syncSelectionAria);
      });
    }
  }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['class'] });
}

// The rendered width of SVG label text in the app's face, for layouts that cannot wrap (a legend
// inside an exported SVG). Falls back to an estimate where a canvas is not available.
let _svgTextCtx = null;
function svgTextWidth(text, px = 10, weight = 400) {
  try {
    _svgTextCtx = _svgTextCtx || document.createElement('canvas').getContext('2d');
    _svgTextCtx.font = `${weight} ${px}px Geist, system-ui, sans-serif`;
    return _svgTextCtx.measureText(String(text)).width;
  } catch (e) { return String(text).length * px * 0.62; }
}

function plural(n, one, many) { return `${n} ${n === 1 ? one : (many || one + 's')}`; }

// ── Keyboard accelerators (power users) ──
// 1–8 jump to the eight top tabs (in nav order), t toggles theme, / focuses a market search,
// ? opens the list in Settings → Keyboard, where these single keys can be switched off.
// Cmd/Ctrl+Z runs the Undo of a notice on screen. Suppressed while typing in a field (Esc blurs
// it) and in the card-mode export.
const SINGLE_KEYS_KEY = 'charthorizon.singleKeys.v1';
function singleKeysOn() {
  try { return localStorage.getItem(SINGLE_KEYS_KEY) !== 'off'; } catch (e) { return true; }
}
function setSingleKeys(on) {
  try { localStorage.setItem(SINGLE_KEYS_KEY, on ? 'on' : 'off'); } catch (e) {}
}
function _isTypingTarget(el) {
  if (!el) return false;
  const tag = el.tagName;
  return tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || el.isContentEditable;
}
document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && (e.key === 'z' || e.key === 'Z')
      && _appNoticeAction && !_isTypingTarget(e.target) && !document.querySelector('dialog[open]')) {
    e.preventDefault();
    document.querySelector('#appNotice .app-notice-action').click();
    return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (document.body.classList.contains('card-mode') || document.body.classList.contains('fx-card-mode')) return;
  if (document.querySelector('dialog[open]')) return;   // an open question keeps its keys: no tab switch behind it
  if (e.target.classList && e.target.classList.contains('aside-filter-input') && asideFilterKey(e)) return;
  const typing = _isTypingTarget(e.target);
  if (e.key === 'Escape' && typing) { e.target.blur(); return; }
  if (typing) return;
  if (e.target.classList && e.target.classList.contains('commodity-item')
      && ['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
    e.preventDefault();
    if (e.key === 'Home' || e.key === 'End') {
      const items = _sidebarItems(e.target.closest('aside'));
      const t = e.key === 'Home' ? items[0] : items[items.length - 1];
      if (t) { t.focus(); t.scrollIntoView({ block: 'nearest' }); }
    } else moveSidebarFocus(e.target, e.key === 'ArrowDown' ? 1 : -1);
    return;
  }
  // Rows, sortable headers and tiles that open something take focus (tabindex="0") without being
  // buttons, so Enter and Space did nothing on them. Give them a button's keys.
  if ((e.key === 'Enter' || e.key === ' ') && e.target.matches('[tabindex="0"][onclick]:not(a, button)')) {
    e.preventDefault(); e.target.click(); return;
  }
  if (!singleKeysOn()) return;
  if (e.key >= '1' && e.key <= '8') {
    const p = PAGES[+e.key - 1];
    if (p) { e.preventDefault(); switchPage(p.id); }
  } else if (e.key === 't' || e.key === 'T') {
    e.preventDefault(); toggleTheme();
  } else if (e.key === '?') {
    e.preventDefault();
    switchPage('settings');
    const card = document.getElementById('settingsShortcuts');
    if (card) { card.scrollIntoView({ block: 'center' }); card.querySelector('[role="heading"]')?.focus({ preventScroll: true }); }
  } else if (e.key === '/') {
    e.preventDefault();
    // On a tab with a market list, "/" filters that list; everywhere else it searches the Screener.
    const f = visibleSidebarFilter();
    if (f) { f.focus(); f.select(); return; }
    switchPage('screener');
    const s = document.getElementById('screenerSearch');
    if (s) { s.focus(); s.select(); }
  }
});

// ── One market across Futures, Seasonals and Charts ──
// Switching tabs must never switch market. Each of the three keeps its own *view* state
// (timeframe, contract mode, indicators, drawings), but they all read and write ONE
// selection, currentKey: a tab syncs from it on the way in (switchPage above) and calls
// this on the way out, whenever its own sidebar picks a market. switchCommodity() is the
// Futures half of it — that tab has no PAGES `load` hook, so it consumes the dirty flag
// instead of re-rendering while hidden.
function setActiveMarket(key) {
  if (!INDEX[key] || key === currentKey) return;
  currentKey = key;
  try { localStorage.setItem(LAST_MARKET_KEY, key); } catch (e) {}
  reportActiveMarkets();
  _overviewMarketDirty = true;
}

// What the open tab is about: the selected market, or the three Macro Shift compares.
function marketsOnScreen() {
  const keys = activePage() === 'smt' ? [smtState.a, smtState.b, smtState.c] : [currentKey];
  return [...new Set(keys)].filter(key => INDEX[key]);
}

// The local server keeps them in a file (start.py record_active_markets), because a background
// refresh fetches the markets on screen before every other one, and a warm start kicks its refresh
// before this page exists. Called wherever they change, sent once per change and after the task
// that changed them: a start draws the selected market and then reopens the last tab, and two
// requests could arrive the other way round. Never in card mode, which shows the market it exports,
// nor from a browser a script drives, and never the default market of a browser profile that has
// picked none (boot.js): none of these is a selection, and each would replace the one that is.
let _reportedMarkets = '', _reportTimer = null;
function reportActiveMarkets() {
  if (_isCardMode() || navigator.webdriver) return;
  clearTimeout(_reportTimer);
  _reportTimer = setTimeout(() => {
    const keys = marketsOnScreen(), stamp = keys.join();
    if (!stamp || stamp === _reportedMarkets) return;
    _reportedMarkets = stamp;
    fetch('/api/active-market', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ keys }),
    }).catch(() => {});      // only the order of the next refresh depends on it
  }, 0);
}

function activeMarketKey(context = activePage()) {
  return context === 'seasonals' ? seasonalState.key : currentKey;
}

// ── Screener (lean per-market signals from screener.json) ──

// A market's settled price as the lists show it (watchlist, Screener): the front month's, the
// contract the Futures and Charts tabs open on. The lists used to quote the continuous series,
// which settles on another month for weeks around a roll: natural gas read 3.444 in the watchlist
// beside 3.125 in the chart. `contract` names the month, so the two can be matched. A market
// without a priced contract falls back to its continuous series and says so.
function marketQuote(key) {
  const meta = INDEX[key];
  const cfg = meta && catCache[meta.slug] && catCache[meta.slug][key];
  if (!cfg) return null;
  const front = (cfg.contracts || [])[frontContractIndex(cfg.contracts)];
  if (front && Number.isFinite(front.last)) {
    return { close: front.last, pct: Number.isFinite(front.change_pct) ? front.change_pct : null,
      decimals: cfg.tick_decimals ?? 2, unit: cfg.unit || '', contract: front.contract_symbol || front.yf_symbol };
  }
  const hist = (getContinuousContract(cfg).history || []);
  if (!hist.length) return null;
  const last = hist[hist.length - 1];
  const prev = hist.length > 1 ? hist[hist.length - 2] : last;
  const close = Number(last.close);
  const prevClose = Number(prev.close);
  if (!Number.isFinite(close)) return null;
  const pct = prevClose ? ((close - prevClose) / prevClose * 100) : 0;
  return { close, pct, decimals: cfg.tick_decimals ?? 2, unit: cfg.unit || '', contract: 'Continuous' };
}
function watchlistQuote(key) { return isFxPairKey(key) ? fxPairQuote(key) : marketQuote(key); }

let _watchlistWasEmpty = null;   // renderWatchlist: the column's last shape ('empty' | 'folded' | 'open')

// ── Watchlist fold ──
// A filled watchlist can fold to the same 52px rail an empty one uses, so a narrow window gives
// its chart the width: below WATCHLIST_AUTO_FOLD_PX it folds on its own, and the fold button
// overrides that either way. A choice that matches the window's own default is stored as no
// choice, so the width decides again. Never in card mode: exported cards are drawn at the
// Futures column's width (see renderWatchlist).
const WATCHLIST_FOLD_KEY = 'charthorizon.watchlistFold.v1';   // 'folded' | 'open' | absent = by width
const WATCHLIST_AUTO_FOLD_PX = 1200;
function _watchlistFoldPref() {
  try { const v = localStorage.getItem(WATCHLIST_FOLD_KEY); return v === 'folded' || v === 'open' ? v : null; } catch (e) { return null; }
}
function watchlistFolded() {
  if (_isCardMode()) return false;
  const pref = _watchlistFoldPref();
  return pref ? pref === 'folded' : window.innerWidth < WATCHLIST_AUTO_FOLD_PX;
}
function toggleWatchlistFold() {
  const next = !watchlistFolded();
  const byWidth = window.innerWidth < WATCHLIST_AUTO_FOLD_PX;
  try {
    if (next === byWidth) localStorage.removeItem(WATCHLIST_FOLD_KEY);
    else localStorage.setItem(WATCHLIST_FOLD_KEY, next ? 'folded' : 'open');
  } catch (e) {}
  renderWatchlist();
  const btn = document.querySelector('.page-view:not([hidden]) .watchlist-fold');
  if (btn) btn.focus();
}
function _watchlistShape() {
  const empty = !watchlist.length && !_isCardMode();
  return empty ? 'empty' : (watchlistFolded() ? 'folded' : 'open');
}
// Crossing the auto-fold width re-renders the column (renderWatchlist then fires the resize the
// charts redraw on; the second pass finds the shape unchanged and stops).
window.addEventListener('resize', () => {
  if (_watchlistWasEmpty !== null && _watchlistShape() !== _watchlistWasEmpty) renderWatchlist();
});

function renderWatchlist() {
  watchlist = watchlist.filter(key => isFxPairKey(key) ? fxPairLegsValid(key) : INDEX[key]);
  // Never collapsed in card-mode: exported cards are drawn at the width of the Futures column, and
  // the collapsed column widened the chart from 880 to 1055, changing every card's proportions.
  const empty = !watchlist.length && !document.body.classList.contains('card-mode')
    && !new URLSearchParams(location.search).has('card');
  const folded = !empty && watchlistFolded();
  document.querySelectorAll('.watchlist-sidebar').forEach(panel => {
    const context = panel.dataset.watchlistContext || activePage();
    const activeKey = activeMarketKey(context);
    const body = panel.querySelector('[data-watchlist-body]');
    const count = panel.querySelector('[data-watchlist-count]');
    const addBtn = panel.querySelector('[data-watchlist-add]');
    if (count) count.textContent = watchlist.length === 1 ? '1 market' : `${watchlist.length} markets`;
    // An empty list collapses its column to a rail (styles.css, "An empty watchlist").
    panel.classList.toggle('is-empty', empty);
    panel.parentElement?.classList.toggle('watchlist-collapsed', empty);
    panel.classList.toggle('is-folded', folded);
    panel.parentElement?.classList.toggle('watchlist-folded', folded);
    const head = panel.querySelector('.watchlist-head');
    let fold = panel.querySelector('.watchlist-fold');
    if (!fold && head) {
      fold = document.createElement('button');
      fold.type = 'button';
      fold.className = 'watchlist-fold';
      fold.onclick = toggleWatchlistFold;
      head.prepend(fold);
    }
    if (fold) {
      const n = watchlist.length;
      const label = folded ? `Show watchlist (${n === 1 ? '1 market' : n + ' markets'})` : 'Fold watchlist';
      fold.hidden = empty;
      fold.innerHTML = lineIcon(folded ? 'unfoldLeft' : 'foldRight');
      fold.title = label;
      fold.setAttribute('aria-label', label);
      fold.setAttribute('aria-expanded', String(!folded));
    }
    if (addBtn) {
      const exists = watchlist.includes(activeKey);
      const name = INDEX[activeKey] ? INDEX[activeKey].display_name : 'this market';
      addBtn.disabled = exists;
      // On the folded rail a saved market shows a check, not a greyed "+" that reads as unavailable.
      if (folded) addBtn.innerHTML = exists ? lineIcon('check') : '+';
      else addBtn.textContent = empty ? '+' : (exists ? 'Saved' : '+ Market');
      addBtn.title = `Add ${name} to your watchlist`;
      addBtn.setAttribute('aria-label', exists ? `${name} is in your watchlist` : `Add ${name} to your watchlist`);
    }
    if (!body) return;
    if (!watchlist.length) {
      body.innerHTML = '<div class="watchlist-empty">No markets yet. Click ★ on a Screener row, or + Market above, to track one here.</div>';
      return;
    }
    body.innerHTML = watchlist.map(key => {
      const pair = isFxPairKey(key);
      const meta = pair ? null : INDEX[key];
      const name = pair ? fxPairLabel(key) : meta.display_name;
      const cat = pair ? 'FX Pair' : meta.category;
      const quote = watchlistQuote(key);
      const active = key === activeKey;
      const quoteHtml = quote
        ? `<span class="watchlist-quote"><span>${fmtNum(quote.close, quote.decimals)}</span>${fmtPctSpan(quote.pct)}</span>`
        : '';
      const metaText = quote && quote.contract ? `${cat} · ${quote.contract}` : cat;
      return `<div class="watchlist-item ${active ? 'active' : ''}" data-watchlist-item="${key}">
        <button class="watchlist-open" type="button" onclick="openWatchlistMarket('${key}', '${context}')">
          <span class="watchlist-name">${esc(name)}</span>
          <span class="watchlist-meta">${esc(metaText)}</span>
          ${quoteHtml}
        </button>
        <button class="watchlist-remove" type="button" onclick="removeFromWatchlist('${key}', event)" title="Remove" aria-label="Remove ${esc(name)} from watchlist">×</button>
      </div>`;
    }).join('');
  });
  // Collapsing or reopening the column changes the width every chart was drawn at; the resize
  // handlers (boot.js, the Weekly Outlook, the Charts tab) redraw them.
  const shape = empty ? 'empty' : (folded ? 'folded' : 'open');
  const changed = _watchlistWasEmpty !== null && _watchlistWasEmpty !== shape;
  _watchlistWasEmpty = shape;
  if (changed) window.dispatchEvent(new Event('resize'));
}

async function openWatchlistMarket(key, context = activePage()) {
  if (isFxPairKey(key)) {
    const p = parseFxPairKey(key);
    if (!p) return;
    switchPage('forex');
    openFxPairChart(p.baseKey, p.quoteKey, FX_CUR_BY_KEY[p.baseKey] || p.baseKey, FX_CUR_BY_KEY[p.quoteKey] || p.quoteKey);
    return;
  }
  if (!INDEX[key]) return;
  if (context === 'seasonals') {
    await selectSeasonalsMarket(key);
    return;
  }
  await switchCommodity(key);
}

function addCurrentToWatchlist(context = activePage()) {
  const key = activeMarketKey(context);
  if (!key || !INDEX[key] || watchlist.includes(key)) return;
  watchlist.push(key);
  saveWatchlist();
  renderWatchlist();
}

function removeFromWatchlist(key, event) {
  if (event) event.stopPropagation();
  const at = watchlist.indexOf(key);
  if (at < 0) return;
  watchlist = watchlist.filter(item => item !== key);
  saveWatchlist();
  renderWatchlist();
  const name = isFxPairKey(key) ? fxPairLabel(key) : (INDEX[key] || {}).display_name || key;
  // The next tile slides under the pointer, so a second click would take it too.
  appNotice(`${name} removed from the watchlist`, UNDO_NOTICE_MS, { label: 'Undo', run: () => {
    if (watchlist.includes(key)) return;
    watchlist.splice(Math.min(at, watchlist.length), 0, key);
    saveWatchlist();
    renderWatchlist();
    if (typeof renderScreener === 'function') renderScreener();
  } });
}

// ── Lazily load category data (fetch on first access) ──
// An in-flight map beside the cache: catCache[slug] is only set once the response has
// landed, so two callers in the same tick each fired a full category fetch (6-14 MB). The
// cold-start warm-up and switchCommodity() ask for the SAME slug at the same moment on
// every launch, so that duplicate was not hypothetical.
// Keyed by _dataReloadNonce too: applyRefreshedData() clears catCache and bumps the nonce
// when a board refresh lands, and a fetch still in flight from before that carries
// pre-refresh data — it must neither be handed to the reload nor written into the cache.
const _catInFlight = {};   // slug -> { nonce, promise }

async function loadCategory(slug) {
  if (catCache[slug]) return catCache[slug];
  const pending = _catInFlight[slug];
  if (pending && pending.nonce === _dataReloadNonce) return pending.promise;
  const nonce = _dataReloadNonce;
  const promise = (async () => {
    try {
      const res = await fetch(`${DATA_DIR}/data_${slug}.json?v=${DATA_VERSION}&r=${nonce}`, { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      if (nonce === _dataReloadNonce) catCache[slug] = data;   // stale generation: don't poison the cache
      return data;
    } catch (e) {
      console.error('Category load failed:', slug, e);
      return null;
    } finally {
      if (_catInFlight[slug] && _catInFlight[slug].nonce === nonce) delete _catInFlight[slug];
    }
  })();
  _catInFlight[slug] = { nonce, promise };
  return promise;
}

// ── Contract history: what a chart draws ──

// A session on which a contract did not trade can still carry a settlement, and Yahoo prints
// that as open = high = low = 0 with volume 0 and the settle as the close — seen on ICE
// listing days (OJH27 2025-09-30, CCU27 2025-10-01). Drawn, the candle's body runs from the
// settle down to zero and the price axis follows it, which squashes the whole contract into
// the top third of the pane. Such a bar is not drawn. The test is exact on purpose — all three
// zero AND no volume — so no real print can meet it, a negative one included (CL May 2020).
// Display only: the server's file keeps the row, and every contract-history fetch site runs
// its rows through drawableContractHistory() before storing them on the contract.
function isUntradedSettleBar(row) {
  return !!row && Number(row.open) === 0 && Number(row.high) === 0 && Number(row.low) === 0
    && Number(row.close) > 0 && !(Number(row.volume) > 0);
}

function drawableContractHistory(rows) {
  return Array.isArray(rows) ? rows.filter(r => !isUntradedSettleBar(r)) : [];
}

// Which chart a user drawing belongs to: the market AND the contract drawn, never the market
// alone (since 2026-11-08). A level drawn on GCZ26 means nothing on GCG27 — a different price,
// by the spread — nor on the continuous series, which is a contract of its own here
// (`symbol` null). The front month rolls, so a market-wide list carried every drawing onto the
// next contract at the wrong price. One definition for both drawing stores: the Charts tab's
// (draw.js) and Macro Shift's trend lines (smt.js).
function contractDrawScope(marketKey, symbol) {
  if (!marketKey) return null;
  return marketKey + '@' + (symbol || 'continuous');
}

// Drawings of an EXPIRED contract are deleted: neither tab can draw
// a contract again once its last trading day has passed, so they could only pile up unseen. The
// expiry is the board's own (`contract.expiry`, the generator's compute_expiry) and has to be
// remembered while the contract is still listed: an expired contract drops out of
// cfg.contracts, and with it the only place its date was written. Absence from the list is NOT
// taken as expiry — select_yfinance_contracts skips a live month Yahoo did not quote on that run.
// So the rule is exact and errs towards keeping: a scope with no remembered expiry (or the
// continuous series) is never deleted. One map for both stores, since a scope names one contract.
const DRAW_EXPIRY_KEY = 'charthorizon.drawingExpiry.v1';   // { 'gold@GCZ26.CMX': '2026-12-29' }
let _drawExpiries = null;
function _drawExpiryMap() {
  if (_drawExpiries) return _drawExpiries;
  try {
    const v = JSON.parse(localStorage.getItem(DRAW_EXPIRY_KEY) || '{}');
    _drawExpiries = (v && typeof v === 'object' && !Array.isArray(v)) ? v : {};
  } catch (e) { _drawExpiries = {}; }
  return _drawExpiries;
}
function _saveDrawExpiryMap() {
  try { localStorage.setItem(DRAW_EXPIRY_KEY, JSON.stringify(_drawExpiryMap())); } catch (e) {}
}
// Called by both tabs whenever they draw a non-empty list for a contract: cheap, writes only on change.
function noteDrawScopeExpiry(scope, expiry) {
  if (!scope || !/^\d{4}-\d{2}-\d{2}$/.test(String(expiry || ''))) return;
  const m = _drawExpiryMap();
  if (m[scope] === expiry) return;
  m[scope] = expiry;
  _saveDrawExpiryMap();
}
// The scopes whose contract's last trading day lies before today (local calendar day).
function expiredDrawScopes() {
  const d = new Date();
  const today = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const m = _drawExpiryMap();
  return Object.keys(m).filter(s => typeof m[s] === 'string' && m[s] < today);
}
function forgetDrawScopes(scopes) {
  const m = _drawExpiryMap();
  let changed = false;
  (scopes || []).forEach(s => { if (s in m) { delete m[s]; changed = true; } });
  if (changed) _saveDrawExpiryMap();
}

// ── Seasonals page ──

// Seasonal calendar: ONE definition, used by every surface that reads a date as a position in
// the year — the Seasonals tab's price curves (buildSeasonalCurve) and the Open-Interest
// seasonal overlay (indicators.js). A second copy would drift exactly where it must not: both
// index into the same 365-slot grid, and a leap-day handled differently in one of them shifts
// every curve after Feb 28 against the other by a day.
//
// Feb 29 has no slot (365 fixed days) — the caller decides whether to skip it or fold it into
// Feb 28's neighbourhood.
function dayOfYearNoLeap(dateStr) {
  const [year, month, day] = String(dateStr).slice(0, 10).split('-').map(Number);
  if (!year || !month || !day || (month === 2 && day === 29)) return null;
  const t = Date.UTC(2021, month - 1, day);
  const start = Date.UTC(2021, 0, 1);
  return Math.round((t - start) / 86400000);
}

function seasonalYear(dateStr) {
  return Number(String(dateStr).slice(0, 4));
}


function buildCommoditySidebarHtml(idPrefix, clickHandler) {
  const cats = {};
  for (const [k, v] of Object.entries(INDEX)) {
    (cats[v.category] ||= []).push([k, v]);
  }
  const rank = c => { const i = CATEGORY_POPULARITY.indexOf(c); return i === -1 ? 99 : i; };
  const orderedCats = Object.keys(cats).sort((a, b) => rank(a) - rank(b));
  // 39 markets in one column: a filter on top ("/" focuses it on these tabs), and the arrow keys
  // walk the list (see the keydown handler above and moveSidebarFocus).
  let html = `<div class="aside-filter"><input type="search" class="aside-filter-input" placeholder="Name or ticker  /"
      aria-label="Filter markets by name or ticker" autocomplete="off" spellcheck="false" oninput="filterCommoditySidebar(this)"></div>`;
  for (const cat of orderedCats) {
    html += `<div class="aside-section">
      <div class="aside-label" role="heading" aria-level="2">${catIcon(cat)}${esc(cat)}</div>`;
    for (const [k, v] of cats[cat]) {
      html += `<button class="commodity-item" id="${idPrefix}-${k}" type="button" data-ticker="${esc(v.ticker || '')}"${v.ticker ? ` title="${esc(v.display_name)} (${esc(v.ticker)})"` : ''} data-filter="${esc(_sidebarFilterWords(v.display_name, k, cat))}" onclick="${clickHandler}('${k}')">${esc(v.display_name)}</button>`;
    }
    html += `</div>`;
  }
  html += `<div class="aside-filter-empty" hidden>No market matches. Try a name or a ticker, like gold or CL.
      <button type="button" class="aside-filter-clear" onclick="clearSidebarFilter(this)">Clear filter</button></div>`;
  return html;
}

// A market's filter text: every word of its name, key and category, each also with its punctuation
// dropped ("E-mini S&P 500" answers to "e", "mini", "emini", "s", "p", "sp", "500"). Matching is by
// word start, so "co" finds Copper, Corn and Cocoa and not Bitcoin.
// The exchange root ("CL", "6E") is one of the words: it is what a futures trader types.
function _sidebarFilterWords(name, key, cat) {
  const words = new Set();
  `${name} ${key.replace(/_/g, ' ')} ${cat} ${(INDEX[key] || {}).ticker || ''}`.toLowerCase().split(/\s+/).forEach(part => {
    const joined = part.replace(/[^a-z0-9]/g, '');
    if (joined) words.add(joined);
    part.split(/[^a-z0-9]+/).forEach(w => { if (w) words.add(w); });
  });
  return ' ' + [...words].join(' ');
}

// The words a query is matched by, and the test itself: shared by the market lists and the Screener.
function _filterQueryWords(q) {
  return String(q || '').toLowerCase().split(/\s+/).map(w => w.replace(/[^a-z0-9]/g, '')).filter(Boolean);
}
function _filterHit(filterText, words) { return words.every(w => (filterText || '').includes(' ' + w)); }

// Show only the markets that have a word starting with every typed word; a category with none
// left disappears with its heading.
function filterCommoditySidebar(input) {
  const aside = input && input.closest('aside');
  if (!aside) return;
  const words = _filterQueryWords(input.value);
  let shown = 0;
  aside.querySelectorAll('.aside-section').forEach(sec => {
    let any = false;
    sec.querySelectorAll('.commodity-item').forEach(btn => {
      const hit = _filterHit(btn.dataset.filter, words);
      btn.hidden = !hit;
      if (hit) { any = true; shown++; }
    });
    sec.hidden = !any;
  });
  const empty = aside.querySelector('.aside-filter-empty');
  if (empty) empty.hidden = shown > 0;
  aside.classList.toggle('is-filtering', words.length > 0);   // drops the dividers between what is left
}

function clearSidebarFilter(btn) {
  const input = btn.closest('aside')?.querySelector('.aside-filter-input');
  if (!input) return;
  input.value = '';
  filterCommoditySidebar(input);
  input.focus();
}

// The visible market buttons of one sidebar, in order.
function _sidebarItems(aside) {
  return aside ? [...aside.querySelectorAll('.commodity-item')].filter(b => !b.hidden && !b.closest('[hidden]')) : [];
}
// ↑ / ↓ between markets (Home / End to the ends); ↑ from the first goes back to the filter.
function moveSidebarFocus(from, step) {
  const aside = from.closest('aside');
  const items = _sidebarItems(aside);
  const i = items.indexOf(from);
  if (step === -1 && i <= 0) { aside.querySelector('.aside-filter-input')?.focus(); return; }
  const next = items[Math.max(0, Math.min(items.length - 1, i + step))];
  if (next) { next.focus(); next.scrollIntoView({ block: 'nearest' }); }
}
// Keys inside the filter: ↓ to the first match, Enter opens it, Esc clears before it leaves.
// Returns true when the key was handled here.
function asideFilterKey(e) {
  const input = e.target, aside = input.closest('aside');
  const first = _sidebarItems(aside)[0];
  if (e.key === 'ArrowDown' && first) { e.preventDefault(); first.focus(); return true; }
  if (e.key === 'Enter' && first && input.value.trim()) {
    e.preventDefault();
    // An exact ticker wins over list order: "CL" is WTI, not the first name starting with those letters.
    const typed = _filterQueryWords(input.value).join('');
    const pick = _sidebarItems(aside).find(b => b.dataset.ticker && b.dataset.ticker.toLowerCase() === typed) || first;
    // The filter has done its job: with the text left standing the list stayed cut to one market.
    input.value = '';
    filterCommoditySidebar(input);
    pick.click();
    pick.focus();
    pick.scrollIntoView({ block: 'nearest' });
    return true;
  }
  if (e.key === 'Escape' && input.value) { e.preventDefault(); input.value = ''; filterCommoditySidebar(input); return true; }
  return false;
}
// The filter of the market list on screen, if this tab has one and it is visible.
function visibleSidebarFilter() {
  return [...document.querySelectorAll('.aside-filter-input')].find(i => i.offsetParent !== null) || null;
}

function initSidebar() {
  const sb = document.getElementById('sidebar');
  if (sb) sb.innerHTML = buildCommoditySidebarHtml('nav', 'switchCommodity');

  const mobile = document.getElementById('mobileSelect');
  if (mobile) mobile.innerHTML =
    Object.entries(INDEX).map(([k,v]) => `<option value="${k}">${v.display_name}</option>`).join('');
}

function initSeasonalsSidebar() {
  const sb = document.getElementById('seasonalsSidebar');
  if (sb) sb.innerHTML = buildCommoditySidebarHtml('seasonal-nav', 'selectSeasonalsMarket');
  updateSeasonalsSidebarActive();
}

function updateSeasonalsSidebarActive() {
  document.querySelectorAll('#seasonalsSidebar .commodity-item').forEach(btn => btn.classList.remove('active'));
  document.getElementById('seasonal-nav-' + seasonalState.key)?.classList.add('active');
}

// ── Interactive chart state ──

function fmtNum(n, dec) {
  if (n === null || n === undefined) return null;
  return Number(n).toLocaleString('en-US',{minimumFractionDigits:dec,maximumFractionDigits:dec});
}
// A signed percentage, coloured by side; a dash where there is none.
function fmtPctSpan(pct) {
  if (pct === null || pct === undefined || !Number.isFinite(Number(pct))) return '<span class="na">–</span>';
  return `<span class="${pct >= 0 ? 'pos' : 'neg'}">${pct >= 0 ? '+' : ''}${Number(pct).toFixed(2)}%</span>`;
}
function fmtInt(n) {
  if (n === null || n === undefined) return null;
  return Number(n).toLocaleString('en-US');
}
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
}

// Chart axis and crosshair dates: "Sep 15 '25". The bare ISO tail the axes used to print
// ("25-09-15") read as 25 September 2015. Built from the string, never through Date: a UTC-parsed
// "2025-09-15" is the 14th anywhere west of Greenwich.
const AXIS_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
function fmtAxisDate(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ''));
  return m ? `${AXIS_MONTHS[+m[2] - 1]} ${m[3]} '${m[1].slice(2)}` : String(iso || '');
}

// A date in running text: "Dec 24, 2026", the wording of the header stamp. Raw ISO dates stood
// beside it in the legends and tables.
function fmtBoardDate(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ''));
  return m ? `${AXIS_MONTHS[+m[2] - 1]} ${+m[3]}, ${m[1]}` : String(iso || '');
}

function fmtExpiry(iso) {
  if (!iso) return '<span class="na">–</span>';
  const d = new Date(iso + 'T00:00:00');
  if (isNaN(d)) return '<span class="na">–</span>';
  const wd = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'][d.getDay()];
  const today = new Date(); today.setHours(0,0,0,0);
  const days = Math.round((d - today) / 86400000);
  const daysTxt = days > 0 ? `in ${days} day${days === 1 ? '' : 's'}` : days === 0 ? 'today' : 'expired';
  const cls = (days >= 0 && days <= 14) ? 'expiry-soon' : '';
  return `<span class="${cls}">${wd}, ${fmtBoardDate(iso)}</span><div class="expiry-sub">${daysTxt}</div>`;
}

function getCurrentCfg() {
  const meta = INDEX[currentKey];
  return meta && catCache[meta.slug] ? catCache[meta.slug][currentKey] : null;
}


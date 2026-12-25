// bigchart.js — the maximized "Charts" tab.
//
// Renders ONE market's price-only candlesticks across four timeframes — D1 / W1 / 1M / 3M
// — all aggregated client-side from the same settled daily EoD history (now ~20Y deep,
// see fetch_yfinance.py). There is no intraday: the free yfinance feed is daily-only by
// design, so M1–H4 are deliberately absent.
//
// It reuses the Futures chart engine (loadChart) but keeps its OWN state object
// (bigChartState) instead of the global chartState the Futures tab mutates — monthly /
// quarterly intervals would otherwise break the Futures control bar, which only knows
// daily / weekly. renderBigChart swaps the global chartState for bigChartState
// synchronously around the (synchronous) loadChart call and restores it in a finally, so
// the engine reads the right state without threading a param through 500 lines.

let bigChartState = { key: null, tf: 'd1', interval: 'daily', range: '5y',
  showVolume: false, showOi: true, showCot: true, showOiSeasonal: false, cotHedging: false, showSpread: false, showDividers: false, zoomAnchorRight: true,
  // Active technical indicators (global, persisted): [{ id, type, params, color, visible }].
  // Loaded from localStorage in openBigChart so it survives reload and applies to every market.
  indicators: [],
  // _tfBeforeHedge remembers the timeframe a COT Hedge toggle jumped away from, so deactivating it
  // restores that timeframe (otherwise you'd be stranded on 6M/12M, unable to zoom back out).
  _tfBeforeHedge: null,
  // Default to the front-month (lead) contract; selectBigChartMarket resolves it per market and
  // falls back to continuous for markets with no tradable contract (USDX proxy, crypto, indices).
  chartMode: 'contract', contractSymbol: null, contractLabel: null,
  closeBasis: readCloseBasis('bigchart') };   // 'settle' | 'last' — this tab's own pick (chart.js)
let _bigChartInited = false;

// [id, interval, label, range, hidden]. The id is the button identity (6M/12M/D1 are all 'daily',
// so interval alone can't distinguish them). 6M/12M are NOT shown as timeframe buttons (hidden:true)
// — they're reachable only via the COT Hedge 6M/12M toggles, which set those ranges internally (the
// Hedging Program is gated to 6m/12m, like the Futures tab). D1 over 20Y would be ~5000 candles in a
// single SVG (heavy and unreadable), so daily caps at 5Y; the higher timeframes get the full history
// (quarterly over 20Y ≈ 80 candles, monthly ≈ 240 — both comfortable).
// Front Month on D1 opens on its last ~6 months of sessions. A contract's history reaches back to its
// listing and most of it is thin: in the 2026-09-12 contract-history cache (40 contracts) volume first
// reached a tenth of its own peak only 6 to 434 sessions before the end, 73 at the median, while D1 loads
// up to 5 years (CLV26: 1064 candles, the first three years dotted strokes). Only the opening window
// changes; the wheel zooms out and a double-click shows the whole history.
const BIGCHART_FRONT_MONTH_BARS = 126;
// The buttons name the candle, in words: "1M" read as a one-month window beside every other
// tab's 6M / 1Y / 5Y ranges. Ranges are written 6M / 1Y everywhere (RANGE_SHORT, chart.js).
const BIGCHART_TFS = [
  ['6m', 'daily', '6M', '6m', true],
  ['12m', 'daily', '1Y', '12m', true],
  ['d1', 'daily', 'Daily', '5y'],
  ['w1', 'weekly', 'Weekly', 'max'],
  ['1m', 'monthly', 'Monthly', 'max'],
  ['3m', 'quarterly', 'Quarterly', 'max'],
];

function initBigChartSidebar() {
  const sb = document.getElementById('bigchartSidebar');
  if (sb) sb.innerHTML = buildCommoditySidebarHtml('bigchart-nav', 'selectBigChartMarket');
  // Mobile picker (the sidebar is hidden below 900px, like every other tab's aside).
  const mobile = document.getElementById('bigchartMobileSelect');
  if (mobile) mobile.innerHTML = Object.entries(INDEX)
    .map(([k, v]) => `<option value="${k}">${esc(v.display_name)}</option>`).join('');
}

// Collapsible market sidebar (Charts tab only — it has no watchlist). Collapsing widens
// the chart; the state is persisted and re-applied on tab open.
const BIGCHART_SIDEBAR_KEY = 'charthorizon.bigchartSidebar.v1';   // 'collapsed' | 'expanded'

function _setBigChartSidebar(collapsed, persist) {
  const layout = document.querySelector('.bigchart-layout');
  if (layout) layout.classList.toggle('sidebar-collapsed', collapsed);
  const btn = document.getElementById('bigchartSidebarToggle');
  if (btn) {
    btn.textContent = collapsed ? '»' : '«';
    btn.title = collapsed ? 'Show markets' : 'Hide markets';
    btn.setAttribute('aria-expanded', String(!collapsed));
  }
  if (persist) { try { localStorage.setItem(BIGCHART_SIDEBAR_KEY, collapsed ? 'collapsed' : 'expanded'); } catch (e) {} }
}

function applyBigChartSidebar() {
  let collapsed = false;
  try { collapsed = localStorage.getItem(BIGCHART_SIDEBAR_KEY) === 'collapsed'; } catch (e) {}
  _setBigChartSidebar(collapsed, false);
}

function toggleBigChartSidebar() {
  const layout = document.querySelector('.bigchart-layout');
  const collapsed = !(layout && layout.classList.contains('sidebar-collapsed'));
  _setBigChartSidebar(collapsed, true);
  // Re-render so the chart fills (or yields) the reclaimed width; rAF lets the grid reflow first.
  const cfg = currentBigChartCfg();
  if (cfg) requestAnimationFrame(() => renderBigChart(cfg));
}

function renderBigChartTfBar() {
  const bar = document.getElementById('bigchartTfBar');
  if (!bar) return;
  const restoreFocus = keepFocusIn(bar);
  // By interval, not by id: COT Hedging sits on one of the hidden 6M / 1Y entries, which draw daily
  // candles, and by id no button was active then.
  bar.innerHTML = BIGCHART_TFS.filter(t => !t[4]).map(([id, interval, label]) =>
    `<button class="fx-timeframe-btn${bigChartState.interval === interval ? ' active' : ''}" type="button" data-focus-key="tf-${id}" onclick="setBigChartTf('${id}')">${label}</button>`
  ).join('');
  restoreFocus();
}

// The Panes control (Charts tab): the same boxes as on Futures (panesMenuHtml in chart.js), here
// always behind its button, because this row also carries contract, close, interval and indicators.
// OI and COT are CFTC report data (twice a week), so those are disabled (greyed) outside
// Daily/Weekly. COT Hedging re-scales the COT pane to a trailing window of 6 months or a year. The
// active window IS the current range, so no extra state: switching it on or picking a window shows
// COT and sets the timeframe. Leaving 6M/12M clears hedging (see setBigChartTf), so the box is
// never "checked but inert". Handlers mutate
// bigChartState and re-render through renderBigChart — the maximize/state-swap path — NOT loadChart
// directly like the Futures bindChartControls does, which would render into the global chartState.
function renderBigChartIndicatorBar() {
  const bar = document.getElementById('bigchartIndicatorBar');
  if (!bar) return;
  const restoreFocus = keepFocusIn(bar);
  const st = bigChartState;
  const oiCotAvail = paneShowsOiCot(st.interval);
  const cftc = title => (oiCotAvail ? title : 'Needs the Daily or Weekly timeframe (CFTC reports come twice a week)');
  const box = (key, label, on, title, disabled = false) =>
    `<label class="cot-filter-box${disabled ? ' disabled' : ''}" title="${title}">`
    + `<input type="checkbox" data-focus-key="pane-${key}" ${on ? 'checked' : ''} ${disabled ? 'disabled' : ''} onchange="toggleBigChartIndicator('${key}', this.checked)">`
    + `<span>${label}</span></label>`;
  const hedge = st.cotHedging && (st.range === '6m' || st.range === '12m');
  const win = (key, range, label, title) =>
    `<button class="fx-timeframe-btn${hedge && st.range === range ? ' active' : ''}" type="button" data-focus-key="${key}" aria-pressed="${hedge && st.range === range}" title="${title}" onclick="toggleBigChartIndicator('${key}', true)">${label}</button>`;
  bar.innerHTML = panesMenuHtml('bigchart',
    box('showVolume', 'Volume', st.showVolume, 'Show or hide the volume pane')
    + box('showOi', 'Open Interest', st.showOi && oiCotAvail, cftc('Show or hide the Open Interest pane (CFTC reports)'), !oiCotAvail)
    + box('showCot', 'COT', st.showCot && oiCotAvail, cftc('Show or hide the COT net-position pane (CFTC reports)'), !oiCotAvail)
    + box('showSpread', 'Spread', st.showSpread, SPREAD_TOGGLE_TITLE)
    + box('showOiSeasonal', 'OI Seasonal', st.showOiSeasonal && st.showOi && oiCotAvail, cftc(OI_SEASONAL_TOGGLE_TITLE), !oiCotAvail)
    + `<div class="panes-hedge">`
      + box(hedge && st.range === '12m' ? 'hedge12m' : 'hedge6m', 'COT Hedging', hedge,
          'Colours each COT report against the midpoint of its trailing window: green above, red below. Switches the chart to that window')
      + `<div class="fx-timeframe-bar" role="group" aria-label="COT Hedging window">`
      + win('hedge6m', '6m', '6M', 'The last 6 months: the same read as the Screener&rsquo;s COT Hedging column')
      + win('hedge12m', '12m', '1Y', 'The last year. The Screener&rsquo;s COT Hedging column reads 6 months')
      + `</div></div>`
    + box('showDividers', 'Dividers', st.showDividers, 'Vertical period dividers: one per month on Daily, one per year on Weekly, Monthly and Quarterly'),
    [st.showVolume, st.showOi && oiCotAvail, st.showCot && oiCotAvail, st.showSpread].filter(Boolean).length);
  restoreFocus();
}

function toggleBigChartIndicator(key, on) {
  // The two hedging windows: each picks its trailing window and turns the COT Hedging Program on.
  // The active window IS the current range (no extra state) — so turning one on just shows COT and
  // sets the timeframe; selecting the other moves off this one's range, making them exclusive.
  if (key === 'hedge6m' || key === 'hedge12m') {
    if (on) {
      // Remember where we came from (only on the first activation) so turning hedging off can
      // restore it — 6M/12M cap the chart at ~6/12 months, so without this you can't zoom back out.
      if (!bigChartState.cotHedging) bigChartState._tfBeforeHedge = bigChartState.tf;
      bigChartState.showCot = true;
      bigChartState.cotHedging = true;
      setBigChartTf(key === 'hedge6m' ? '6m' : '12m');   // re-renders bar + chart (keeps cotHedging on 6m/12m)
    } else {
      bigChartState.cotHedging = false;
      const back = bigChartState._tfBeforeHedge;
      bigChartState._tfBeforeHedge = null;
      if (back && back !== bigChartState.tf) { setBigChartTf(back); return; }   // restore the prior timeframe
      renderBigChartIndicatorBar();
      renderBigChart(currentBigChartCfg());
    }
    return;
  }
  // The overlay lives INSIDE the OI pane, so it cannot be the only thing switched on: checking it
  // with OI off would tick a box and draw nothing. Unchecking OI leaves this flag alone — coming
  // back to OI restores what was on, and the `showOi &&` gate in loadChart keeps it dormant.
  if (key === 'showOiSeasonal' && on) bigChartState.showOi = true;
  bigChartState[key] = !!on;
  renderBigChartIndicatorBar();   // re-sync dependent toggles
  renderBigChart(currentBigChartCfg());
}

// ══ Technical indicators (SMA/EMA/Bollinger overlays + RSI/Stoch/MACD/ATR panes) ══
// Global + persisted: one list in bigChartState.indicators, saved to localStorage and applied
// to every market. The math lives in indicators.js (computeIndicator); chart.js draws them. This
// block owns only the UI: the +Indicators add-menu, the chips, and the per-instance settings popover.
const BIGCHART_INDICATORS_KEY = 'charthorizon.indicators.v1';

function _loadBigChartIndicators() {
  let raw = [];
  try { raw = JSON.parse(localStorage.getItem(BIGCHART_INDICATORS_KEY) || '[]'); } catch (e) { raw = []; }
  if (!Array.isArray(raw) || typeof INDICATOR_DEFS === 'undefined') return [];
  // Keep only known types; normalize shape so a hand-edited / stale entry can't crash a render.
  return raw.filter(i => i && INDICATOR_DEFS[i.type]).map(i => ({
    id: i.id || _newIndicatorId(),
    type: i.type,
    params: (i.params && typeof i.params === 'object') ? i.params : {},
    color: i.color || INDICATOR_DEFS[i.type].color,
    visible: i.visible !== false,
  }));
}
function _saveBigChartIndicators() {
  try { localStorage.setItem(BIGCHART_INDICATORS_KEY, JSON.stringify(bigChartState.indicators || [])); } catch (e) {}
}
let _indicatorIdSeq = 0;
function _newIndicatorId() { _indicatorIdSeq += 1; return 'ind' + Date.now().toString(36) + (_indicatorIdSeq).toString(36); }

// Re-render the chips + re-draw the chart after any change.
function _refreshBigChartIndicators() {
  _saveBigChartIndicators();
  renderBigChartTaBar();
  renderBigChart(currentBigChartCfg());
}

// The control-row bar: chips for each active indicator + the +Indicators add button.
function renderBigChartTaBar() {
  const bar = document.getElementById('bigchartTaBar');
  if (!bar || typeof INDICATOR_DEFS === 'undefined') return;
  const dim = (typeof indicatorsHidden === 'function' && indicatorsHidden()) ? ' ta-hidden' : '';
  const chips = (bigChartState.indicators || []).map(ind => {
    const col = indicatorColor(ind);
    const name = esc(indicatorChipLabel(ind));
    return `<span class="ta-chip${dim}" id="ta-chip-${ind.id}">`
      + `<button class="ta-chip-main" type="button" title="Edit ${name}" aria-haspopup="dialog" aria-expanded="false" data-focus-key="ta-${ind.id}" onclick="openBigChartIndicatorSettings('${ind.id}', this.parentNode)">`
      + `<span class="ta-chip-dot" style="background:${col}"></span><span class="ta-chip-label">${name}</span></button>`
      + `<button class="ta-chip-x" type="button" title="Remove" onclick="removeBigChartIndicator('${ind.id}')" aria-label="Remove ${name}">✕</button>`
      + `</span>`;
  }).join('');
  const restoreFocus = keepFocusIn(bar);
  bar.innerHTML = chips
    + `<button class="ta-add-btn" type="button" data-focus-key="ta-add" aria-haspopup="true" aria-expanded="false" onclick="toggleBigChartIndicatorMenu(this)" title="Add a technical indicator">+ Indicators <span aria-hidden="true">▾</span></button>`;
  restoreFocus();
}

// ── add-menu flyout ──
function closeBigChartIndicatorMenu() { removeFlyout('bigchartTaMenu', '.ta-add-btn'); }
function toggleBigChartIndicatorMenu(btn) {
  if (document.getElementById('bigchartTaMenu')) { closeBigChartIndicatorMenu(); return; }
  closeBigChartIndicatorSettings();
  const fly = document.createElement('div');
  fly.id = 'bigchartTaMenu'; fly.className = 'ta-flyout ta-menu';
  fly.innerHTML = (typeof INDICATOR_MENU !== 'undefined' ? INDICATOR_MENU : []).map(grp =>
    `<div class="ta-menu-group">${esc(grp.group)}</div>`
    + grp.items.filter(t => INDICATOR_DEFS[t]).map(t =>
      `<button class="ta-menu-item" type="button" onclick="addBigChartIndicator('${t}')">`
      + `<span class="ta-chip-dot" style="background:${INDICATOR_DEFS[t].color}"></span>${esc(INDICATOR_DEFS[t].label)}</button>`).join('')
  ).join('');
  document.body.appendChild(fly);
  _positionFlyout(fly, btn);
  openFlyout(fly, '.ta-add-btn', closeBigChartIndicatorMenu);
}
function addBigChartIndicator(type) {
  if (typeof INDICATOR_DEFS === 'undefined' || !INDICATOR_DEFS[type]) return;
  bigChartState.indicators = bigChartState.indicators || [];
  bigChartState.indicators.push({ id: _newIndicatorId(), type, params: {}, color: INDICATOR_DEFS[type].color, visible: true });
  closeBigChartIndicatorMenu();
  _refreshBigChartIndicators();
}
function removeBigChartIndicator(id) {
  bigChartState.indicators = (bigChartState.indicators || []).filter(i => i.id !== id);
  closeBigChartIndicatorSettings();
  _refreshBigChartIndicators();
}

// ── per-instance settings popover (period/source/colour/delete) ──
function closeBigChartIndicatorSettings() {
  const p = document.getElementById('bigchartTaPop');
  if (p) removeFlyout('bigchartTaPop', `#ta-chip-${p.dataset.id} .ta-chip-main`);
}
function openBigChartIndicatorSettings(id, chipEl) {
  if (document.getElementById('bigchartTaPop')) { closeBigChartIndicatorSettings(); return; }
  closeBigChartIndicatorMenu();
  const ind = (bigChartState.indicators || []).find(i => i.id === id);
  if (!ind || typeof INDICATOR_FIELDS === 'undefined') return;
  const p = indicatorParams(ind);
  const fields = INDICATOR_FIELDS[ind.type] || [];
  const fieldHtml = fields.map(f => {
    if (f.kind === 'source') {
      const opts = INDICATOR_SOURCES.map(s => `<option value="${s}"${p[f.key] === s ? ' selected' : ''}>${s}</option>`).join('');
      return `<label class="ta-pop-row"><span>${esc(f.label)}</span><select onchange="updateBigChartIndicatorParam('${id}','${f.key}',this.value,'source')">${opts}</select></label>`;
    }
    const step = f.kind === 'num' ? '0.1' : '1';
    return `<label class="ta-pop-row"><span>${esc(f.label)}</span><input type="number" min="1" step="${step}" value="${esc(String(p[f.key]))}" onchange="updateBigChartIndicatorParam('${id}','${f.key}',this.value,'${f.kind}')"></label>`;
  }).join('');
  const pop = document.createElement('div');
  pop.id = 'bigchartTaPop'; pop.className = 'ta-flyout ta-pop'; pop.dataset.id = id;
  pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-label', `${indicatorChipLabel(ind)} settings`);
  pop.innerHTML = `<div class="ta-pop-head">${esc(indicatorChipLabel(ind))}</div>`
    + fieldHtml
    + `<label class="ta-pop-row"><span>Colour</span><input type="color" value="${esc(indicatorColor(ind))}" onchange="updateBigChartIndicatorColor('${id}',this.value)"></label>`
    + `<button class="ta-pop-del" type="button" onclick="removeBigChartIndicator('${id}')">Remove</button>`;
  document.body.appendChild(pop);
  _positionFlyout(pop, chipEl);
  openFlyout(pop, `#ta-chip-${id} .ta-chip-main`, closeBigChartIndicatorSettings);
}
function updateBigChartIndicatorParam(id, key, value, kind) {
  const ind = (bigChartState.indicators || []).find(i => i.id === id);
  if (!ind) return;
  ind.params = ind.params || {};
  if (kind === 'source') { ind.params[key] = value; }
  else {
    let v = kind === 'num' ? parseFloat(value) : parseInt(value, 10);
    if (!Number.isFinite(v) || v < 1) v = indicatorDefaults(ind.type)[key];   // reject junk → default
    ind.params[key] = v;
  }
  _refreshBigChartIndicators();
  // Refresh the popover heading (label may have changed, e.g. period edit).
  const pop = document.getElementById('bigchartTaPop');
  if (pop) { const h = pop.querySelector('.ta-pop-head'); if (h) h.textContent = indicatorChipLabel(ind); }
}
function updateBigChartIndicatorColor(id, color) {
  const ind = (bigChartState.indicators || []).find(i => i.id === id);
  if (!ind) return;
  ind.color = color;
  _refreshBigChartIndicators();
}

// Position a flyout under (or above, if it would overflow) its trigger, clamped to the viewport.
function _positionFlyout(fly, ref) {
  if (!ref) { fly.style.left = '20px'; fly.style.top = '80px'; return; }
  const r = ref.getBoundingClientRect();
  const fw = fly.offsetWidth, fh = fly.offsetHeight;
  let left = Math.min(r.left, window.innerWidth - fw - 8);
  let top = r.bottom + 6;
  if (top + fh > window.innerHeight - 8) top = Math.max(8, r.top - fh - 6);
  fly.style.left = Math.max(8, left) + 'px';
  fly.style.top = top + 'px';
}

// Close TA flyouts on an outside click / Escape (registered once).
document.addEventListener('mousedown', (e) => {
  const menu = document.getElementById('bigchartTaMenu');
  const pop = document.getElementById('bigchartTaPop');
  if (menu && !menu.contains(e.target) && !e.target.closest('.ta-add-btn')) closeBigChartIndicatorMenu();
  if (pop && !pop.contains(e.target) && !e.target.closest('.ta-chip')) closeBigChartIndicatorSettings();
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { closeBigChartIndicatorMenu(); closeBigChartIndicatorSettings(); }
});

// "Anchor right": when on (default), the mouse-wheel zoom keeps the right edge (newest bar)
// fixed so the chart doesn't shift — only the left side grows/shrinks. Off = zoom anchors at the
// cursor. Only affects the next wheel event, so no repaint is needed here.
function setBigChartZoomAnchor(on) {
  bigChartState.zoomAnchorRight = !!on;
}

// The user's Continuous / Front Month pick, persisted so a reload keeps it. Kept apart from
// bigChartState.chartMode on purpose: chartMode is what is DRAWN, and a market whose front
// month cannot be loaded falls back to continuous for itself. While the pick was read off
// chartMode, that one fallback switched every later market to continuous too, and every reload
// reset the tab to Front Month — on a roll day those are two different contracts (sugar,
// 2026-09-10: Front Month SBV26 at 18.64, Continuous SB=F already on SBH27 at 19.61).
const BIGCHART_MODE_KEY = 'charthorizon.bigchartMode.v1';   // 'frontMonth' | 'continuous'

function bigChartPreferredMode() {
  try { return localStorage.getItem(BIGCHART_MODE_KEY) === 'continuous' ? 'continuous' : 'frontMonth'; } catch (e) { return 'frontMonth'; }
}

// Continuous / Front-Month toggle. "Front Month" = the highest-volume LEAD contract
// (frontContractIndex — the actively-traded month, not the nearest by calendar). Disabled for
// markets with no tradable contract (USDX proxy, crypto, indices).
function renderBigChartContractBar() {
  const bar = document.getElementById('bigchartContractBar');
  if (!bar) return;
  const cfg = currentBigChartCfg();
  const idx = cfg ? frontContractIndex(cfg.contracts || []) : -1;
  const hasFront = idx >= 0 && cfg && cfg.contracts && cfg.contracts[idx] && !!cfg.contracts[idx].yf_symbol;
  const mode = bigChartState.chartMode === 'contract' ? 'frontMonth' : 'continuous';
  const restoreFocus = keepFocusIn(bar);
  const btn = (val, label, disabled, title) =>
    `<button class="fx-timeframe-btn${mode === val ? ' active' : ''}${disabled ? ' disabled' : ''}" type="button" data-focus-key="mode-${val}" ${disabled ? 'disabled' : ''} onclick="setBigChartContractMode('${val}', true)" title="${title}">${label}</button>`;
  bar.innerHTML =
    btn('continuous', 'Continuous', false, 'Native front-month continuous series') +
    btn('frontMonth', 'Front Month', !hasFront,
        hasFront ? 'Switch to the highest-volume front-month contract' : 'No tradable front-month contract for this market');
  restoreFocus();
  renderBigChartCloseBar();   // Last trade exists for a single contract only
}

// Close: Settle | Last trade — see "Close: Settle | Last trade" in chart.js.
function renderBigChartCloseBar() {
  const bar = document.getElementById('bigchartCloseBar');
  if (!bar) return;
  const restoreFocus = keepFocusIn(bar);
  bar.innerHTML = '<span class="ctrl-label">Close</span>' + closeBasisButtons(bigChartState, (val, label, active, disabled, title) =>
    `<button class="fx-timeframe-btn${active ? ' active' : ''}${disabled ? ' disabled' : ''}" type="button" data-focus-key="close-${val}" ${disabled ? 'disabled' : ''} onclick="setCloseBasis('bigchart', '${val}')" title="${title}">${label}</button>`);
  restoreFocus();
}

// Switch the visible source. Front-month lazy-loads the lead contract's own daily history via
// /api/contract-history (cached on the contract), then drives the engine's contract mode. Falls
// back to continuous when there is no tradable contract or the fetch yields nothing.
// `persist` marks the user's own click. The internal calls only re-resolve a market, so their
// fallback must never be recorded as the user's pick.
async function setBigChartContractMode(mode, persist) {
  if (persist) { try { localStorage.setItem(BIGCHART_MODE_KEY, mode === 'frontMonth' ? 'frontMonth' : 'continuous'); } catch (e) {} }
  const cfg = currentBigChartCfg();
  if (!cfg) return;
  // `settled`: continuous is what this market is meant to show (the user's pick, or a market with
  // no tradable contract at all), not a failed front-month fetch. Only then may it take over the
  // drawings a pre-2026-11-08 install kept per market (adoptLegacyDrawings, draw.js) — a fetch
  // that failed once would otherwise park the user's front-month drawings on the continuous.
  const toContinuous = (settled) => {
    bigChartState.chartMode = 'continuous';
    bigChartState.contractSymbol = null;
    bigChartState.contractLabel = null;
    if (settled && typeof adoptLegacyDrawings === 'function') adoptLegacyDrawings(bigChartState.key);
    renderBigChartContractBar();
    renderBigChart(cfg);
    if (typeof restartLiveLayer === 'function') restartLiveLayer();   // the drawn symbol changed
  };
  if (mode !== 'frontMonth') { toContinuous(true); return; }

  const contracts = cfg.contracts || [];
  const idx = frontContractIndex(contracts);
  const lead = idx >= 0 ? contracts[idx] : null;
  if (!lead || !lead.yf_symbol) { toContinuous(true); return; } // no tradable contract → continuous

  if (!(lead.chart_history && lead.chart_history.length)) {     // lazy fetch (mirrors smt.js), cached on the contract
    try {
      const url = `/api/contract-history?symbol=${encodeURIComponent(lead.yf_symbol)}&period=${CONTRACT_HISTORY_PERIOD}`;
      const res = await fetch(url);
      const payload = await res.json();
      const rows = res.ok ? drawableContractHistory(payload.history) : [];
      if (rows.length) lead.chart_history = rows;
    } catch (e) {}
  }
  if (currentBigChartCfg() !== cfg) return;                     // market changed while awaiting
  if (!(lead.chart_history && lead.chart_history.length)) { toContinuous(false); return; }   // fetch failed → continuous

  bigChartState.chartMode = 'contract';
  bigChartState.contractSymbol = lead.yf_symbol;
  bigChartState.contractLabel = lead.delivery_month_label || lead.label || lead.contract_symbol || lead.yf_symbol;
  if (typeof adoptLegacyDrawings === 'function') adoptLegacyDrawings(bigChartState.key);
  renderBigChartContractBar();
  renderBigChart(cfg);
  if (typeof restartLiveLayer === 'function') restartLiveLayer();     // the drawn symbol changed
}

function currentBigChartCfg() {
  const meta = INDEX[bigChartState.key];
  const cat = meta && catCache[meta.slug];
  return cat ? cat[bigChartState.key] : null;
}

// The live symbol for what this tab is drawing right now — resolved through the SAME
// getActiveChartSource() the renderer uses, state swap and all. live.js polls whatever this
// returns, and loadChart's injectLivePoint splices the tick from getActiveChartSource's
// liveSymbol; deriving the symbol a second way here is how the two would silently disagree
// (poll the continuous, paint the front month, and the live candle never appears). On the
// continuous series it is the contract the series settles on, not `=F` — see chart.js.
function bigChartActiveSymbol() {
  const cfg = currentBigChartCfg();
  if (!cfg) return null;
  const saved = chartState;
  chartState = bigChartState;
  try { return getActiveChartSource(cfg).liveSymbol || null; }
  finally { chartState = saved; }
}

// Floor for the maximized price pane. It is a floor, NOT a fit: with OI+COT open the panes alone
// reserve 196px, so past some window height the stack cannot fit whatever we put here — which is
// why .bigchart-main scrolls rather than clipping. (It used to clip, silently: 79px of axis and
// legend gone at a 1536x730 window, 329px at 1536x480, and every viewport below ~854px tall drew
// the identical chart because the old 280 floor had already bound.)
// The number is chosen from where it stops fitting, not by feel. Everything outside the price
// pane is fixed, and since the head and the controls take one row each (2026-12-25) that is about
// 517px with OI + COT open: the layout fits a window from 680px on, and one from 780px on with
// Volume open as well (measured at 1440 wide). A maximised Edge window on a 1080p screen at 125%
// scaling — the reported setup — is about 730 CSS px tall, so OI + COT fit there and 160 is not
// reached. Do not raise it without measuring again.
const BIGCHART_MIN_PRICE_H = 160;

// Swap the global chartState for ours, render through the shared engine, restore.
// loadChart is fully synchronous, so nothing observes the swapped value mid-flight.
function renderBigChart(cfg, refit = true) {
  if (!cfg) return;
  // Maximize so the WHOLE chart fits the viewport with no page scroll. Size the price pane
  // from the real geometry: measure the non-svg overhead (section-row label + legend + the
  // body's own padding) off the previous render, subtract the surrounding main padding, and
  // the section-row + svg + legend land exactly inside the window.
  const body = document.getElementById('bigchartBody');
  const main = body && body.closest('.bigchart-main');
  let priceH = 480, overheadUsed = 0;
  if (body) {
    const bodyTop = body.getBoundingClientRect().top;
    // Overhead = the body's non-svg chrome (section row above the chart + legend below + padding).
    // Measure it from the svg's own position — NOT body.height - svg.height: when the object-tree
    // panel is open the flex row stretches the body to the full .bigchart-main height, so body.height
    // over-reports the overhead and collapses priceH to its floor (and every later re-render, e.g. a
    // continuous↔front-month toggle, would read that same stretched height). The svg's top offset and
    // the legend's bottom are content positions, immune to that stretch.
    const prevSvg = body.querySelector('.chart-svg-wrap svg');
    const wrap = body.querySelector('.chart-svg-wrap');
    const legend = wrap ? wrap.nextElementSibling : null;
    const padBottom = parseFloat(getComputedStyle(body).paddingBottom) || 0;
    let overhead = 96;                          // first paint (no svg yet): close estimate, self-corrects
    if (prevSvg) {
      const svgR = prevSvg.getBoundingClientRect();
      const below = legend ? (legend.getBoundingClientRect().bottom - svgR.bottom) : 0;
      overhead = (svgR.top - bodyTop) + below + padBottom;
    }
    overheadUsed = overhead;
    const mainPadBottom = main ? (parseFloat(getComputedStyle(main).paddingBottom) || 0) : 0;
    // Height budget from .bigchart-main's OWN box, never window.innerHeight. Two reasons, both
    // of which showed up only off a Mac: (1) .bigchart-main is scrollable now (see below), and
    // innerHeight does not move when it scrolls, so the old form fed a shifting bodyTop into a
    // fixed total and the chart grew every time you scrolled it; clientHeight + the body's offset
    // WITHIN main cancel the scroll out. (2) On Windows the classic scrollbar is real layout,
    // and innerHeight counts it while clientHeight does not — macOS's overlay bars hide that.
    // main is locked to the viewport by .bigchart-layout{height:calc(100vh - 58px)}, so its
    // clientHeight is the viewport height by construction.
    const mainRect = main ? main.getBoundingClientRect() : null;
    const offsetInMain = mainRect ? (bodyTop - mainRect.top + main.scrollTop) : 0;
    const availBox = main ? main.clientHeight : (window.innerHeight - bodyTop);
    const avail = availBox - offsetInMain - mainPadBottom - 6;
    // Leave room for any active indicator panes (Volume/Spread, plus OI+COT in D1/W1) so the
    // whole stack still fits the viewport with no page scroll. 30 = the svg's own axis/x-label band.
    priceH = Math.max(BIGCHART_MIN_PRICE_H, Math.round(avail - overhead - 30 - panesHeight(bigChartState)));
  }
  const saved = chartState;
  chartState = bigChartState;
  try {
    const initialBars = bigChartState.chartMode === 'contract' && bigChartState.tf === 'd1' ? BIGCHART_FRONT_MONTH_BARS : 0;
    loadChart(cfg, { bodyId: 'bigchartBody', symId: 'bigchartSym', controls: false, panes: true, rollMarkers: false, priceH, wheelZoom: true, initialBars, drawings: true, rerender: () => renderBigChart(cfg) });
  } finally {
    chartState = saved;
  }
  // The overhead came off the previous render. A pane switched on can wrap the legend onto another
  // line, and the chart then stood that line (13px) past the window until the next render.
  if (refit && body) {
    const svg = body.querySelector('.chart-svg-wrap svg');
    const legend = svg && svg.closest('.chart-svg-wrap').nextElementSibling;
    if (svg) {
      const r = svg.getBoundingClientRect();
      const now = (r.top - body.getBoundingClientRect().top) + (legend ? legend.getBoundingClientRect().bottom - r.bottom : 0)
        + (parseFloat(getComputedStyle(body).paddingBottom) || 0);
      if (Math.abs(now - overheadUsed) > 1) return renderBigChart(cfg, false);
    }
  }
  // The drawing strip is 15 fixed icon buttons — 538px of them. That is TALLER than the chart on
  // any window below ~786px, and .bigchart-chartwrap is a stretch row, so the strip (not the
  // chart) decided the pane's height and put a scrollbar over a chart that visibly fit. Cap it to
  // the chart's own content height and let it scroll inside itself (CSS: overflow-y:auto). Measured
  // after the render, so it tracks whatever the chart actually came out as. A cap above its natural
  // height is a no-op, so on a tall window it simply stretches as before.
  if (body) {
    const strip = main && main.querySelector('.bigchart-drawbar');
    const svgWrap = body.querySelector('.chart-svg-wrap');
    const legendEl = svgWrap ? svgWrap.nextElementSibling : null;
    const lastEl = legendEl || svgWrap;
    if (strip && lastEl) {
      const padB = parseFloat(getComputedStyle(body).paddingBottom) || 0;
      const contentH = Math.round(lastEl.getBoundingClientRect().bottom - body.getBoundingClientRect().top + padB);
      strip.style.maxHeight = contentH > 0 ? contentH + 'px' : '';
    }
  }
  updateBigChartLatestBtn();
}

// "→| Aktuell": slide the visible window to the right edge (newest bars) at the CURRENT zoom
// level, so you can return to the present after zooming into older data without losing the zoom.
// loadChart stashes the full bar count on bigChartState._zoomN.
function jumpBigChartToLatest() {
  const N = bigChartState._zoomN;
  if (!Number.isFinite(N) || N < 2) return;
  if (!Number.isFinite(bigChartState.zoomStart) || !Number.isFinite(bigChartState.zoomEnd)) return;  // full view already shows latest
  const span = bigChartState.zoomEnd - bigChartState.zoomStart;
  const newStart = Math.max(0, N - 1 - span);
  if (newStart === bigChartState.zoomStart) return;   // already at the right edge
  bigChartState.zoomStart = newStart;
  bigChartState.zoomEnd = N - 1;
  renderBigChart(currentBigChartCfg());
}

// Enable the button only when zoomed in AND not already showing the newest bar.
function updateBigChartLatestBtn() {
  const btn = document.getElementById('bigchartLatestBtn');
  if (!btn) return;
  const N = bigChartState._zoomN;
  const zoomed = Number.isFinite(bigChartState.zoomStart) && Number.isFinite(bigChartState.zoomEnd);
  const atLatest = zoomed && Number.isFinite(N) && bigChartState.zoomEnd >= N - 1;
  const canJump = zoomed && !atLatest;
  btn.disabled = !canJump;
  btn.classList.toggle('disabled', !canJump);
}

// SVG colors are baked in at render time, so a theme switch needs a repaint (wired into
// core.js rerenderThemedCharts).
function repaintBigChartThemed() {
  const cfg = currentBigChartCfg();
  if (cfg) renderBigChart(cfg);
}

function setBigChartTf(id) {
  const tf = BIGCHART_TFS.find(t => t[0] === id);
  if (!tf) return;
  bigChartState.tf = tf[0];
  bigChartState.interval = tf[1];
  bigChartState.range = tf[3];
  // COT Hedging Program only applies to the 6M/12M trailing window — clear it elsewhere so the box
  // never shows checked-but-inert (mirrors the Futures tab clearing hedging on the 5Y range).
  if (bigChartState.range !== '6m' && bigChartState.range !== '12m') bigChartState.cotHedging = false;
  renderBigChartTfBar();
  renderBigChartIndicatorBar();   // refresh OI/COT/Hedging state for this timeframe
  renderBigChart(currentBigChartCfg());
}

async function selectBigChartMarket(key) {
  if (!INDEX[key]) return;
  bigChartState.key = key;
  if (typeof drawState !== 'undefined') drawState.selectedId = null;   // drawings are per market + contract
  if (typeof closeDrawContextMenu === 'function') closeDrawContextMenu();
  setActiveMarket(key);   // one selection across Futures / Seasonals / Charts (core.js)
  const meta = INDEX[key];
  document.querySelectorAll('#bigchartSidebar .commodity-item').forEach(b => b.classList.remove('active'));
  document.getElementById('bigchart-nav-' + key)?.classList.add('active');
  const mobile = document.getElementById('bigchartMobileSelect');
  if (mobile && mobile.value !== key) mobile.value = key;
  const catEl = document.getElementById('bigchartCat');
  const nameEl = document.getElementById('bigchartName');
  if (catEl) catEl.textContent = meta.category || '';
  if (nameEl) nameEl.textContent = meta.display_name || key;
  const bodyEl = document.getElementById('bigchartBody');
  if (bodyEl) bodyEl.innerHTML = '<div class="chart-empty">Loading…</div>';
  renderChartHeadQuote(bodyEl, [], 0);          // the new market's quote lands with its chart
  if (typeof renderChartSetup === 'function') renderChartSetup('bigchartSetup', key);
  const cat = await loadCategory(meta.slug);
  const cfg = cat && cat[key];
  if (!cfg) {
    if (bodyEl) bodyEl.innerHTML = '<div class="chart-empty">Data could not be loaded.</div>';
    return;
  }
  // A fast re-click may have moved on to a different market while we awaited the fetch.
  if (bigChartState.key !== key) return;
  renderBigChartContractBar();                 // reflect this market's front-month availability
  // The user's pick, never the previous market's chartMode, which may only be that market's
  // fallback. Both paths render and point the live overlay at the new market. switchPage() also
  // starts the layer, but it fires BEFORE openBigChart() has awaited the category — cfg is null
  // at that moment, so that start finds no symbol. This is the point where the chart is on screen.
  setBigChartContractMode(bigChartPreferredMode());
}

// Live, full-resolution resize. While the window is being dragged the browser fires a
// burst of resize events; requestAnimationFrame coalesces them into at most one render per
// frame, and each render rebuilds the SVG at the exact current container width and viewport
// height. So the chart tracks the drag in real time — no max-width down-scaling, no
// right-hand gap, pixel-perfect (full-resolution) at every step instead of snapping only
// after a debounce. Inert unless the Charts tab is the visible one.
let _bigChartResizeRaf = null;
window.addEventListener('resize', () => {
  if (document.getElementById('bigchartPage')?.hidden) return;
  if (_bigChartResizeRaf) return;
  _bigChartResizeRaf = requestAnimationFrame(() => {
    _bigChartResizeRaf = null;
    const cfg = currentBigChartCfg();
    if (cfg) renderBigChart(cfg);
  });
});

async function openBigChart() {
  if (!_bigChartInited) {
    initBigChartSidebar();
    bigChartState.indicators = _loadBigChartIndicators();   // global, persisted; ready before first render
    // The persisted pick, before the contract bar below first renders. Otherwise the bar shows
    // the Front Month default until selectBigChartMarket() has loaded the category.
    bigChartState.chartMode = bigChartPreferredMode() === 'continuous' ? 'continuous' : 'contract';
    _bigChartInited = true;
  }
  applyBigChartSidebar();
  renderBigChartTfBar();
  renderBigChartContractBar();
  renderBigChartIndicatorBar();
  renderBigChartTaBar();
  if (typeof renderDrawToolbar === 'function') renderDrawToolbar();
  // The market is the shared one: switchPage() has already set it from currentKey, which
  // boot.js restores from LAST_MARKET_KEY. This tab therefore keeps no market of its own —
  // the fallbacks only bite when the page is opened some other way.
  let key = bigChartState.key;
  if (!key || !INDEX[key]) {
    key = (typeof currentKey !== 'undefined' && INDEX[currentKey]) ? currentKey : Object.keys(INDEX)[0];
  }
  if (key) await selectBigChartMarket(key);
}

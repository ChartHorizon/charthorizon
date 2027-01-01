// `opts.priority === 'preload'` marks the request as cold-start warm-up rather than a user
// action. The server cannot infer that, and without it the boot preload would compete with
// on-screen charts as interactive — see the gateway's priority floors in yahoo_gateway.py.
// In-flight map: the guard above only catches a history already ON the contract, never one
// still in the air. The boot warm-up and switchCommodity() ask for the opening market's
// front month in the same tick, and one symbol can sit on more than one contract object —
// so concurrent callers share ONE request and each keeps its own reference to the rows.
var _contractHistoryInFlight = {};   // yf_symbol -> Promise<rows>

async function _fetchContractHistoryRows(symbol, opts) {
  const priority = (opts && opts.priority === 'preload') ? '&priority=preload' : '';
  const url = `/api/contract-history?symbol=${encodeURIComponent(symbol)}&period=${CONTRACT_HISTORY_PERIOD}${priority}`;
  const res = await fetch(url);
  const payload = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(payload.error || 'Contract history could not be loaded.');
  }
  return drawableContractHistory(payload.history);
}

async function fetchContractHistory(contract, opts) {
  if ((contract.chart_history || []).length) return contract.chart_history;
  if (!contract.yf_symbol) throw new Error('No Yahoo symbol is available for this contract.');

  const symbol = contract.yf_symbol;
  let pending = _contractHistoryInFlight[symbol];
  if (!pending) {
    pending = _fetchContractHistoryRows(symbol, opts);
    _contractHistoryInFlight[symbol] = pending;
    // Free the slot once it settles, rejections included — otherwise one failed fetch
    // sticks as a rejected promise that every later caller inherits for the life of the page.
    pending.catch(() => {}).then(() => { delete _contractHistoryInFlight[symbol]; });
  }
  contract.chart_history = await pending;
  return contract.chart_history;
}

function renderContractLoading(cfg, contract) {
  const body = document.getElementById('chartBody');
  const label = esc(contract.contract_symbol || contract.yf_symbol || contract.label || 'Contract');
  body.innerHTML = renderChartControls() +
    `<div class="chart-empty">Loading chart data for single contract ${label}...</div>`;
  bindChartControls(cfg);
}

function renderContractError(cfg, contract, message) {
  const body = document.getElementById('chartBody');
  const label = esc(contract.contract_symbol || contract.yf_symbol || contract.label || 'Contract');
  body.innerHTML = renderChartControls() +
    `<div class="chart-empty">Single contract ${label}: ${esc(message)}</div>`;
  bindChartControls(cfg);
}

// Re-establish chartState's selected contract on `cfg`, fetching its history if the
// contract doesn't carry any (the chart-controls button, and the in-place reload after a
// board refresh, which hands out contract objects with an empty chart_history).
// `fallbackToContinuous` is for the non-interactive caller: after a background refresh a
// failed fetch should degrade to the continuous series (which always has data) rather than
// leave an error box on a chart the user never asked to reload.
async function activateSelectedContract(cfg, fallbackToContinuous = false) {
  const idx = (cfg.contracts || []).findIndex(c => c.yf_symbol === chartState.contractSymbol);
  if (idx < 0) {
    chartState.chartMode = 'continuous';
    loadChart(cfg);
    renderTable(cfg);
    if (typeof restartLiveLayer === 'function') restartLiveLayer();
    return;
  }
  await selectCurveContract(idx, fallbackToContinuous);
}
// Re-establish the Futures tab's chart, forward curve and spec card against the CURRENT
// catCache. This is the after-a-board-refresh path: that reload replaces every contract
// object, and the fresh front month carries no chart_history at all (it lives behind
// /api/contract-history, a cache the refresh rewrites under the page). repaintOverviewThemed() is a
// THEME repaint and only DRAWS, so it painted "No chart history available for <symbol>"
// over the single-contract view this tab opens in, and the user had to click the market
// again to get a chart back. In contract mode we fetch first — the same path that click
// takes — and degrade to the continuous series if the fetch fails or the contract is gone
// from the refreshed chain.
async function refreshOverviewChart() {
  const cfg = (typeof getCurrentCfg === 'function') ? getCurrentCfg() : null;
  if (cfg && chartState.chartMode === 'contract') {
    await activateSelectedContract(cfg, true);    // fetch-then-draw; re-renders the curve too
  } else if (typeof repaintOverviewThemed === 'function') {
    repaintOverviewThemed();                      // continuous history ships in the category JSON
  }
  // The chart view is preserved, but the forward-curve table + spec card are rendered
  // straight from cfg — refresh them from the reloaded category so they don't keep showing
  // stale contract prices.
  if (cfg) {
    if (typeof renderTable === 'function') renderTable(cfg);
    if (typeof renderSpecs === 'function') renderSpecs(cfg);
  }
}


// A click on a forward-curve row redraws the chart above the table, which by then is usually
// scrolled out of view: the only visible effect was the row's highlight. Bring the chart card
// back under the header. Not for Enter / Space (a synthetic click, detail 0): a keyboard user
// keeps their place in the table, and the row's highlight confirms the pick.
function pickCurveRow(index, ev) {
  selectCurveContract(index);
  if (ev && ev.detail === 0) return;
  const card = document.querySelector('#overviewPage .chart-card');
  const header = document.querySelector('header');
  if (!card) return;
  const headerBottom = header ? header.getBoundingClientRect().bottom : 0;
  if (card.getBoundingClientRect().top >= headerBottom) return;   // its head is already on screen
  const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  card.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' });
}

async function selectCurveContract(index, fallbackToContinuous = false) {
  const cfg = getCurrentCfg();
  if (!cfg || !cfg.contracts || !cfg.contracts[index]) return;

  const contract = cfg.contracts[index];
  chartState.chartMode = 'contract';
  chartState.contractSymbol = contract.yf_symbol;
  chartState.contractLabel = contract.contract_symbol || contract.delivery_month_label || contract.label || contract.yf_symbol;
  // 5Y is a continuous-only range (a single contract spans only months); if it's
  // active when a contract is selected, drop to 12M so the header doesn't claim
  // "5 Years" over a few months of bars.
  if (chartState.range === '5y') chartState.range = '12m';
  chartState._contractBefore5y = false;
  renderTable(cfg);

  if (!(contract.chart_history || []).length) {
    renderContractLoading(cfg, contract);
    try {
      await fetchContractHistory(contract);
    } catch (e) {
      // The user may have switched markets while the fetch was in flight; a newer
      // switchCommodity/selectCurveContract now owns the chart, so don't clobber it.
      if (getCurrentCfg() !== cfg) return;
      if (fallbackToContinuous) {
        chartState.chartMode = 'continuous';
        chartState.contractSymbol = null;
        chartState.contractLabel = null;
        loadChart(cfg);
        renderTable(cfg);
        if (typeof restartLiveLayer === 'function') restartLiveLayer();
        return;
      }
      renderContractError(cfg, contract, e.message || String(e));
      return;
    }
  }

  // Same guard for the success path: if a later market selection raced ahead while
  // this contract's history was loading, its render owns the chart now.
  if (getCurrentCfg() !== cfg) return;
  loadChart(cfg);
  renderTable(cfg);
  if (typeof restartLiveLayer === 'function') restartLiveLayer();
}

// The curve itself above its table: the settle of every priced month by expiry. Rising to the right
// is contango, falling is backwardation, which the column of numbers left to mental arithmetic.
function renderCurveLine(cfg, frontIdx) {
  const host = document.getElementById('curveLine');
  if (!host) return;
  const pts = (cfg.contracts || []).map((c, i) => ({ c, i, t: Date.parse(c.expiry), v: Number(c.last) }))
    .filter(p => p.c.last !== null && Number.isFinite(p.v) && Number.isFinite(p.t)).sort((a, b) => a.t - b.t);
  host.hidden = pts.length < 3;
  if (host.hidden) { host.innerHTML = ''; return; }
  const dec = cfg.tick_decimals;
  const W = Math.max(320, Math.floor(host.clientWidth || host.parentElement.clientWidth || 880)), H = 132;
  const padL = 34, padR = 66, padT = 16, padB = 26;
  const lo = Math.min(...pts.map(p => p.v)), hi = Math.max(...pts.map(p => p.v)), span = (hi - lo) || 1;
  const x = p => padL + (p.t - pts[0].t) / ((pts[pts.length - 1].t - pts[0].t) || 1) * (W - padL - padR);
  const y = v => padT + (1 - (v - lo) / span) * (H - padT - padB);
  const txt = (tx, ty, anchor, s, extra = '') => `<text x="${tx.toFixed(1)}" y="${ty.toFixed(1)}" font-size="10" text-anchor="${anchor}" fill="${CHART_THEME.text}" font-family="Geist, system-ui, sans-serif"${extra}>${esc(s)}</text>`;
  let lastX = -1e9;
  const labels = pts.map(p => {
    if (x(p) - lastX < 58) return '';
    lastX = x(p);
    return txt(x(p), H - 8, 'middle', p.c.contract_symbol || '', p.i === frontIdx ? ' font-weight="700"' : '');
  }).join('');
  const first = pts[0], last = pts[pts.length - 1];
  const label = `Forward curve of ${cfg.display_name}: ${pts.length} months, ${fmtNum(first.v, dec)} in ${first.c.contract_symbol} to ${fmtNum(last.v, dec)} in ${last.c.contract_symbol}`;
  host.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${esc(label)}">
    ${[hi, lo].map(v => `<line x1="${padL}" y1="${y(v).toFixed(1)}" x2="${W - padR}" y2="${y(v).toFixed(1)}" stroke="${CHART_THEME.axis}" stroke-dasharray="2,4" opacity="0.7"/>` + txt(W - 8, y(v) + 3, 'end', fmtNum(v, dec))).join('')}
    <path d="${pts.map((p, i) => (i ? 'L' : 'M') + x(p).toFixed(1) + ',' + y(p.v).toFixed(1)).join(' ')}" fill="none" stroke="${CHART_THEME.oi}" stroke-width="1.6" stroke-linejoin="round"/>
    ${pts.map(p => `<circle cx="${x(p).toFixed(1)}" cy="${y(p.v).toFixed(1)}" r="${p.i === frontIdx ? 4.5 : 2.6}" fill="${p.i === frontIdx ? 'var(--accent)' : CHART_THEME.oi}"><title>${esc(`${p.c.contract_symbol}: ${fmtNum(p.v, dec)}${p.i === frontIdx ? ' (front month)' : ''}`)}</title></circle>`).join('')}
    ${labels}</svg>`;
}

function renderTable(cfg) {
  const dec = cfg.tick_decimals;
  // FRONT badge marks the lead (highest-volume) contract, not row 0 — see frontContractIndex.
  const frontIdx = frontContractIndex(cfg.contracts);
  renderCurveLine(cfg, frontIdx);
  const body = document.getElementById('curveBody');
  const restoreFocus = keepFocusIn(body);   // a row picked with Enter is replaced by this render
  body.innerHTML = cfg.contracts.map((c,i) => {
    const price = fmtNum(c.last, dec);
    const chg = fmtNum(c.change, dec);
    const pct = c.change_pct;
    const up = (pct ?? 0) >= 0;
    const vol = fmtInt(c.volume);
    const fb = i === frontIdx ? '<span class="front-badge">FRONT</span>' : '';
    const delivery = esc(c.delivery_month_label || c.label || '');
    const contractSymbol = [c.contract_symbol, c.yf_symbol].filter(Boolean).join(' · ');
    const active = chartState.chartMode === 'contract' && chartState.contractSymbol === c.yf_symbol;
    return `<tr class="curve-row ${active ? 'active' : ''}" tabindex="0" data-focus-key="curve-${i}" onclick="pickCurveRow(${i}, event)" title="Show this contract in the main chart">
      <td><span class="contract-label">${delivery}${fb}</span><div class="contract-sym">Single contract · ${esc(contractSymbol)}</div></td>
      <td>${price!==null?price:'<span class="na">n/a</span>'}</td>
      <td class="${up?'pos':'neg'}">${chg!==null?(up?'+':'')+chg:'<span class="na">–</span>'}</td>
      <td class="${up?'pos':'neg'}">${pct!==null&&pct!==undefined?(up?'+':'')+pct.toFixed(2)+'%':'<span class="na">–</span>'}</td>
      <td>${vol!==null?vol:'<span class="na">–</span>'}</td>
      <td class="expiry-cell">${fmtExpiry(c.expiry)}</td>
    </tr>`;
  }).join('');
  restoreFocus();
}

function renderSpecs(cfg) {
  const specs = cfg.specs || {};
  const card = document.getElementById('specCard');
  if (!specs.tick) {
    card.innerHTML = '<div class="spec-empty">No contract specifications available.</div>';
    return;
  }
  const source = specs.source_url
    ? `<span class="spec-source">Source: <a href="${esc(specs.source_url)}" target="_blank" rel="noopener">${esc(specs.source || 'Exchange')}</a></span>`
    : `<span class="spec-source">${esc(specs.source || '')}</span>`;
  const specText = (value) => esc(String(value || '')).replace(/\n/g, '<br>');
  const item = (label, value) => `<div class="spec-item"><div class="spec-label">${label}</div><div class="spec-value">${specText(value)}</div></div>`;
  const hoursValue = specText(specs.trading_hours || '');
  card.innerHTML = `
    <div class="spec-head">
      <div class="spec-title">Contract Specifications</div>
      <span class="spec-source">${esc(specs.exchange || '')}</span>
      ${source}
    </div>
    <div class="spec-grid">
      ${item('Tick Value', specs.tick)}
      ${item('Contract Size', specs.contract_size)}
      ${item('Expiration Rule', specs.expiration)}
      <div class="spec-item"><div class="spec-label">Trading Hours</div><div class="spec-value">${hoursValue}</div></div>
    </div>`;
}

async function switchCommodity(key) {
  currentKey = key;
  _overviewMarketDirty = false;   // this tab is drawing that market now (see setActiveMarket)
  try { localStorage.setItem(LAST_MARKET_KEY, key); } catch (e) {}
  reportActiveMarkets();
  const meta = INDEX[key];
  if (!meta) return;
  renderWatchlist();

  document.querySelectorAll('#sidebar .commodity-item').forEach(b => b.classList.remove('active'));
  document.getElementById('nav-'+key)?.classList.add('active');
  document.getElementById('mobileSelect').value = key;
  document.getElementById('chartCat').textContent = meta.category;
  document.getElementById('chartName').textContent = meta.display_name;
  renderChartSetup('chartSetup', key);
  renderMarketHours('overview', key);

  document.getElementById('chartBody').innerHTML =
    '<div class="chart-empty">Loading ' + meta.category + ' data...</div>';
  renderChartHeadQuote(document.getElementById('chartBody'), [], 0);   // the new market's quote lands with its chart
  document.getElementById('specCard').innerHTML = '';

  const catData = await loadCategory(meta.slug);
  if (!catData || !catData[key]) {
    document.getElementById('chartBody').innerHTML =
      '<div class="chart-empty">Data could not be loaded. Is the page running through a web server instead of file://?</div>';
    document.getElementById('specCard').innerHTML =
      '<div class="spec-empty">Contract specifications could not be loaded.</div>';
    return;
  }

  const cfg = catData[key];
  chartState.chartMode = 'continuous';
  chartState.contractSymbol = null;
  chartState.contractLabel = null;
  chartState._contractBefore5y = false;
  const continuous = getContinuousContract(cfg);
  const chartSymbol = continuous.yf_symbol || continuous.tv_symbol || 'Continuous';
  document.getElementById('chartSym').textContent = chartSymbol + ' · ' + chartDisplayMode(continuous) + ' · ' + cfg.unit + ' · ' + cfg.currency;
  document.getElementById('tableTitle').textContent = cfg.display_name + ' forward curve';
  document.getElementById('tableSub').textContent = 'Individual futures by delivery and expiration month · Click a row to show that contract in the main chart';
  chartState.key = key;
  renderSpecs(cfg);
  renderWatchlist();
  // Default chart = the front-month single contract (the lead / highest-volume contract,
  // FRONT-badged). Falls back to the continuous series if its history can't be fetched
  // (e.g. no local API server).
  const frontIdx = frontContractIndex(cfg.contracts);
  if (frontIdx >= 0 && chartState.range === '5y' && !_isCardMode()) {
    // On 5Y the range is the pick: the new market opens on it too, on the continuous series, and
    // its front month returns with the next shorter range (as after a click on 5Y).
    chartState.contractSymbol = cfg.contracts[frontIdx].yf_symbol;
    chartState.contractLabel = cfg.contracts[frontIdx].contract_symbol || cfg.contracts[frontIdx].yf_symbol;
    chartState._contractBefore5y = true;
    loadChart(cfg);
    renderTable(cfg);
  } else if (frontIdx >= 0) {
    const front = cfg.contracts[frontIdx];
    if ((front.chart_history || []).length) {
      // Front history already cached → render the front month immediately.
      await selectCurveContract(frontIdx, true);
    } else if (document.body.classList.contains('card-mode')) {
      // Card-mode (PNG export, ?card=): NO instant paint + background swap — the
      // chart SVG must not exist before the front month is in place, or the exporter's
      // screenshot freezes the continuous series (race). On a fetch error the existing
      // continuous fallback kicks in via fallbackToContinuous=true (an honest degrade).
      await selectCurveContract(frontIdx, true);
    } else {
      // Instant first paint from the continuous series (already in the category JSON, no
      // fetch); load the front contract in the background and swap to it when ready.
      loadChart(cfg);            // chartState.chartMode === 'continuous' (set above)
      renderTable(cfg);
      fetchContractHistory(front).then(() => {
        // Swap only if still on this market, the user hasn't changed the view, AND the fetch
        // actually returned history. During a board refresh the single-contract cache is cleared
        // and a re-fetch can come back empty (Yahoo throttled) — swapping then would show an empty
        // "No chart history" pane, so we stay on the continuous (which always has data) instead.
        if (chartState.key === key && chartState.chartMode === 'continuous' && (front.chart_history || []).length) {
          selectCurveContract(frontIdx, true);
        }
      }).catch(() => {});        // on failure, leave the continuous chart shown
    }
  } else {
    loadChart(cfg);
    renderTable(cfg);
  }
  if (typeof restartLiveLayer === 'function') restartLiveLayer();
}

// ── 3/3 strip (top of the Futures tab) ──────────────────────────────────────
// The futures markets where all 3 signals (Seasonals · COT Hedging · Term Structure) align in one
// direction — a full 3/3, the setup definition the Screener and the Weekly Outlook
// share (screenerSetup, from screener.js), filtered to count === 3 here. A 2/3 is a two-to-one
// split among three signals, not a setup one signal short, and is not listed.
// One line above the chart. Until 2026-09-12 this was a two-column board under the contract
// specs, the last thing on the page anyone reached. Reads the shared screenerData; on-screen only,
// never rendered in card-mode (so card PNGs are unchanged). Currency futures are listed
// like every other market: the Forex tab scores pairs and never says that a currency is at 3/3,
// so leaving them out here hid the setup from both tabs.

function futuresHeatTitle(r, setup) {
  const sig = SIG_KEYS.map(k => `${SIG_LABEL[k]} ${k === 'structure' ? (r.structure || 'neutral') : (r[k] || 'neutral')}`).join(' · ');
  return `${r.display_name}: ${setup.count}/3 ${setup.dir} — ${sig}`;
}

function futuresSetupChip(item) {
  const { row: r, setup } = item;
  const bull = setup.dir === 'bullish';
  return `<button type="button" class="setup-chip ${bull ? 'bull' : 'bear'}" onclick="openScreenerMarket('${r.key}')" title="${esc(futuresHeatTitle(r, setup))}">${bull ? '▲' : '▼'} ${esc(r.display_name)}</button>`;
}

// The market's three signals beside its name in the chart head: one dot per signal, in SIG_KEYS
// order, and the setup they add up to. The verdict is the generator's score (setupScore), exactly
// as in the Screener's Setup column: 2/3 means two agree and the third is NEUTRAL. Counting the
// aligned signals here instead called a two-against-one market "2/3" on 12 of 39 markets that the
// Screener shows without a setup. A click opens the market's Screener row, where the key is.
// Futures and the Charts tab share one selected market, so both slots follow it. Until this market's
// signals are final (signals.js) the slot says so instead; a score from another session is dated.
function renderChartSetup(slotId, key) {
  const el = document.getElementById(slotId);
  if (!el) return;
  const r = (Array.isArray(screenerData) && key) ? screenerData.find(x => x && x.key === key) : null;
  if (!r) { el.innerHTML = ''; return; }
  if (!marketSignalsReady(key)) {
    el.innerHTML = signalsGate().state === 'failed' ? ''
      : '<span class="chart-setup pending" title="The setup is shown once the running update has checked this market."><span class="cs-dots" aria-hidden="true">'
        + '<i class="cs-sig off">–</i>'.repeat(3) + '</span>Checking…</span>';
    return;
  }
  const score = setupScore(r), n = Math.abs(score);
  const up = screenerAlignedCount(r, 'bullish'), down = screenerAlignedCount(r, 'bearish');
  // Shape as well as colour: an arrow for the side a signal is on, a dash for neutral.
  const dots = SIG_KEYS.map(k => {
    const d = sigMatches(k, r[k], 'bullish') ? 'up' : sigMatches(k, r[k], 'bearish') ? 'down' : 'off';
    return `<i class="cs-sig ${d}">${d === 'up' ? '▲' : d === 'down' ? '▼' : '–'}</i>`;
  }).join('');
  const sigText = SIG_KEYS.map(k => `${SIG_LABEL[k]} ${r[k] || 'neutral'}`).join(' · ');
  const cls = n >= 2 ? (score > 0 ? 'bull' : 'bear') : 'none';
  const label = n >= 2 ? `${n}/3 ${score > 0 ? 'bullish' : 'bearish'}` : (up && down ? 'Mixed' : 'No setup');
  const said = n === 3 ? `all three signals ${score > 0 ? 'bullish' : 'bearish'}`
    : n === 2 ? `two signals ${score > 0 ? 'bullish' : 'bearish'}, one neutral`
    : up && down ? 'signals disagree, no setup' : 'no setup, fewer than two signals agree';
  const day = signalDayNote(r);
  const full = `${r.display_name}${day ? ' as of ' + day : ''}: ${said} (${sigText}). Opens its Screener row.`;
  el.innerHTML = `<button type="button" class="chart-setup ${cls}" onclick="openScreenerRow('${r.key}')" title="${esc(full)}" aria-label="${esc(full)}">`
    + `<span class="cs-dots" aria-hidden="true">${dots}</span>${label}${day ? `<span class="cs-day">${day}</span>` : ''}</button>`;
}

function renderFuturesHeat() {
  const el = document.getElementById('futuresHeatSection');
  if (!el) return;
  // Runs whenever screener.json (re)loads — at boot and after every refresh — which is exactly
  // when the chart heads' setup badges can change too.
  renderChartSetup('chartSetup', currentKey);
  renderChartSetup('bigchartSetup', currentKey);
  if (!Array.isArray(screenerData) || !screenerData.length) { el.hidden = true; el.innerHTML = ''; refitOverviewChart(); return; }

  const label = '<span class="setup-strip-label">Futures at 3/3</span>';
  const gate = signalsGate();
  if (gate.state !== 'ready') {
    el.hidden = false;
    el.innerHTML = label + (gate.state === 'failed'
      ? '<span class="setup-strip-empty">The last update did not finish</span>' + SIGNALS_RETRY_HTML
      : signalsBarHtml());
    refitOverviewChart();
    return;
  }

  const atThree = screenerData
    .filter(Boolean)
    .map(r => ({ row: r, setup: screenerSetup(r) }))
    .filter(item => item.setup && item.setup.count === 3);
  const byName = (a, b) => a.row.display_name.localeCompare(b.row.display_name);
  // A market still missing the board's session is no setup of today; it is named, not listed.
  const setups = atThree.filter(s => !signalRowBehind(s.row));
  const late = atThree.filter(s => signalRowBehind(s.row)).sort(byName);
  const bullish = setups.filter(s => s.setup.dir === 'bullish').sort(byName);
  const bearish = setups.filter(s => s.setup.dir === 'bearish').sort(byName);

  el.hidden = false;
  const day = iso => fmtSettleDay(parseBoardDay(iso));
  const note = [gate.behind ? `As of ${day(gate.day)}` : 'All three signals agree']
    .concat(late.length ? `${late.map(s => s.row.display_name).join(', ')}: ${day(gate.day)} not in yet` : []);
  el.innerHTML = label
    + ([...bullish, ...bearish].map(futuresSetupChip).join('') || `<span class="setup-strip-empty">${gate.behind ? 'None' : 'None today'}</span>`)
    + `<span class="setup-strip-note${gate.behind ? ' behind' : ''}">${esc(note.join(' · '))}</span>`;
  refitOverviewChart();   // the strip sits above the chart: appearing or wrapping, it moves the chart down
}

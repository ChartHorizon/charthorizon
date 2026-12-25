async function selectSeasonalsMarket(key) {
  if (!INDEX[key]) return;
  seasonalState.key = key;
  setActiveMarket(key);            // the selection is shared with the Futures and Charts tabs
  updateSeasonalsSidebarActive();
  renderWatchlist();
  await renderSeasonalsPage(key);
}

function seasonalMonthDay(dayIndex) {
  const d = new Date(Date.UTC(2021, 0, 1 + Math.max(0, Math.min(364, dayIndex))));
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
}

// dayOfYearNoLeap / seasonalYear live in core.js — the OI seasonal overlay reads the same grid.

function localIsoDate(d = new Date()) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function currentSeasonalMarker() {
  const iso = localIsoDate();
  let dayIndex = dayOfYearNoLeap(iso);
  if (dayIndex === null && iso.slice(5) === '02-29') dayIndex = 58;
  if (dayIndex === null) return null;
  return { date: iso, dayIndex, label: seasonalMonthDay(dayIndex) };
}

// A year with a hole longer than this between two of its bars is not a seasonal year: the hole is
// flat-filled, so it draws a season that never traded (platinum 2006-2007: 63-day holes).
// Mirrors SEASONAL_MAX_GAP_DAYS in screener.py.
const SEASONAL_MAX_GAP_DAYS = 21;

function buildSeasonalCurve(history, yearsRequested) {
  let rows = (history || [])
    .filter(row => row && row.date && Number.isFinite(Number(row.close)))
    .map(row => ({ date: String(row.date).slice(0, 10), close: Number(row.close), open: Number(row.open), roll: !!row.roll }))
    .sort((a, b) => new Date(a.date) - new Date(b.date));
  if (!rows.length) return null;

  // Drop isolated bad prints: a single bar that deviates far from BOTH neighbours
  // and snaps back the next day (e.g. yfinance's ~10x-low JPY close on 2001-12-17).
  // Real gaps move and persist; data artifacts spike and revert, so we only filter
  // reverting spikes — one bad bar would otherwise dent the indexed multi-year average.
  rows = rows.filter((row, i) => {
    const prev = rows[i - 1], next = rows[i + 1];
    if (!prev || !next || !prev.close || !next.close) return true;
    const tooLow  = row.close < 0.5 * prev.close && row.close < 0.5 * next.close;
    const tooHigh = row.close > 2 * prev.close && row.close > 2 * next.close;
    return !(tooLow || tooHigh);
  });

  // Roll-adjusted level. The generator marks the bars where the native =F switched contract
  // (mark_seasonal_roll_days in screener.py); on those the overnight gap is the spread between
  // two contracts, not the market, so the factor takes it back out and the bar moves by its own
  // session (close / open, flat without an open). Unmarked history keeps its raw closes exactly.
  // Same rule as _roll_adjusted_levels, so this chart draws the curves the screener votes on.
  let factor = 1, prevClose = null;
  rows = rows.filter(row => row.close > 0).map(row => {
    if (row.roll && prevClose !== null) {
      factor *= (Number.isFinite(row.open) && row.open > 0) ? prevClose / row.open : prevClose / row.close;
    }
    prevClose = row.close;
    return { date: row.date, close: row.close * factor };
  });
  if (!rows.length) return null;

  const last = rows[rows.length - 1].date;
  const lastYear = seasonalYear(last);
  const lastMonthDay = Number(last.slice(5, 7)) * 100 + Number(last.slice(8, 10));
  const latestFullYear = lastMonthDay >= 1215 ? lastYear : lastYear - 1;
  const wantedStart = latestFullYear - yearsRequested + 1;
  const byYear = new Map();
  rows.forEach(row => {
    const y = seasonalYear(row.date);
    if (y < wantedStart || y > latestFullYear) return;
    if (!byYear.has(y)) byYear.set(y, []);
    byYear.get(y).push(row);
  });

  const selectedYears = Array.from(byYear.keys())
    .sort((a, b) => a - b)
    .filter(year => {
      const yrRows = byYear.get(year) || [];
      if (yrRows.length < 120) return false;
      const first = yrRows[0]?.date || '';
      if (Number(first.slice(5, 7)) > 3) return false;
      for (let i = 1; i < yrRows.length; i++) {
        if ((Date.parse(yrRows[i].date) - Date.parse(yrRows[i - 1].date)) / 86400000 > SEASONAL_MAX_GAP_DAYS) return false;
      }
      return true;
    });
  if (!selectedYears.length) return null;

  const yearlyPaths = [];
  selectedYears.forEach(year => {
    const yrRows = (byYear.get(year) || []).sort((a, b) => new Date(a.date) - new Date(b.date));
    const firstClose = yrRows[0]?.close;
    if (!firstClose) return;
    const values = new Array(365).fill(null);
    let cursor = 0;
    let lastValue = 100;
    yrRows.forEach(row => {
      const idx = dayOfYearNoLeap(row.date);
      if (idx === null || idx < 0 || idx > 364) return;
      while (cursor <= idx && cursor < 365) values[cursor++] = lastValue;
      lastValue = row.close / firstClose * 100;
      values[idx] = lastValue;
      cursor = Math.max(cursor, idx + 1);
    });
    while (cursor < 365) values[cursor++] = lastValue;
    yearlyPaths.push(values);
  });
  if (!yearlyPaths.length) return null;

  const points = new Array(365).fill(null).map((_, idx) => {
    const vals = yearlyPaths.map(path => path[idx]).filter(v => Number.isFinite(v));
    return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
  });

  return {
    yearsRequested,
    yearsUsed: yearlyPaths.length,
    startYear: selectedYears[0],
    endYear: selectedYears[selectedYears.length - 1],
    points
  };
}

function renderSeasonalChart(cfg, history) {
  const body = document.getElementById('seasonalsBody');
  const title = document.getElementById('seasonalsChartTitle');
  const metaEl = document.getElementById('seasonalsChartMeta');
  if (!body) return;

  const cleanHistory = (history || []).filter(row => row && row.date && Number.isFinite(Number(row.close)));
  if (!cleanHistory.length) {
    body.innerHTML = '<div class="seasonals-empty">No seasonal history available for this market.</div>';
    return;
  }

  // 5/10/15Y + a 'max' curve (full available history). Mirrors the screener seasonal
  // signal's curves (SEASONAL_WINDOWS + SEASONAL_MAX_WINDOW in screener.py) so the chart
  // shows exactly the curves the 3-of-4 vote is computed on. 100 = effectively "max".
  const curves = [
    // Colours are theme tokens (--chart-season-*), each at least 3:1 on its own chart ground:
    // the fixed set had the 5Y at 2.8:1 on navy and the Max at 2.5:1 on the light ground.
    { key: '5Y', color: CHART_THEME.season5y, stroke: 2.2, data: buildSeasonalCurve(cleanHistory, 5) },
    { key: '10Y', color: CHART_THEME.season10y, stroke: 2.0, data: buildSeasonalCurve(cleanHistory, 10) },
    { key: '15Y', color: CHART_THEME.season15y, stroke: 2.0, data: buildSeasonalCurve(cleanHistory, 15) },
    { key: 'Max', color: CHART_THEME.seasonMax, stroke: 2.0, data: buildSeasonalCurve(cleanHistory, 100) },
  ].filter(curve => curve.data && curve.data.points.some(v => Number.isFinite(v)));
  curves.forEach(curve => {
    curve.labelKey = curve.data.yearsUsed < curve.data.yearsRequested
      ? `Max ${curve.data.yearsUsed}Y`
      : curve.key;
  });

  if (!curves.length) {
    body.innerHTML = '<div class="seasonals-empty">Not enough history to calculate seasonal tendencies.</div>';
    return;
  }

  const rect = body.getBoundingClientRect();
  const bodyStyle = window.getComputedStyle(body);
  const padX = (Number.parseFloat(bodyStyle.paddingLeft) || 0) + (Number.parseFloat(bodyStyle.paddingRight) || 0);
  const W = Math.max(640, Math.floor((rect.width || body.clientWidth || 980) - padX));
  const H = 540;
  const padL = 56, padR = 70, padT = 44, padB = 44;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const allVals = curves.flatMap(curve => curve.data.points).filter(v => Number.isFinite(v));
  const rawMin = Math.min(100, ...allVals);
  const rawMax = Math.max(100, ...allVals);
  const span = rawMax - rawMin || 1;
  const yMin = rawMin - span * 0.12;
  const yMax = rawMax + span * 0.12;
  const xAt = idx => padL + (idx / 364) * plotW;
  const yAt = val => padT + (1 - (val - yMin) / (yMax - yMin)) * plotH;

  const months = [
    ['Jan', 0], ['Feb', 31], ['Mar', 59], ['Apr', 90], ['May', 120], ['Jun', 151],
    ['Jul', 181], ['Aug', 212], ['Sep', 243], ['Oct', 273], ['Nov', 304], ['Dec', 334],
  ];
  let grid = '';
  months.forEach(([label, idx]) => {
    const x = xAt(idx);
    grid += `<line x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${(H-padB).toFixed(1)}" stroke="#9aa6b5" stroke-width="1.1" stroke-dasharray="3,4" opacity="0.88"/>`;
    grid += `<text x="${x.toFixed(1)}" y="${H-16}" font-size="10" font-weight="600" fill="${CHART_THEME.text}" font-family="Geist, system-ui, sans-serif" text-anchor="middle">${label}</text>`;
  });
  // Round percentage steps (1 / 2 / 2.5 / 5 x 10^k) with 0% always among them. The axis used to
  // label only its two extremes and 0%, which left the size of every move to guesswork.
  const pctLo = yMin - 100, pctHi = yMax - 100;
  const rawStep = (pctHi - pctLo) / 8;   // 4-8 labels whatever the range
  const mag = Math.pow(10, Math.floor(Math.log10(rawStep)));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= rawStep);
  const decimals = step >= 1 ? 0 : step >= 0.1 ? 1 : 2;
  for (let i = Math.ceil(pctLo / step); i * step <= pctHi + 1e-9; i++) {
    const pct = i * step, y = yAt(100 + pct);
    grid += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W-padR}" y2="${y.toFixed(1)}" stroke="${i === 0 ? CHART_THEME.axis : CHART_THEME.grid}" stroke-dasharray="${i === 0 ? '4,3' : ''}"/>`;
    grid += `<text x="${W-padR+8}" y="${(y+3).toFixed(1)}" font-size="10" fill="${CHART_THEME.text}" font-family="Geist, system-ui, sans-serif">${i === 0 ? '0' : (pct > 0 ? '+' : '') + pct.toFixed(decimals)}%</text>`;
  }

  const paths = curves.map(curve => {
    let d = '';
    curve.data.points.forEach((val, idx) => {
      if (!Number.isFinite(val)) return;
      d += `${d ? 'L' : 'M'}${xAt(idx).toFixed(1)},${yAt(val).toFixed(1)} `;
    });
    return `<path d="${d}" fill="none" stroke="${curve.color}" stroke-width="${curve.stroke}" stroke-linecap="round" stroke-linejoin="round"/>`;
  }).join('');

  const today = currentSeasonalMarker();
  let currentDateSvg = '';
  if (today) {
    const x = xAt(today.dayIndex);
    // Theme-aware: a near-black hairline vanished on the dark chart ground.
    const markerDark = currentTheme() === 'dark';
    const markerStroke = markerDark ? CHART_THEME.text : '#0f172a';
    const markerOpacity = markerDark ? 0.55 : 0.28;
    const label = 'Today';
    const title = `Today · ${today.label}`;
    const labelW = Math.max(42, svgTextWidth(label, 10, 600) + 12);
    const labelX = Math.max(padL, Math.min(W - padR - labelW, x - labelW / 2));
    const labelY = H - padB + 4;
    currentDateSvg = `<g class="seasonal-current-date"><title>${esc(title)}</title>
      <line x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${(H-padB).toFixed(1)}" stroke="${markerStroke}" stroke-width="1" stroke-dasharray="3,5" opacity="${markerOpacity}"/>
      <rect x="${labelX.toFixed(1)}" y="${labelY.toFixed(1)}" width="${labelW.toFixed(1)}" height="15" rx="3" fill="#fde68a" stroke="#f59e0b" opacity="1"/>
      <text x="${(labelX + labelW / 2).toFixed(1)}" y="${(labelY + 11).toFixed(1)}" font-size="10" fill="#334155" font-family="Geist, system-ui, sans-serif" font-weight="600" text-anchor="middle">${esc(label)}</text>
    </g>`;
  }
  const crosshairCurves = curves.map(curve => ({
    key: curve.labelKey || curve.key,
    color: curve.color,
    points: curve.data.points.map((val, idx) => ({
      dayIndex: idx,
      x: xAt(idx),
      y: Number.isFinite(val) ? yAt(val) : null,
      value: val
    }))
  }));

  // The legend is part of the SVG (the PNG export carries it), so it cannot wrap like HTML. It is
  // measured instead of estimated, and when the full labels do not fit the plot's width it drops
  // the year count, then the years: the old 6.2px-per-character guess ran off the right edge at
  // 1280px with a watchlist open.
  const legendTiers = [
    c => `${c.labelKey || c.key} (${c.data.yearsUsed} yrs · ${c.data.startYear}-${c.data.endYear})`,
    c => `${c.labelKey || c.key} (${c.data.startYear}-${c.data.endYear})`,
    c => `${c.labelKey || c.key}`,
  ];
  const LEGEND_SWATCH = 24, LEGEND_GAP = 18;
  let legendLabels = [];
  for (const tier of legendTiers) {
    legendLabels = curves.map(tier);
    const total = legendLabels.reduce((sum, l) => sum + LEGEND_SWATCH + svgTextWidth(l, 10) + LEGEND_GAP, 0);
    if (total <= W - padL - padR) break;
  }
  let lx = padL;
  const legend = curves.map((curve, i) => {
    const label = legendLabels[i];
    const item = `<g transform="translate(${lx.toFixed(1)},${padT - 8})">
      <line x1="0" y1="0" x2="18" y2="0" stroke="${curve.color}" stroke-width="${curve.stroke}"/>
      <text x="${LEGEND_SWATCH}" y="3" font-size="10" fill="${CHART_THEME.text}" font-family="Geist, system-ui, sans-serif">${esc(label)}</text>
    </g>`;
    lx += LEGEND_SWATCH + svgTextWidth(label, 10) + LEGEND_GAP;
    return item;
  }).join('');

  // Which years the curves average, not where the file ends: the seasonal history is fetched once a
  // year, and "Data ... to 2026-06-01" read as a stale board under a header settled in December.
  const firstYear = Math.min(...curves.map(c => c.data.startYear));
  const lastYear = Math.max(...curves.map(c => c.data.endYear));
  const meta = INDEX[seasonalState.key] || {};
  if (title) title.textContent = 'Average year';   // the market is the page title right above
  const rollAdjusted = cleanHistory.some(row => row.roll);
  if (metaEl) metaEl.textContent = `Averages of complete years ${firstYear}–${lastYear} · % from the year's first session${rollAdjusted ? ' · contract-roll gaps removed' : ''}`;
  document.getElementById('seasonalsTitle').textContent = meta.display_name || 'Seasonals';

  // What the chart says today, for a reader who cannot see it: each curve's level at today's date.
  const levelsToday = today ? curves.map(c => {
    const v = c.data.points[today.dayIndex];
    return Number.isFinite(v) ? `${c.labelKey} ${v >= 100 ? '+' : ''}${(v - 100).toFixed(1)}%` : null;
  }).filter(Boolean) : [];
  const ariaSummary = `Average year of ${meta.display_name || cfg.display_name}, complete years ${firstYear} to ${lastYear}`
    + (levelsToday.length ? `. At today's date: ${levelsToday.join(', ')}` : '');

  body.innerHTML = `<div class="seasonals-chart-wrap">
    <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" preserveAspectRatio="xMinYMin meet" role="img" aria-label="${esc(ariaSummary)}">
      <rect x="0" y="0" width="${W}" height="${H}" fill="${CHART_THEME.bg}" rx="7"/>
      ${grid}
      ${legend}
      ${paths}
      ${currentDateSvg}
    </svg>
  </div>`;
  bindSeasonalsCrosshair(body.querySelector('.seasonals-chart-wrap'), {
    W, H, padL, padR, padT, padB, plotW, plotH, yMin, yMax,
    curves: crosshairCurves
  });
}

function bindSeasonalsCrosshair(wrap, cfg) {
  if (!wrap || !cfg || !cfg.curves || !cfg.curves.length) return;
  const svg = wrap.querySelector('svg');
  if (!svg) return;

  const NS = 'http://www.w3.org/2000/svg';
  const make = (name, attrs = {}) => {
    const el = document.createElementNS(NS, name);
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
    return el;
  };
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const yValue = y => cfg.yMax - ((y - cfg.padT) / cfg.plotH) * (cfg.yMax - cfg.yMin);
  const layer = make('g', { class: 'chart-crosshair-layer', style: 'display:none' });
  const vLine = make('line', { class: 'crosshair-line', y1: cfg.padT, y2: cfg.H - cfg.padB });
  const hLine = make('line', { class: 'crosshair-soft-line', x1: cfg.padL, x2: cfg.W - cfg.padR });

  function label() {
    const g = make('g');
    const rect = make('rect', { class: 'crosshair-label-bg', rx: 3, height: 17 });
    const text = make('text', { class: 'crosshair-label', y: 0, 'dominant-baseline': 'middle' });
    g.appendChild(rect);
    g.appendChild(text);
    layer.appendChild(g);
    return { g, rect, text };
  }
  function setLabel(tag, textValue, x, y, align = 'left') {
    const width = Math.max(42, svgTextWidth(textValue, 11, 600) + 12);
    const offset = align === 'right' ? -width : align === 'center' ? -width / 2 : 0;
    tag.g.style.display = '';
    tag.g.setAttribute('transform', `translate(${x.toFixed(1)},${y.toFixed(1)})`);
    tag.rect.setAttribute('x', offset);
    tag.rect.setAttribute('y', -8.5);
    tag.rect.setAttribute('width', width);
    tag.text.setAttribute('x', offset + 5);
    tag.text.textContent = textValue;
  }

  const dateLabel = label();
  const yLabel = label();
  const curveTags = cfg.curves.map(curve => ({
    curve,
    dot: make('circle', { class: 'crosshair-dot', r: 3, fill: curve.color }),
    label: label()
  }));
  curveTags.forEach(item => layer.appendChild(item.dot));
  layer.append(vLine, hLine);
  svg.appendChild(layer);

  const hit = make('rect', {
    class: 'chart-crosshair-hit',
    x: cfg.padL,
    y: cfg.padT,
    width: cfg.plotW,
    height: cfg.plotH
  });
  svg.appendChild(hit);

  function localPoint(evt) {
    const ctm = svg.getScreenCTM();
    if (!ctm) return null;
    const pt = svg.createSVGPoint();
    pt.x = evt.clientX;
    pt.y = evt.clientY;
    return pt.matrixTransform(ctm.inverse());
  }

  function update(evt) {
    const p = localPoint(evt);
    if (!p) return;
    const x = clamp(p.x, cfg.padL, cfg.W - cfg.padR);
    const y = clamp(p.y, cfg.padT, cfg.H - cfg.padB);
    const dayIndex = Math.max(0, Math.min(364, Math.round(((x - cfg.padL) / cfg.plotW) * 364)));
    const snapX = cfg.padL + (dayIndex / 364) * cfg.plotW;

    layer.style.display = '';
    vLine.setAttribute('x1', snapX.toFixed(1));
    vLine.setAttribute('x2', snapX.toFixed(1));
    hLine.setAttribute('y1', y.toFixed(1));
    hLine.setAttribute('y2', y.toFixed(1));
    setLabel(dateLabel, seasonalMonthDay(dayIndex), snapX, cfg.H - cfg.padB + 15, 'center');
    setLabel(yLabel, `${(yValue(y) - 100).toFixed(1)}%`, cfg.W - 4, y, 'right');

    curveTags.forEach((item, i) => {
      const point = item.curve.points[dayIndex];
      if (!point || !Number.isFinite(point.value) || point.y === null) {
        item.dot.style.display = 'none';
        item.label.g.style.display = 'none';
        return;
      }
      item.dot.style.display = '';
      item.dot.setAttribute('cx', snapX.toFixed(1));
      item.dot.setAttribute('cy', point.y.toFixed(1));
      const labelY = clamp(point.y + (i - 1) * 12, cfg.padT + 9, cfg.H - cfg.padB - 9);
      setLabel(item.label, `${item.curve.key} ${(point.value - 100).toFixed(1)}%`, cfg.W - 4, labelY, 'right');
    });
  }
  function hide() {
    layer.style.display = 'none';
  }

  hit.addEventListener('pointerenter', update);
  hit.addEventListener('pointermove', update);
  hit.addEventListener('pointerleave', hide);
  hit.addEventListener('mouseenter', update);
  hit.addEventListener('mousemove', update);
  hit.addEventListener('mouseleave', hide);
  hit.addEventListener('mouseout', hide);
  svg.addEventListener('mouseleave', hide);
}

async function renderSeasonalsPage(key = seasonalState.key || currentKey) {
  if (!INDEX[key]) key = currentKey;
  seasonalState.key = key;
  updateSeasonalsSidebarActive();
  renderWatchlist();
  renderSeasonalWindows();         // board-wide, independent of this market's history load

  const body = document.getElementById('seasonalsBody');
  if (body) body.innerHTML = '<div class="seasonals-empty">Loading seasonal history...</div>';
  const meta = INDEX[key];
  if (!meta) return;
  document.getElementById('seasonalsTitle').textContent = meta.display_name;

  const catData = await loadCategory(meta.slug);
  const cfg = catData && catData[key];
  if (!cfg) {
    if (body) body.innerHTML = '<div class="seasonals-empty">Seasonal data could not be loaded.</div>';
    return;
  }
  const continuous = getContinuousContract(cfg);
  const history = continuous.seasonal_history || continuous.seasonalHistory || continuous.history || [];
  renderSeasonalChart(cfg, history);
}

// ── Upcoming seasonal windows (board-wide timeline) ──
// One row per market, a bar per bullish / bearish seasonal window around today. The windows are
// NOT derived here: the generator writes each market's gated day-of-year sequence into
// screener.json as `seasonal_days` (365 chars, '+' / '-' / '0'; build_screener_summary in
// screener.py) — the very sequence the Seasonal badge reads — and this only projects it onto
// dates. Re-deriving a season in JS (vote, pause bridge, season gate, smear) would be a second
// definition that drifts from the badge.
const SEASONAL_WINDOWS_RANGE_KEY = 'charthorizon.seasonalWindowsRange.v1';
const SEASONAL_WINDOWS_RANGES = [28, 56, 91];
const SEASONAL_WINDOWS_DEFAULT_RANGE = 56;
const SEASONAL_WINDOWS_PAST_DAYS = 7;   // the range opens a week back, so a window that just closed still shows
let _seasonalWindowsFocusKey = null;    // a row picked by keyboard, focused again after the redraw

function isoAddDays(iso, n) {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

function isoDaysBetween(a, b) {
  return Math.round((Date.parse(`${b}T00:00:00Z`) - Date.parse(`${a}T00:00:00Z`)) / 86400000);
}

function seasonalWindowDateLabel(iso) {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
}

// Direction of one calendar day: +1 / -1 / 0. Feb 29 has no slot and reads Feb 28's, as the
// generator's seasonal event and the Seasonals chart's today marker do.
function seasonalDayDir(days, iso) {
  if (!days) return 0;
  let idx = dayOfYearNoLeap(iso);
  if (idx === null) idx = 58;
  const c = days.charAt(idx);
  return c === '+' ? 1 : c === '-' ? -1 : 0;
}

// Runs of one non-zero direction inside [fromIso, toIso] (inclusive ISO dates). A run cut by
// an edge of the range also carries its true start / end (realStart / realEnd), found by
// walking past the edge — at most a year, so a market that is directional all year ends.
function seasonalWindowRuns(days, fromIso, toIso) {
  const runs = [];
  let cur = null;
  for (let iso = fromIso; iso <= toIso; iso = isoAddDays(iso, 1)) {
    const dir = seasonalDayDir(days, iso);
    if (cur && dir === cur.dir) { cur.end = iso; continue; }
    if (cur) runs.push(cur);
    cur = dir ? { dir, start: iso, end: iso } : null;
  }
  if (cur) runs.push(cur);
  runs.forEach(run => {
    run.realStart = run.start;
    run.realEnd = run.end;
    for (let k = 0; run.start === fromIso && k < 365; k++) {
      const prev = isoAddDays(run.realStart, -1);
      if (seasonalDayDir(days, prev) !== run.dir) break;
      run.realStart = prev;
    }
    for (let k = 0; run.end === toIso && k < 365; k++) {
      const next = isoAddDays(run.realEnd, 1);
      if (seasonalDayDir(days, next) !== run.dir) break;
      run.realEnd = next;
    }
  });
  return runs;
}

// The rows the timeline draws: every market with a window in [today - 7 days, today + horizon],
// sorted by its next turn (the first day from today on whose direction differs from the day
// before). A market without a turn in range comes after: running windows first, then the
// ones that closed during the past week; ties by name.
function seasonalWindowRows(rows, todayIso, horizonDays) {
  const from = isoAddDays(todayIso, -SEASONAL_WINDOWS_PAST_DAYS);
  const to = isoAddDays(todayIso, horizonDays);
  return (rows || [])
    .filter(r => r && typeof r.seasonal_days === 'string' && r.seasonal_days.length === 365)
    .map(r => {
      const runs = seasonalWindowRuns(r.seasonal_days, from, to);
      if (!runs.length) return null;
      let nextTurn = null;
      for (let iso = todayIso; iso <= to; iso = isoAddDays(iso, 1)) {
        if (seasonalDayDir(r.seasonal_days, iso) !== seasonalDayDir(r.seasonal_days, isoAddDays(iso, -1))) {
          nextTurn = iso;
          break;
        }
      }
      const activeNow = seasonalDayDir(r.seasonal_days, todayIso) !== 0;
      return { key: r.key, name: r.display_name || (INDEX[r.key] || {}).display_name || r.key, runs, nextTurn, activeNow };
    })
    .filter(Boolean)
    .sort((a, b) => {
      if (a.nextTurn !== b.nextTurn) {
        if (a.nextTurn === null) return 1;
        if (b.nextTurn === null) return -1;
        return a.nextTurn < b.nextTurn ? -1 : 1;
      }
      if (a.activeNow !== b.activeNow) return a.activeNow ? -1 : 1;
      return a.name.localeCompare(b.name);
    });
}

function seasonalWindowsRange() {
  let v = NaN;
  try { v = Number(localStorage.getItem(SEASONAL_WINDOWS_RANGE_KEY)); } catch (e) {}
  return SEASONAL_WINDOWS_RANGES.includes(v) ? v : SEASONAL_WINDOWS_DEFAULT_RANGE;
}

function setSeasonalWindowsRange(days) {
  if (!SEASONAL_WINDOWS_RANGES.includes(days)) return;
  try { localStorage.setItem(SEASONAL_WINDOWS_RANGE_KEY, String(days)); } catch (e) {}
  renderSeasonalWindows();
}

function syncSeasonalWindowsRangeButtons(range) {
  document.querySelectorAll('[data-sw-range]').forEach(btn => {
    const on = Number(btn.dataset.swRange) === range;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
}

async function renderSeasonalWindows() {
  const body = document.getElementById('seasonalWindowsBody');
  if (!body) return;
  const range = seasonalWindowsRange();
  syncSeasonalWindowsRangeButtons(range);
  const ok = typeof ensureScreenerData === 'function' && await ensureScreenerData();
  if (!ok || !Array.isArray(screenerData)) {
    body.innerHTML = '<div class="seasonals-empty seasonal-windows-empty">Seasonal windows could not be loaded.</div>';
    return;
  }
  if (!screenerData.some(r => r && typeof r.seasonal_days === 'string')) {
    body.innerHTML = '<div class="seasonals-empty seasonal-windows-empty">Available after the next data refresh.</div>';
    return;
  }

  const todayIso = localIsoDate();
  const from = isoAddDays(todayIso, -SEASONAL_WINDOWS_PAST_DAYS);
  const to = isoAddDays(todayIso, range);
  const rows = seasonalWindowRows(screenerData, todayIso, range);
  const metaEl = document.getElementById('seasonalWindowsMeta');
  if (metaEl) {
    const span = range === 28 ? '4 weeks' : range === 56 ? '8 weeks' : '3 months';
    metaEl.textContent = `${rows.length} of ${screenerData.length} markets have a window in the next ${span} · sorted by next change`;
  }
  if (!rows.length) {
    body.innerHTML = '<div class="seasonals-empty seasonal-windows-empty">No seasonal windows in this range.</div>';
    return;
  }

  const rect = body.getBoundingClientRect();
  const bodyStyle = window.getComputedStyle(body);
  const padX = (Number.parseFloat(bodyStyle.paddingLeft) || 0) + (Number.parseFloat(bodyStyle.paddingRight) || 0);
  const W = Math.max(560, Math.floor((rect.width || body.clientWidth || 980) - padX));
  // The label column fits the longest name in the weight of the selected row: at a fixed 150px
  // "Natural Gas (Henry Hub)" ran out of the SVG once it was bold.
  const labelW = Math.ceil(Math.max(...rows.map(r => svgTextWidth(r.name, 12, 700)))) + 20;
  const padR = 14, padT = 30, padB = 8, rowH = 26, barH = 16;
  const H = padT + rows.length * rowH + padB;
  const plotW = W - labelW - padR;
  const totalDays = isoDaysBetween(from, to) + 1;
  const dayW = plotW / totalDays;
  const x = iso => labelW + isoDaysBetween(from, iso) * dayW;
  const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  // Mondays: gridlines and date ticks (every other one on the 3-month range).
  let grid = '';
  let mondayIdx = 0;
  for (let iso = from; iso <= to; iso = isoAddDays(iso, 1)) {
    if (new Date(`${iso}T00:00:00Z`).getUTCDay() !== 1) continue;
    const gx = x(iso).toFixed(1);
    grid += `<line class="sw-grid" x1="${gx}" x2="${gx}" y1="${padT - 6}" y2="${H - padB}"/>`;
    if (range <= 56 || mondayIdx % 2 === 0) {
      grid += `<text class="sw-tick" x="${gx}" y="${padT - 12}" text-anchor="middle">${seasonalWindowDateLabel(iso)}</text>`;
    }
    mondayIdx++;
  }

  // The trading week shaded (Mon-Fri): this one, or on a weekend the one ahead — on a Sunday
  // the week that matters is the next, not the one that just closed. Today is a line through
  // the middle of its day.
  const dow = new Date(`${todayIso}T00:00:00Z`).getUTCDay();
  const weekStart = dow === 6 || dow === 0
    ? isoAddDays(todayIso, dow === 6 ? 2 : 1)
    : isoAddDays(todayIso, -(dow - 1));
  const wx0 = Math.max(labelW, x(weekStart));
  const wx1 = Math.min(labelW + plotW, x(isoAddDays(weekStart, 5)));
  const week = `<rect class="sw-week" x="${wx0.toFixed(1)}" y="${padT - 6}" width="${Math.max(0, wx1 - wx0).toFixed(1)}" height="${(H - padB - padT + 6).toFixed(1)}"/>`;
  const tx = (x(todayIso) + dayW / 2).toFixed(1);
  const today = `<line class="sw-today" x1="${tx}" x2="${tx}" y1="${padT - 6}" y2="${H - padB}"/>`;

  const selected = seasonalState.key;
  const textW = s => svgTextWidth(s, 11, 600) + 12;
  const barTexts = [];   // drawn above the today line, which would otherwise run through them
  const rowSvg = rows.map((row, i) => {
    const y0 = padT + i * rowH;
    const by = y0 + (rowH - barH) / 2;
    const bars = row.runs.map(run => {
      const bx = x(run.start);
      const bw = Math.max(2, x(isoAddDays(run.end, 1)) - bx);
      const cls = run.dir > 0 ? 'bull' : 'bear';
      const word = run.dir > 0 ? 'bullish' : 'bearish';
      const len = isoDaysBetween(run.realStart, run.realEnd) + 1;
      const tip = `${row.name} · ${word} · ${seasonalWindowDateLabel(run.realStart)} → ${seasonalWindowDateLabel(run.realEnd)} (${len} days)`;
      const fromTxt = run.realStart < run.start ? `from ${seasonalWindowDateLabel(run.realStart)}` : '';
      // The end date stands at the bar's end whether the range cuts it or not: it is what the row
      // is read for, and inside the range it was only in the tooltip.
      const toTxt = `to ${seasonalWindowDateLabel(run.realEnd)}`;
      // Room for both cut-edge labels, else keep the one that looks ahead.
      const showTo = bw >= textW(toTxt);
      const showFrom = fromTxt && bw >= textW(fromTxt) + (showTo ? textW(toTxt) : 0);
      const ty = (by + barH / 2).toFixed(1);
      if (showFrom) barTexts.push(`<text class="sw-bar-text ${cls}" x="${(bx + 6).toFixed(1)}" y="${ty}" dominant-baseline="central">${esc(fromTxt)}</text>`);
      if (showTo) barTexts.push(`<text class="sw-bar-text ${cls}" x="${(bx + bw - 6).toFixed(1)}" y="${ty}" dominant-baseline="central" text-anchor="end">${esc(toTxt)}</text>`);
      return `<g class="sw-bar-g"><title>${esc(tip)}</title>`
        + `<rect class="sw-bar ${cls}" x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${barH}" rx="3"/>`
        + '</g>';
    }).join('');
    const isSel = row.key === selected;
    const spoken = row.runs.map(run => `${run.dir > 0 ? 'bullish' : 'bearish'} ${seasonalWindowDateLabel(run.realStart)} to ${seasonalWindowDateLabel(run.realEnd)}`).join(', ');
    return `<g class="sw-row${isSel ? ' selected' : ''}" data-sw-key="${esc(row.key)}" tabindex="0" role="button" aria-label="${esc(`${row.name}: ${spoken}. Show its curves`)}">`
      + `<rect class="sw-row-hit" x="0" y="${y0}" width="${W}" height="${rowH}"/>`
      + `<text class="sw-label" x="${labelW - 10}" y="${(y0 + rowH / 2).toFixed(1)}" text-anchor="end" dominant-baseline="central">${esc(row.name)}</text>`
      + bars + '</g>';
  }).join('');

  body.innerHTML = `<div class="seasonal-windows-wrap">
    <svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" font-family="Geist, system-ui, sans-serif" role="group" aria-label="Seasonal windows by market, ${seasonalWindowDateLabel(from)} to ${seasonalWindowDateLabel(to)}">
      ${week}${grid}
      <text class="sw-tick sw-today-label" x="${tx}" y="${padT - 12}" text-anchor="middle">Today</text>
      ${rowSvg}
      ${today}
      ${barTexts.join('')}
    </svg>
  </div>
  <div class="seasonal-windows-foot">
    <span class="sw-key bull"></span>Bullish window
    <span class="sw-key bear"></span>Bearish window
    <span class="sw-foot-note">3 of 4 seasonal curves (5Y, 10Y, 15Y, Max) agree · select a market to show its curves</span>
  </div>`;

  // Today's label replaces the Monday tick it would sit on.
  body.querySelectorAll('.sw-tick:not(.sw-today-label)').forEach(t => {
    if (Math.abs(Number(t.getAttribute('x')) - Number(tx)) < 44) t.remove();
  });

  // A row opens that market's curves in the card above. By mouse the page scrolls up to them;
  // by keyboard focus stays on the row (the redraw replaces it, so it is focused again).
  if (_seasonalWindowsFocusKey) {
    const again = Array.from(body.querySelectorAll('[data-sw-key]')).find(g => g.dataset.swKey === _seasonalWindowsFocusKey);
    _seasonalWindowsFocusKey = null;
    if (again) again.focus({ preventScroll: true });
  }
  const pick = (target, byKeyboard) => {
    const g = target && target.closest && target.closest('[data-sw-key]');
    if (!g) return;
    if (byKeyboard) _seasonalWindowsFocusKey = g.dataset.swKey;
    selectSeasonalsMarket(g.dataset.swKey);
    if (!byKeyboard) document.querySelector('#seasonalsPage .seasonals-card')?.scrollIntoView({ behavior: scrollMotion(), block: 'start' });
  };
  body.onclick = evt => pick(evt.target, false);
  body.onkeydown = evt => {
    if (evt.key !== 'Enter' && evt.key !== ' ') return;
    if (!evt.target.closest || !evt.target.closest('[data-sw-key]')) return;
    evt.preventDefault();
    pick(evt.target, true);
  };
}

// ── Chart export / share ──
// CSS rules the chart SVG relies on via classes (inline fills already export fine;
// these cover roll markers, which use classes). Crosshair is stripped before export.

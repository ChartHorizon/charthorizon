// ── Signals only when they are final ─────────────────────────────────────────────────────────
// A start shows the stored board at once, and the background refresh replaces it twice: with the
// first pass (term structure mostly still the stored one) and with the complete board. A score read
// before that last one can be gone a minute later, so until it is on the page every surface that
// draws one — the Screener, the 3/3 strip, the setup badge of both chart heads, the Forex heatmap —
// shows a bar with the run's progress instead.
//
// Three things decide, none of them derived here: the run's state and the last settled session
// (/api/refresh-status, handed over by refresh.js on every read), and whether the board on disk is a
// complete one (config.js `complete`; a first pass that was never followed by its board is not).
// Loaded before the tabs that ask it; everything it reads from other files it reads when called.

let _signalStatus = null;       // the last status read; null until the first one
let _shownFocusVersion = '';    // the markets this run wrote ahead, once their rows are on the page (refresh.js)

function _boardDayIso(value) {
  const d = parseBoardDay(value);
  return d ? `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}` : '';
}

// { state: 'checking' }  no status yet, a refresh running, or a finished one not on this page yet
// { state: 'failed' }    nothing running and the board is a first pass: its run died
// { state: 'ready', day, settled, behind }  final; `behind`: the board ends before the settled session
// A card is exported from a finished board and never polls the status: always ready, never dated.
function signalsGate() {
  const s = _signalStatus, cfg = window.__CONFIG__ || {};
  const day = _boardDayIso(cfg.genDate);
  if (_isCardMode()) return { state: 'ready', day, settled: day, behind: false };
  if (!s || s.state === 'running'
      || (s.state === 'done' && s.data_version && s.data_version !== _appliedDataVersion)) return { state: 'checking' };
  if (cfg.complete === false) return { state: 'failed' };
  const settled = s.settled_eod || day;
  return { state: 'ready', day, settled, behind: !!day && day < settled };
}
function signalsLocked() { return signalsGate().state !== 'ready'; }

// A single market's signals. The run fetches the markets on screen first and completely, and their
// entries are the ones the complete board takes, so a badge need not wait for the rest. Only with the
// signal row written too, on this page, and at the settled session.
function marketSignalsReady(key) {
  const gate = signalsGate(), s = _signalStatus;
  if (gate.state === 'ready') return true;
  if (gate.state !== 'checking' || !s || !(s.focus_keys || []).includes(key) || !s.focus_version || !s.focus_signals) return false;
  const onPage = _shownFocusVersion === s.focus_version
    || (!!s.first_pass_version && s.first_pass_version === _appliedDataVersion);
  const row = (screenerData || []).find(r => r && r.key === key);
  return onPage && !!(row && row.as_of) && row.as_of >= (s.settled_eod || '');
}

// A market whose newest session is not in yet while the board's is (Yahoo fills some in hours later).
function signalRowBehind(row) {
  const gate = signalsGate();
  return gate.state === 'ready' && !!(row && row.as_of && gate.day) && row.as_of < gate.day;
}

// "Dec 30": the day a score is from, when that is not the settled session; else ''.
function signalDayNote(row) {
  const gate = signalsGate();
  if (gate.state !== 'ready') return '';
  const day = signalRowBehind(row) ? row.as_of : gate.behind ? gate.day : '';
  return day ? fmtBoardDate(day).replace(/, \d{4}$/, '') : '';
}

// The phases of a run on one scale. The front months take about a third of a full run.
function signalsProgress(s) {
  const share = (done, total) => (Number(total) > 0 ? Math.min(1, (Number(done) || 0) / Number(total)) : 0);
  if (!s) return { pct: 0, text: 'Checking for new data' };
  if (s.state === 'done') return { pct: 100, text: 'Building the board' };
  if (s.phase === 'focus') return { pct: 3, text: s.current ? `Loading ${s.current} first` : 'Loading your markets first' };
  if (s.phase === 'fronts') {
    return { pct: Math.round(5 + 25 * share(s.fronts_done, s.fronts_total)),
             text: `Front months: ${Number(s.fronts_done) || 0} of ${Number(s.fronts_total) || 0}` };
  }
  if (s.phase === 'rest') {
    const done = share(s.done, s.total);
    return done >= 1 ? { pct: 95, text: 'Building the board' }
      : { pct: Math.round(30 + 65 * done), text: `${Number(s.done) || 0} of ${Number(s.total) || 0} markets checked` };
  }
  return { pct: 1, text: 'Starting the update' };
}

function signalsBarHtml() {
  const { pct, text } = signalsProgress(_signalStatus);
  return `<span class="sig-wait"><span class="sig-track" role="progressbar" aria-label="Update progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><span class="sig-fill" style="width:${pct}%"></span></span>`
    + `<span class="sig-wait-text">${esc(text)}</span></span>`;
}
function _updateSignalsBars() {
  const { pct, text } = signalsProgress(_signalStatus);
  document.querySelectorAll('.sig-wait').forEach(el => {
    el.querySelector('.sig-track').setAttribute('aria-valuenow', pct);
    el.querySelector('.sig-fill').style.width = pct + '%';
    el.querySelector('.sig-wait-text').textContent = text;
  });
}

const _signalsUpdateBtn = label => `<button type="button" class="screener-btn" onclick="triggerManualRefresh()">${label}</button>`;
const SIGNALS_RETRY_HTML = _signalsUpdateBtn('Try again');

// In place of the scores on a page of its own (Screener, Forex heatmap).
function signalsPanelHtml() {
  return signalsGate().state === 'failed'
    ? `<div class="sig-panel"><b>The last update did not finish</b><span>The signals are shown once an update has run through.</span>${SIGNALS_RETRY_HTML}</div>`
    : `<div class="sig-panel"><b>Signals are being updated</b>${signalsBarHtml()}<span>They are shown once every market is checked.</span></div>`;
}

// Above the scores: what a final board is missing. '' when nothing is.
function signalsNoteHtml() {
  const gate = signalsGate(), notes = [];
  if (gate.state !== 'ready') return '';
  const name = iso => fmtSettleDay(parseBoardDay(iso));
  if (gate.behind) notes.push(`<b>As of ${name(gate.day)}.</b> The session of ${name(gate.settled)} is not in yet.`);
  if ((window.__CONFIG__ || {}).cotDue) notes.push('The latest CFTC report is not in yet, so COT Hedging reads the one before it.');
  return notes.length ? `<div class="sig-note"><span>${notes.join(' ')}</span>${_signalsUpdateBtn('Update now')}</div>` : '';
}

// Every status read (refresh.js). Surfaces are drawn again only when what they may show has changed;
// in between only the bars move.
function setSignalStatus(status) {
  const verdict = () => JSON.stringify([signalsGate(), ((_signalStatus || {}).focus_keys || []).map(marketSignalsReady)]);
  const before = verdict();
  _signalStatus = status;
  if (verdict() !== before) repaintSignals();
  else if (signalsLocked()) _updateSignalsBars();
}

function repaintSignals() {
  renderFuturesHeat();                                     // the strip and both chart heads
  if (!screenerData) return;                               // not loaded yet: drawn with it
  if (activePage() === 'screener') applyScreenerView();
  renderFxSection();
}

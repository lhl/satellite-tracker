import '@fontsource/space-grotesk/400.css';
import '@fontsource/space-grotesk/500.css';
import '@fontsource/space-grotesk/600.css';
import '@fontsource/space-grotesk/700.css';
import '@fontsource/jetbrains-mono/400.css';
import '@fontsource/jetbrains-mono/500.css';
import '@fontsource/jetbrains-mono/600.css';
import './styles.css';
import { GlobeScene } from './globe.js';
import { EncounterScene } from './encounter.js';
import { Timeline } from './timeline.js';

const $ = (id) => document.getElementById(id);
const els = {};
[
  'kpi-catalog', 'kpi-catalog-note', 'kpi-fleet', 'kpi-events', 'kpi-events-note', 'kpi-action', 'kpi-action-note',
  'kpi-verified', 'kpi-verified-note', 'sim-clock', 'sim-date', 'conn-pill', 'conn-text', 'mode-pill',
  'job-banner', 'job-title', 'job-sub', 'job-bar-fill', 'job-pct',
  'queue-total', 'queue-tabs', 'queue-search', 'queue-sort', 'event-list', 'btn-load-more', 'queue-range',
  'tab-count-action', 'tab-count-fleet', 'tab-count-all',
  'globe-mode-label', 'globe-sub', 'frame-time', 'object-card', 'obj-card-kind', 'obj-card-name', 'obj-card-grid', 'obj-card-close',
  'legend-payload', 'legend-debris', 'legend-fleet', 'legend-real', 'legend-derived',
  'detail-empty', 'detail-content', 'detail-scroll', 'detail-eyebrow', 'detail-risk', 'detail-title', 'detail-sub', 'detail-tags',
  'm-tca', 'm-tca-sub', 'm-miss', 'm-miss-sub', 'm-pc', 'm-pc-sub', 'm-vrel', 'm-vrel-sub', 'm-sigma', 'm-sigma-sub', 'm-hbr', 'm-hbr-sub',
  'obj1-label', 'obj1-name', 'obj1-meta', 'obj2-label', 'obj2-name', 'obj2-meta',
  'burn-section', 'burn-title', 'burn-status-pill', 'burn-no-action', 'burn-no-action-text', 'burn-planner-body',
  'burn-plan-card', 'plan-main', 'plan-seal', 'plan-dv', 'plan-burn-time', 'plan-after-miss', 'plan-after-pc',
  'verify-proof', 'proof-text', 'proof-meta', 'direction-control', 'dv-slider', 'dv-readout', 'lead-slider', 'lead-readout',
  'btn-preview-burn', 'btn-load-plan', 'preview-card', 'preview-badge', 'preview-miss', 'preview-pc', 'preview-shift', 'preview-status', 'preview-note',
  'btn-verify-fleet', 'planner-footnote', 'tle-grid', 'encounter-frame-note',
  'timeline-date-left', 'timeline-date-right', 'btn-play', 'btn-live', 'speed-select', 'timeline-offset', 'timeline-utc',
  'modal-backdrop', 'modal-body', 'modal-close', 'modal-done', 'btn-run-screen', 'btn-methodology',
  'toast-container', 'btn-reset-view', 'btn-focus-event', 'layer-payloads', 'layer-debris', 'layer-fleet', 'layer-orbits',
  'globe-stat-time', 'timeline-canvas', 'globe-canvas', 'encounter-canvas',
].forEach((id) => { els[id] = $(id); });

const state = {
  ws: null,
  wsConnected: false,
  reconnectDelay: 800,
  snapshot: null,
  t0Date: null,
  windowS: 7 * 86400,
  currentT: 0,
  live: true,
  playing: false,
  speed: 120,
  fleetEvents: [],
  selectedEventId: null,
  selectedDetail: null,
  compact: null,
  queue: {
    tab: 'action',
    q: '',
    sort: 'tca_asc',
    events: [],
    total: 0,
    offset: 0,
    limit: 60,
    loading: false,
    requestId: 0,
  },
  burn: {
    direction: 'prograde',
    dv: 0.2,
    lead: 40,
  },
  preview: null,
  previewTimer: null,
  previewRequestId: 0,
  job: { running: false, stage: 'idle', progress: 0 },
  objectCardIndex: null,
  playLast: 0,
  lastScrubSent: 0,
  timelineScrubAt: 0,
  currentFrameT: 0,
};

const MONTHS = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function fmtInt(n) {
  if (n == null || Number.isNaN(Number(n))) return '—';
  return Number(n).toLocaleString('en-US');
}
function fmtPc(pc) {
  const v = Number(pc);
  if (!Number.isFinite(v)) return '—';
  if (v === 0) return '0';
  if (v < 1e-4) return v.toExponential(2).replace('e', 'e');
  if (v < 0.01) return v.toFixed(5);
  return v.toFixed(4);
}
function fmtOneIn(pc) {
  const v = Number(pc);
  if (!Number.isFinite(v) || v <= 0) return 'no measurable risk';
  const n = 1 / v;
  if (n >= 1e6) return `1 in ${n.toExponential(1)}`;
  return `1 in ${fmtInt(Math.round(n))}`;
}
function fmtOffset(t_s, short = false) {
  const t = Math.max(0, Number(t_s) || 0);
  const d = Math.floor(t / 86400);
  const h = Math.floor((t % 86400) / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = Math.floor(t % 60);
  if (short) {
    if (d > 0) return `D+${d} ${String(h).padStart(2, '0')}h ${String(m).padStart(2, '0')}m`;
    return `T+${String(h).padStart(2, '0')}h ${String(m).padStart(2, '0')}m`;
  }
  return `T+${d}d ${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}
function fmtClock(t_s) {
  const d = new Date((state.t0Date ? state.t0Date.getTime() : Date.now()) + (Number(t_s) || 0) * 1000);
  return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}:${String(d.getUTCSeconds()).padStart(2, '0')}`;
}
function fmtDate(t_s) {
  const d = new Date((state.t0Date ? state.t0Date.getTime() : Date.now()) + (Number(t_s) || 0) * 1000);
  const day = Math.floor((Number(t_s) || 0) / 86400) + 1;
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')} · DAY ${day}/${state.snapshot?.window_days || 7}`;
}
function fmtDateTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')} ${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}:${String(d.getUTCSeconds()).padStart(2, '0')} UTC`;
}
function fmtTimeOnly(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}:${String(d.getUTCSeconds()).padStart(2, '0')} UTC`;
}
function riskClass(risk) {
  return ['critical', 'high', 'elevated', 'moderate', 'low'].includes(risk) ? risk : 'watch';
}
function riskLabel(risk) {
  return { critical: 'CRITICAL', high: 'HIGH RISK', elevated: 'ELEVATED', moderate: 'MODERATE', low: 'LOW RISK', watch: 'WATCH' }[risk] || String(risk || 'WATCH').toUpperCase();
}
function toast(message, kind = '') {
  const div = document.createElement('div');
  div.className = `toast ${kind}`;
  div.textContent = message;
  els['toast-container'].appendChild(div);
  setTimeout(() => {
    div.style.opacity = '0';
    div.style.transition = 'opacity .3s ease';
    setTimeout(() => div.remove(), 320);
  }, 4200);
}

// ------------------------------------------------------------------ scenes
const globe = new GlobeScene(els['globe-canvas'], {
  onObjectClick: (index) => inspectObject(index),
});
const encounter = new EncounterScene(els['encounter-canvas']);
const timeline = new Timeline(els['timeline-canvas'], {
  onScrub: (t) => handleScrub(t),
  onSelectEvent: (id) => selectEvent(id),
  onLive: () => setLive(true),
});

// ------------------------------------------------------------------ websocket
function wsSend(payload) {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify(payload));
    return true;
  }
  return false;
}

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = new WebSocket(`${proto}//${location.host}/ws`);
  ws.binaryType = 'arraybuffer';
  state.ws = ws;
  setConn('connecting');
  ws.onopen = () => {
    state.wsConnected = true;
    state.reconnectDelay = 800;
    setConn('online');
  };
  ws.onclose = () => {
    state.wsConnected = false;
    setConn('offline');
    state.ws = null;
    setTimeout(connectWS, state.reconnectDelay);
    state.reconnectDelay = Math.min(6000, state.reconnectDelay * 1.6);
  };
  ws.onerror = () => {
    try { ws.close(); } catch (_) {}
  };
  ws.onmessage = (event) => {
    if (event.data instanceof ArrayBuffer) {
      handleBinary(event.data);
    } else {
      try {
        handleMessage(JSON.parse(event.data));
      } catch (err) {
        console.error('ws message parse error', err);
      }
    }
  };
}

function setConn(status) {
  const pill = els['conn-pill'];
  pill.classList.remove('online', 'offline');
  if (status === 'online') {
    pill.classList.add('online');
    els['conn-text'].textContent = 'LINK ONLINE';
  } else if (status === 'offline') {
    pill.classList.add('offline');
    els['conn-text'].textContent = 'RECONNECTING';
  } else {
    els['conn-text'].textContent = 'CONNECTING';
  }
}

function handleBinary(buffer) {
  const f = new Float32Array(buffer);
  if (f.length < 2 || Math.abs(f[0] - 1.0) > 0.01) return;
  const t = f[1];
  state.currentFrameT = t;
  globe.updatePositions(f);
  if (state.live && !state.playing) {
    state.currentT = t;
    timeline.setTime(t);
    updateClock(t);
  }
}

function handleMessage(msg) {
  switch (msg.type) {
    case 'snapshot':
      applySnapshot(msg);
      break;
    case 'time':
      state.currentT = Number(msg.t_s ?? state.currentT);
      state.live = !!msg.live;
      timeline.setTime(state.currentT);
      timeline.setLive(state.live);
      updateClock(state.currentT);
      updateModeUI();
      if (msg.job) updateJob(msg.job);
      break;
    case 'tick':
      if (msg.job) updateJob(msg.job);
      if (state.live && !state.playing) {
        state.currentT = Number(msg.t_s ?? state.currentT);
        timeline.setTime(state.currentT);
        updateClock(state.currentT);
      }
      break;
    case 'event_detail':
      if (msg.event && msg.event.id === state.selectedEventId) applyDetail(msg.event);
      break;
    case 'burn_preview':
      if (msg.preview && msg.preview.event_id === state.selectedEventId) updatePreview(msg.preview);
      break;
    case 'burn_preview_error':
      toast(`Burn preview failed: ${msg.error}`, 'error');
      setPreviewBadge('ERROR', 'warn');
      break;
    case 'job_started':
      updateJob(msg.job || { running: true, stage: 'starting', progress: 0 });
      break;
    case 'job_ack':
      if (!msg.started) toast('A background job is already running.', '');
      break;
    case 'job_error':
      hideJobBanner();
      toast(`Job failed: ${msg.error}`, 'error');
      break;
    case 'screening_progress':
      updateJobFromProgress(msg);
      break;
    case 'burn_progress':
      updateJobFromBurn(msg);
      break;
    case 'verify_progress':
      updateJobFromProgress({ ...msg, stage: `verify:${msg.stage || 'coarse'}` });
      break;
    case 'screening_complete':
      toast(`Screening complete · ${fmtInt(msg.stats?.total_events)} conjunctions · ${msg.elapsed_s?.toFixed(1)}s`, 'good');
      setJobBar(0.76, 'Planning fleet burns…');
      break;
    case 'pipeline_complete':
      hideJobBanner();
      toast(`Full screening & burn verification complete · ${fmtInt(msg.burns?.verified)}/${msg.burns?.plans_total} plans verified`, 'good');
      break;
    case 'verify_complete':
      hideJobBanner();
      toast(`Fleet re-screen complete · ${msg.burns?.verified}/${msg.burns?.plans_total} verified · ${msg.burns?.new_conjunctions ?? 0} new conjunctions`, 'good');
      break;
    case 'pong':
      break;
    default:
      break;
  }
}

function applySnapshot(snap) {
  state.snapshot = snap;
  state.t0Date = snap.t0_iso ? new Date(snap.t0_iso) : new Date();
  state.windowS = snap.window_s || 7 * 86400;
  state.fleetEvents = snap.fleet_events || [];
  state.compact = snap.catalog?.compact || null;
  if (state.selectedEventId && !state.fleetEvents.some((e) => e.id === state.selectedEventId)) {
    // Selected event may be a catalog event not in fleet markers; keep it.
  }
  if (snap.job) updateJob(snap.job);

  const stats = snap.screening?.stats || {};
  const cat = snap.catalog?.summary || {};
  const burns = snap.burns || {};
  els['kpi-catalog'].textContent = fmtInt(cat.total_count);
  els['kpi-catalog-note'].textContent = `${fmtInt(cat.catalog_public_count || 28000)} public + ${fmtInt(cat.fleet_count || 40)} LYRA`;
  els['kpi-fleet'].textContent = fmtInt(cat.fleet_count);
  els['kpi-events'].textContent = fmtInt(stats.total_events);
  els['kpi-events-note'].textContent = `≤ ${stats.catalog_event_radius_km ?? 1} km catalog volume`;
  els['kpi-action'].textContent = fmtInt(stats.fleet_requires_maneuver);
  els['kpi-action-note'].textContent = `Pc ≥ ${snap.thresholds?.pc ?? 1e-4}`;
  els['kpi-verified'].textContent = `${fmtInt(burns.verified ?? 0)}/${fmtInt(burns.plans_total ?? 0)}`;
  els['kpi-verified-note'].textContent = burns.no_new_conjunctions ? 'zero new conjunctions' : `${burns.new_conjunctions ?? 0} new events flagged`;

  els['tab-count-action'].textContent = fmtInt(stats.fleet_requires_maneuver);
  els['tab-count-fleet'].textContent = fmtInt(stats.fleet_events);
  els['tab-count-all'].textContent = fmtInt(stats.total_events);

  if (state.compact) {
    globe.configureCatalog(state.compact, state.compact.fleet_indices || []);
    const byType = cat.by_type || {};
    els['legend-payload'].textContent = fmtInt(byType.PAY);
    els['legend-debris'].textContent = fmtInt(byType.DEB);
    els['legend-fleet'].textContent = fmtInt(cat.fleet_count);
    els['legend-real'].textContent = fmtInt(cat.real_gp_count);
    els['legend-derived'].textContent = fmtInt(cat.satcat_derived_count);
    els['globe-sub'].textContent = `${fmtInt(cat.total_count)} tracked objects · SGP4 live propagation · ${snap.window_days}-day horizon`;
  }
  const d0 = state.t0Date;
  const d1 = new Date(d0.getTime() + state.windowS * 1000);
  els['timeline-date-left'].textContent = `${String(d0.getUTCDate()).padStart(2, '0')} ${MONTHS[d0.getUTCMonth()]} ${d0.getUTCFullYear()}`;
  els['timeline-date-right'].textContent = `${String(d1.getUTCDate()).padStart(2, '0')} ${MONTHS[d1.getUTCMonth()]} ${d1.getUTCFullYear()}`;

  timeline.setData({
    t0Iso: snap.t0_iso,
    windowS: state.windowS,
    timeline: snap.timeline,
    fleetEvents: state.fleetEvents,
    selectedId: state.selectedEventId,
  });
  timeline.setLive(state.live);
  timeline.setTime(state.currentT);

  if (!state.selectedEventId) {
    const first = state.fleetEvents.find((e) => e.requires_maneuver) || state.fleetEvents[0] || snap.events?.[0];
    if (first) selectEvent(first.id, { silent: true });
  } else {
    timeline.setSelected(state.selectedEventId, state.selectedTca ?? null);
  }
  loadQueue(true);
  buildMethodology();
}

// ------------------------------------------------------------------ clock & mode
function updateClock(t_s) {
  const t = Number(t_s) || 0;
  els['sim-clock'].textContent = fmtClock(t);
  els['sim-date'].textContent = fmtDate(t);
  els['frame-time'].textContent = fmtOffset(t);
  els['timeline-offset'].textContent = fmtOffset(t);
  els['timeline-utc'].textContent = fmtDateTime(new Date((state.t0Date ? state.t0Date.getTime() : Date.now()) + t * 1000).toISOString());
}
function updateModeUI() {
  const pill = els['mode-pill'];
  if (state.live) {
    pill.textContent = 'LIVE FEED';
    pill.classList.remove('scrub');
    els['btn-live'].classList.add('primary');
  } else {
    pill.textContent = state.playing ? `PLAYBACK ${state.speed}×` : 'SCRUB MODE';
    pill.classList.add('scrub');
    els['btn-live'].classList.remove('primary');
  }
  els['btn-play'].textContent = state.playing ? '⏸' : '▶';
}

function setLive(live) {
  state.live = !!live;
  if (state.live) {
    state.playing = false;
    wsSend({ type: 'set_live', enabled: true });
  }
  updateModeUI();
  timeline.setLive(state.live);
}

function handleScrub(t) {
  state.live = false;
  state.playing = false;
  state.currentT = Math.max(0, Math.min(state.windowS, t));
  timeline.setTime(state.currentT);
  updateClock(state.currentT);
  updateModeUI();
  const now = performance.now();
  if (now - state.lastScrubSent > 45) {
    state.lastScrubSent = now;
    wsSend({ type: 'set_time', t_s: state.currentT });
  }
}

function playbackLoop(ts) {
  requestAnimationFrame(playbackLoop);
  if (!state.playing) {
    state.playLast = ts;
    return;
  }
  if (!state.playLast) state.playLast = ts;
  const dt = Math.min(0.1, (ts - state.playLast) / 1000);
  state.playLast = ts;
  state.currentT = Math.min(state.windowS, state.currentT + dt * state.speed);
  timeline.setTime(state.currentT);
  updateClock(state.currentT);
  const now = performance.now();
  if (now - state.lastScrubSent > 90) {
    state.lastScrubSent = now;
    wsSend({ type: 'set_time', t_s: state.currentT });
  }
  if (state.currentT >= state.windowS - 0.01) {
    state.playing = false;
    updateModeUI();
  }
}
requestAnimationFrame(playbackLoop);

// ------------------------------------------------------------------ queue
function queueParams() {
  const p = new URLSearchParams();
  p.set('limit', String(state.queue.limit));
  p.set('offset', String(state.queue.offset));
  if (state.queue.q) p.set('q', state.queue.q);
  let sort = state.queue.sort;
  if (state.queue.tab === 'closest') sort = 'miss_asc';
  p.set('sort', sort);
  if (state.queue.tab === 'action') p.set('requires_maneuver', 'true');
  if (state.queue.tab === 'fleet') p.set('fleet_only', 'true');
  return p;
}

async function loadQueue(reset = false) {
  if (state.queue.loading) {
    state.queue.pending = { reset };
    return;
  }
  if (reset) {
    state.queue.offset = 0;
    state.queue.events = [];
  }
  state.queue.loading = true;
  const reqId = ++state.queue.requestId;
  try {
    const res = await fetch(`/api/events?${queueParams().toString()}`);
    const data = await res.json();
    if (reqId !== state.queue.requestId) return;
    state.queue.total = data.total;
    if (reset) state.queue.events = data.events;
    else state.queue.events = state.queue.events.concat(data.events);
    state.queue.offset = state.queue.events.length;
    renderQueue();
  } catch (err) {
    console.error(err);
    if (reset) els['event-list'].innerHTML = '<div class="empty-state">Unable to load conjunction queue.</div>';
  } finally {
    state.queue.loading = false;
    if (state.queue.pending) {
      const pending = state.queue.pending;
      state.queue.pending = null;
      loadQueue(pending.reset);
    }
  }
}

function renderQueue() {
  const list = els['event-list'];
  if (!state.queue.events.length) {
    list.innerHTML = '<div class="empty-state">No conjunctions match the current filters.</div>';
    els['btn-load-more'].classList.add('hidden');
    els['queue-range'].textContent = '0 events';
    return;
  }
  list.innerHTML = state.queue.events.map((ev) => {
    const o1 = ev.object1 || {};
    const o2 = ev.object2 || {};
    const fleet = ev.fleet;
    const risk = riskClass(ev.risk);
    const sel = ev.id === state.selectedEventId ? ' selected' : '';
    const fleetTag = fleet ? '<span class="ec-fleet-tag">LYRA</span>' : '';
    const burn = ev.burn;
    let badge = `<span class="ec-badge ${risk}">${riskLabel(ev.risk)}</span>`;
    if (burn && burn.verified) badge = '<span class="ec-badge verified">✓ VERIFIED</span>';
    else if (ev.requires_maneuver && !burn) badge = '<span class="ec-badge high">ACTION</span>';
    const pcOne = ev.pc > 0 ? `<small>${fmtOneIn(ev.pc)}</small>` : '<small>no measurable risk</small>';
    return `<div class="event-card risk-${risk}${sel}" data-event-id="${esc(ev.id)}">
      <div class="ec-names">${fleetTag}${esc(o1.name || '—')}<span class="vs">×</span>${esc(o2.name || '—')}</div>
      <div class="ec-pc">${fmtPc(ev.pc)}${pcOne}</div>
      <div class="ec-meta">
        <span class="miss">MISS ${ev.miss_m != null ? Number(ev.miss_m).toFixed(ev.miss_m < 100 ? 1 : 0) : '—'} m</span>
        <span class="tca">${fmtOffset(ev.tca_s, true)}</span>
        ${badge}
      </div>
      <div class="ec-meta" style="justify-content:flex-end"><span class="mono-dim">${esc(fmtTimeOnly(ev.tca_iso))}</span></div>
    </div>`;
  }).join('');
  els['btn-load-more'].classList.toggle('hidden', state.queue.events.length >= state.queue.total);
  els['queue-range'].textContent = `${fmtInt(state.queue.events.length)} / ${fmtInt(state.queue.total)} events`;
  els['queue-total'].textContent = `${fmtInt(state.queue.total)} EVENTS`;
  const selectedEl = list.querySelector('.event-card.selected');
  if (selectedEl) selectedEl.scrollIntoView({ block: 'nearest' });
}

function markQueueSelection() {
  document.querySelectorAll('.event-card').forEach((el) => {
    el.classList.toggle('selected', el.dataset.eventId === state.selectedEventId);
  });
}

// ------------------------------------------------------------------ event detail
async function selectEvent(id, { silent = false } = {}) {
  if (!id) return;
  state.selectedEventId = id;
  state.selectedTca = null;
  markQueueSelection();
  const known = state.fleetEvents.find((e) => e.id === id) || state.queue.events.find((e) => e.id === id) || state.snapshot?.events?.find((e) => e.id === id);
  if (known) {
    state.selectedTca = known.tca_s;
    timeline.setSelected(id, known.tca_s);
  } else {
    timeline.setSelected(id, null);
  }
  els['globe-mode-label'].textContent = 'ENCOUNTER FOCUS';
  try {
    const res = await fetch(`/api/events/${encodeURIComponent(id)}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const detail = await res.json();
    if (state.selectedEventId !== id) return;
    applyDetail(detail);
  } catch (err) {
    if (!silent) toast(`Could not load event detail: ${err.message}`, 'error');
  }
}

function applyDetail(detail) {
  state.selectedDetail = detail;
  els['detail-scroll'].scrollTop = 0;
  state.selectedTca = detail.tca_s;
  timeline.setSelected(detail.id, detail.tca_s);
  encounter.update(detail);
  globe.setSelectedEvent(detail);
  els['detail-empty'].classList.add('hidden');
  els['detail-content'].classList.remove('hidden');

  const o1 = detail.object1 || {};
  const o2 = detail.object2 || {};
  const g = detail.geometry || {};
  const risk = riskClass(detail.risk);
  els['detail-eyebrow'].textContent = detail.fleet ? 'FLEET ENCOUNTER' : 'CATALOG CONJUNCTION';
  els['detail-risk'].textContent = riskLabel(detail.risk);
  els['detail-risk'].className = `risk-badge ${risk}`;
  els['detail-title'].innerHTML = `${esc(o1.name)} <span class="slash">×</span> ${esc(o2.name)}`;
  els['detail-sub'].textContent = `TCA ${fmtDateTime(detail.tca_iso)} · ${fmtOffset(detail.tca_s)}`;
  const tags = [];
  if (o1.fleet || o2.fleet) tags.push('<span class="tag fleet">LYRA FLEET INVOLVED</span>');
  if (detail.requires_maneuver) tags.push('<span class="tag danger">Pc ≥ 1e-4 · ACTION REQUIRED</span>');
  else if (detail.fleet) tags.push('<span class="tag">FLEET WATCH · BELOW ACTION THRESHOLD</span>');
  else tags.push('<span class="tag">CATALOG MONITORING</span>');
  if (detail.burn_plan?.verified) tags.push('<span class="tag verified">✓ BURN VERIFIED · NO NEW CONJUNCTIONS</span>');
  if (detail.id) tags.push(`<span class="tag">EVENT ${esc(detail.id)}</span>`);
  els['detail-tags'].innerHTML = tags.join('');

  els['m-tca'].textContent = fmtTimeOnly(detail.tca_iso);
  els['m-tca-sub'].textContent = `DAY ${Math.floor(detail.tca_s / 86400) + 1}/7 · ${fmtOffset(detail.tca_s, true)}`;
  els['m-miss'].textContent = `${detail.miss_km.toFixed(4)} km`;
  els['m-miss-sub'].textContent = `${Number(detail.miss_m).toFixed(1)} m · B-plane ${Math.hypot(...(g.b_plane_miss_km || [0, 0])).toFixed(3)} km`;
  els['m-pc'].textContent = fmtPc(detail.pc);
  els['m-pc-sub'].textContent = fmtOneIn(detail.pc);
  els['m-vrel'].textContent = `${detail.vrel_km_s.toFixed(3)} km/s`;
  els['m-vrel-sub'].textContent = `at TCA`;
  els['m-sigma'].textContent = `${(g.sigma_major_m || 0).toFixed(0)} × ${(g.sigma_minor_m || 0).toFixed(0)} m`;
  els['m-sigma-sub'].textContent = `major × minor · 1σ`;
  els['m-hbr'].textContent = `${(g.hbr_m || 0).toFixed(2)} m`;
  els['m-hbr-sub'].textContent = `combined radius`;
  els['encounter-frame-note'].textContent = `relative track ±90 s · ${(g.vrel_km_s || detail.vrel_km_s).toFixed(2)} km/s`;

  const fillObject = (prefix, obj, label) => {
    els[`${prefix}-label`].textContent = obj.fleet ? 'LYRA FLEET SPACECRAFT' : (obj.type === 'DEB' ? 'CATALOG DEBRIS' : obj.type === 'PAY' ? 'CATALOG PAYLOAD' : 'CATALOG OBJECT');
    els[`${prefix}-name`].textContent = obj.name;
    const rcs = obj.rcs != null ? ` · RCS ${Number(obj.rcs).toFixed(1)} m²` : '';
    els[`${prefix}-meta`].textContent = `NORAD ${obj.norad_id} · ${obj.type} · ${obj.orbit_class}${rcs}`;
  };
  fillObject('obj1', o1, 'OBJECT 1');
  fillObject('obj2', o2, 'OBJECT 2');

  // TLE details
  const tles = [];
  if (g.object1_tle) tles.push({ name: o1.name, ...g.object1_tle });
  if (g.object2_tle) tles.push({ name: o2.name, ...g.object2_tle });
  if (detail.burn_plan?.tle_after) tles.push({ name: `${detail.burn_plan.fleet_name} · POST-BURN`, ...detail.burn_plan.tle_after });
  els['tle-grid'].innerHTML = tles.map((t) => `<div class="tle-block">${esc(t.name)}\n${esc(t.line1)}\n${esc(t.line2)}</div>`).join('');

  renderBurnSection(detail);
}

// ------------------------------------------------------------------ burn UI
function setPreviewBadge(text, cls = '') {
  els['preview-badge'].textContent = text;
  els['preview-badge'].className = `preview-badge ${cls}`;
}

function renderBurnSection(detail) {
  const plan = detail.burn_plan || null;
  const fleet = !!detail.fleet;
  const action = !!detail.requires_maneuver;
  const body = els['burn-planner-body'];
  const info = els['burn-no-action'];
  const pill = els['burn-status-pill'];
  const extras = body.querySelectorAll('.planner-divider, .control-row, .planner-actions, .preview-card, .planner-footer');
  const verification = state.snapshot?.verification || {};
  const burnMeta = state.snapshot?.burns || {};

  if (plan) {
    const cleared = plan.direction === 'none' || plan.status === 'cleared_by_prior_burn';
    const after = plan.after || {};
    const before = plan.before || {};
    pill.textContent = plan.verified ? (cleared ? 'CLEARED · VERIFIED' : 'VERIFIED · NO NEW CONJUNCTIONS') : String(plan.status || 'PLANNED').toUpperCase();
    pill.className = `burn-status-pill ${plan.verified ? (cleared ? 'cleared' : 'verified') : 'watch'}`;
    info.classList.add('hidden');
    body.classList.remove('hidden');
    els['burn-plan-card'].classList.remove('hidden');
    if (cleared) {
      els['plan-main'].innerHTML = `NO ADDITIONAL BURN · <span class="accent-cyan">CLEARED BY PRIOR MANEUVER</span>`;
      els['plan-seal'].textContent = plan.verified ? '✓ VERIFIED' : 'PENDING';
      els['plan-seal'].className = `verified-seal${plan.verified ? '' : ' not'}`;
      els['plan-dv'].textContent = '0.00 m/s';
      els['plan-burn-time'].textContent = '—';
      els['plan-after-miss'].textContent = `${(after.miss_km ?? 0).toFixed(2)} km`;
      els['plan-after-pc'].textContent = fmtPc(after.pc);
      els['proof-text'].textContent = 'Prior LYRA burn already cleared this event · re-screen confirmed';
      els['proof-meta'].textContent = `No new conjunctions for ${plan.fleet_name} · fleet re-screen ${verification.dt_s ?? 15}s grid / ${verification.spatial_km ?? 140} km sweep · ${verification.elapsed_s?.toFixed(1) ?? '—'}s`;
      extras.forEach((el) => el.classList.add('hidden'));
    } else {
      els['plan-main'].innerHTML = `${esc(plan.direction.toUpperCase())} BURN · <span class="accent-cyan">Δv ${Number(plan.delta_v_m_s).toFixed(2)} m/s</span> · T−${Math.round((plan.lead_time_s || 2400) / 60)} min`;
      els['plan-seal'].textContent = plan.verified ? '✓ VERIFIED' : 'PENDING';
      els['plan-seal'].className = `verified-seal${plan.verified ? '' : ' not'}`;
      els['plan-dv'].textContent = `${Number(plan.delta_v_m_s).toFixed(3)} m/s`;
      els['plan-burn-time'].textContent = fmtTimeOnly(state.t0Date ? new Date(state.t0Date.getTime() + plan.burn_time_s * 1000).toISOString() : null);
      els['plan-after-miss'].textContent = `${after.miss_km.toFixed(3)} km`;
      els['plan-after-pc'].textContent = fmtPc(after.pc);
      els['proof-text'].textContent = plan.verified
        ? `Fleet re-screen passed · 0 new conjunctions · 0 high-risk`
        : `Mitigation computed · verification pending`;
      const optNote = plan.optimized ? ' · optimized clean candidate' : '';
      els['proof-meta'].textContent = `${verification.plans_verified ?? burnMeta.verified ?? '—'}/${verification.plans_total ?? burnMeta.plans_total ?? '—'} fleet plans verified · ${verification.dt_s ?? 15}s grid · ${verification.spatial_km ?? 140} km sweep · ${verification.catalog_objects ?? 28040} objects · ${verification.elapsed_s?.toFixed(1) ?? '—'}s${optNote}`;
      extras.forEach((el) => el.classList.remove('hidden'));
    }
    els['planner-footnote'].textContent = `Full proof uses fleet re-screen (${verification.catalog_objects ?? 28040} objects, ${verification.days ?? 7} days).`;
    els['burn-title'].textContent = cleared ? 'Prior Burn Resolution' : 'Maneuver Design';
    // Load controls from the verified plan.
    const dir = plan.direction === 'retrograde' ? 'retrograde' : 'prograde';
    state.burn.direction = dir;
    state.burn.dv = cleared ? 0.2 : Math.max(0.01, Math.abs(Number(plan.delta_v_m_s) || 0.2));
    state.burn.lead = cleared ? 40 : Math.round((plan.lead_time_s || 2400) / 60);
    syncBurnControls();
    if (cleared) {
      // Keep preview hidden for cleared events.
    } else {
      showPlanAsPreview(plan);
    }
    return;
  }

  // No precomputed plan.
  body.classList.add('hidden');
  info.classList.remove('hidden');
  if (fleet && action) {
    pill.textContent = 'AWAITING PLAN';
    pill.className = 'burn-status-pill watch';
    els['burn-no-action-text'].textContent = 'This fleet event is above the Pc threshold but has no precomputed burn. Run the live screening pipeline to generate and verify a plan.';
  } else if (fleet) {
    pill.textContent = 'NO ACTION REQUIRED';
    pill.className = 'burn-status-pill watch';
    els['burn-no-action-text'].textContent = 'Below the 1e-4 action threshold. Continue monitoring; no avoidance burn is required.';
  } else {
    pill.textContent = 'MONITORING ONLY';
    pill.className = 'burn-status-pill watch';
    els['burn-no-action-text'].textContent = 'Catalog-to-catalog conjunction. No operator maneuver is required for this event; LYRA assets are not involved.';
  }
  els['burn-title'].textContent = 'Maneuver Design';
}

function syncBurnControls() {
  document.querySelectorAll('#direction-control button').forEach((b) => {
    b.classList.toggle('active', b.dataset.dir === state.burn.direction);
  });
  els['dv-slider'].value = String(state.burn.dv);
  els['lead-slider'].value = String(state.burn.lead);
  els['dv-readout'].textContent = `${Number(state.burn.dv).toFixed(2)} m/s`;
  els['lead-readout'].textContent = `${state.burn.lead} min before TCA`;
}

function showPlanAsPreview(plan) {
  const after = plan.after || {};
  const before = plan.before || {};
  setPreviewBadge(plan.verified ? 'VERIFIED PLAN' : 'PLANNED', plan.verified ? 'good' : '');
  els['preview-miss'].textContent = `${(after.miss_km ?? 0).toFixed(3)} km`;
  els['preview-pc'].textContent = fmtPc(after.pc);
  els['preview-shift'].textContent = `${((after.tca_s ?? 0) - (before.tca_s ?? 0)).toFixed(2)} s`;
  els['preview-status'].textContent = after.pc < 1e-4 ? 'CLEARED' : 'HIGH RISK';
  els['preview-note'].textContent = 'Verified plan loaded. Adjust the controls for a quick single-pair what-if look.';
}

function schedulePreview() {
  clearTimeout(state.previewTimer);
  state.previewTimer = setTimeout(runPreview, 220);
}

async function runPreview() {
  const detail = state.selectedDetail;
  if (!detail || !detail.fleet) return;
  const reqId = ++state.previewRequestId;
  setPreviewBadge('COMPUTING…', '');
  els['preview-note'].textContent = 'Propagating maneuvered trajectory and recomputing TCA, miss distance and Pc…';
  try {
    const res = await fetch('/api/burn/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        event_id: detail.id,
        direction: state.burn.direction,
        delta_v_m_s: Number(state.burn.dv),
        lead_time_s: Number(state.burn.lead) * 60,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    if (reqId !== state.previewRequestId) return;
    updatePreview(data);
  } catch (err) {
    if (reqId === state.previewRequestId) {
      setPreviewBadge('ERROR', 'warn');
      els['preview-note'].textContent = `Preview failed: ${err.message}`;
    }
  }
}

function updatePreview(preview) {
  const after = preview.after || {};
  const before = preview.before || {};
  const good = after.pc < 1e-4;
  setPreviewBadge(good ? 'MITIGATED' : 'STILL HIGH RISK', good ? 'good' : 'warn');
  els['preview-miss'].textContent = `${(after.miss_km ?? 0).toFixed(3)} km`;
  els['preview-pc'].textContent = fmtPc(after.pc);
  els['preview-shift'].textContent = `${((after.tca_s ?? 0) - (before.tca_s ?? 0)).toFixed(2)} s`;
  els['preview-status'].textContent = good ? 'CLEARED' : 'NOT CLEARED';
  const plan = state.selectedDetail?.burn_plan;
  let matches = false;
  if (plan && plan.direction !== 'none') {
    matches = (plan.direction === preview.direction) && Math.abs(Math.abs(plan.delta_v_m_s) - Math.abs(preview.delta_v_m_s)) < 0.011 && Math.abs((plan.lead_time_s || 2400) - preview.lead_time_s) < 10;
  }
  els['preview-note'].textContent = matches
    ? '✓ Matches the fleet-re-screened verified plan. Full proof: 0 new conjunctions.'
    : 'Quick single-pair look. Load the verified plan or run the fleet re-screen for full-fleet proof.';
}

// ------------------------------------------------------------------ job banner
function showJobBanner() {
  els['job-banner'].classList.remove('hidden');
}
function hideJobBanner() {
  els['job-banner'].classList.add('hidden');
  els['btn-verify-fleet'].disabled = false;
  els['btn-run-screen'].disabled = false;
}
function setJobBar(progress, subtitle) {
  showJobBanner();
  const pct = Math.max(0, Math.min(1, Number(progress) || 0));
  els['job-bar-fill'].style.width = `${(pct * 100).toFixed(1)}%`;
  els['job-pct'].textContent = `${Math.round(pct * 100)}%`;
  if (subtitle) els['job-sub'].textContent = subtitle;
}
function updateJob(job) {
  if (!job) return;
  state.job = job;
  if (job.running) {
    showJobBanner();
    const stage = String(job.stage || '');
    els['job-title'].textContent = stage.startsWith('verify') ? 'LIVE FLEET RE-SCREEN' : 'LIVE SCREENING PIPELINE';
    setJobBar(job.progress || 0, stage.replace(/[:_]/g, ' '));
    els['btn-verify-fleet'].disabled = true;
    els['btn-run-screen'].disabled = true;
  } else if (job.stage === 'complete' || job.stage === 'idle') {
    hideJobBanner();
  } else if (job.stage === 'error') {
    hideJobBanner();
  }
}
function updateJobFromProgress(msg) {
  showJobBanner();
  els['job-title'].textContent = msg.rescreen ? 'LIVE FLEET RE-SCREEN' : 'LIVE SCREENING PIPELINE';
  const stage = msg.stage || '';
  let pct = Number(msg.progress);
  if (!Number.isFinite(pct)) pct = 0;
  if (stage === 'coarse' || stage === 'coarse_start') pct = pct * 0.72;
  else if (stage === 'cluster' || stage === 'refine') pct = 0.72 + Math.min(0.28, Math.max(0, pct - 0.85) / 0.15 * 0.28);
  else if (stage === 'rescreen_coarse') pct = pct * 0.85;
  else if (stage === 'rescreen_refine') pct = 0.85 + Math.max(0, pct - 0.85);
  let sub = `${fmtInt(msg.completed_steps)} / ${fmtInt(msg.total_steps)} steps`;
  if (msg.hits != null) sub += ` · ${fmtInt(msg.hits)} proximity hits`;
  if (msg.clusters != null) sub += ` · ${fmtInt(msg.clusters)} clusters`;
  if (msg.refined != null) sub += ` · ${fmtInt(msg.refined)} refined`;
  if (msg.elapsed_s != null) sub += ` · ${msg.elapsed_s.toFixed(1)}s`;
  setJobBar(pct, sub);
  els['btn-verify-fleet'].disabled = true;
  els['btn-run-screen'].disabled = true;
}
function updateJobFromBurn(msg) {
  showJobBanner();
  els['job-title'].textContent = 'LIVE SCREENING PIPELINE';
  if (msg.stage === 'burn_plan') {
    const frac = (msg.done || 0) / Math.max(1, msg.total || 1);
    setJobBar(0.76 + frac * 0.04, `Planning avoidance burns · ${msg.done || 0}/${msg.total || 0}`);
  } else if (msg.stage === 'rescreen_start' || msg.stage === 'rescreen_coarse' || msg.stage === 'rescreen_cluster' || msg.stage === 'rescreen_refine') {
    updateJobFromProgress({ ...msg, stage: msg.stage, rescreen: true });
    els['job-title'].textContent = 'LIVE BURN VERIFICATION RE-SCREEN';
    const pct = 0.8 + 0.2 * (Number(msg.progress) || 0);
    let sub = `${fmtInt(msg.completed_steps || 0)} / ${fmtInt(msg.total_steps || 0)} steps`;
    if (msg.hits != null) sub += ` · ${fmtInt(msg.hits)} hits`;
    if (msg.clusters != null) sub += ` · ${fmtInt(msg.clusters)} clusters`;
    if (msg.elapsed_s != null) sub += ` · ${msg.elapsed_s.toFixed(1)}s`;
    setJobBar(pct, sub);
  }
}

// ------------------------------------------------------------------ object inspector
async function inspectObject(index) {
  try {
    const res = await fetch(`/api/object/${index}?t_s=${state.currentT.toFixed(2)}`);
    if (!res.ok) return;
    const data = await res.json();
    state.objectCardIndex = index;
    const obj = data.object || {};
    els['obj-card-kind'].textContent = obj.fleet ? 'LYRA FLEET SPACECRAFT' : (obj.type === 'DEB' ? 'CATALOG DEBRIS' : obj.type === 'PAY' ? 'CATALOG PAYLOAD' : 'CATALOG OBJECT');
    els['obj-card-name'].textContent = obj.name || '—';
    const geo = data.geodetic || {};
    els['obj-card-grid'].innerHTML = `
      <div>NORAD ID<b>${esc(obj.norad_id)}</b></div>
      <div>ORBIT CLASS<b>${esc(obj.orbit_class)}</b></div>
      <div>LATITUDE<b>${Number(geo.lat || 0).toFixed(3)}°</b></div>
      <div>LONGITUDE<b>${Number(geo.lon || 0).toFixed(3)}°</b></div>
      <div>ALTITUDE<b>${Number(geo.alt_km || 0).toFixed(1)} km</b></div>
      <div>SPEED<b>${Number(data.speed_km_s || 0).toFixed(2)} km/s</b></div>
      <div>OWNER<b>${esc(obj.owner || '—')}</b></div>
      <div>SOURCE<b>${esc(obj.source || '—')}</b></div>
    `;
    els['object-card'].classList.remove('hidden');
  } catch (err) {
    console.error(err);
  }
}

// ------------------------------------------------------------------ methodology
function buildMethodology() {
  const snap = state.snapshot;
  if (!snap) return;
  const cat = snap.catalog?.summary || {};
  const stats = snap.screening?.stats || {};
  const burns = snap.burns || {};
  const ver = snap.verification || {};
  const params = snap.screening?.params || {};
  els['modal-body'].innerHTML = `
    <h3>1 · Catalog ingestion</h3>
    <p>The control room loads a <b>${fmtInt(cat.total_count)}</b>-object catalog: <b>${fmtInt(cat.catalog_public_count || 28000)}</b> public tracked objects plus the <b>40</b>-satellite LYRA constellation. Of the public objects, <b>${fmtInt(cat.real_gp_count)}</b> carry live CelesTrak GP element sets (active payloads, major debris clouds and analyst objects) and <b>${fmtInt(cat.satcat_derived_count)}</b> are tracked SATCAT objects without a current GP element set, phased deterministically from their SATCAT period, inclination, apogee and perigee and flagged <code>satcat-derived</code>. LYRA orbits are designed to cross selected catalog objects inside the 7-day window so the avoidance workflow is exercised on realistic high-risk encounters.</p>
    <div class="modal-stats">
      <div class="modal-stat"><span>PUBLIC CATALOG</span><b>${fmtInt(cat.catalog_public_count || 28000)}</b></div>
      <div class="modal-stat"><span>LYRA FLEET</span><b>${fmtInt(cat.fleet_count)}</b></div>
      <div class="modal-stat"><span>REAL GP ELEMENT SETS</span><b>${fmtInt(cat.real_gp_count)}</b></div>
    </div>
    <h3>2 · Propagation &amp; screening</h3>
    <p>Every object is propagated with the official <b>SGP4</b> implementation (WGS-72 gravity model). The all-on-all sweep uses a <b>${params.dt_s ?? 5}-second</b> grid with a <b>${params.spatial_km ?? 50} km</b> KD-tree query radius. A centred linear TCA estimate over each interval guarantees detection of every conjunction inside the <b>${stats.catalog_event_radius_km ?? 1} km</b> catalogue screening volume even at the ~16 km/s maximum LEO relative velocity. Candidate pairs are re-propagated with SGP4 and refined with a parabolic minimum.</p>
    <ul>
      <li><b>${fmtInt(stats.total_events)}</b> conjunctions screened in the 7-day window (${fmtInt(stats.catalog_events)} catalog, ${fmtInt(stats.fleet_events)} fleet watch events).</li>
      <li>Fleet events are additionally screened out to <b>${stats.fleet_event_radius_km ?? 25} km</b> so every encounter that could produce Pc ≥ 1e-4 is captured.</li>
      <li><b>${fmtInt(stats.fleet_requires_maneuver)}</b> fleet events are at or above the <b>1 in 10,000 (1e-4)</b> Pc action threshold.</li>
      <li>Co-orbiting / docked pairs with relative velocity below 10 m/s are excluded as persistent formations.</li>
    </ul>
    <h3>3 · Probability of collision</h3>
    <p>Each object carries a position covariance in its local radial / along-track / cross-track frame. The two covariances are summed in ECI and projected onto the encounter (B) plane perpendicular to relative velocity. Pc is the exact integral of the resulting 2-D Gaussian over the hard-body disk (combined equivalent-sphere radius from RCS, with physical floors). The LYRA fleet uses a tighter precise-orbit-determination budget than public TLE objects.</p>
    <h3>4 · Avoidance burn &amp; proof</h3>
    <p>For each fleet event with Pc ≥ 1e-4 the planner maps a tangential prograde/retrograde impulse to a TLE mean-motion update (<code>Δn/n = −3 Δv_t/v</code>), preserving mean longitude at the burn epoch. It searches for the smallest burn that drives the encounter Pc below 1e-6, then re-screens every maneuvered LYRA satellite against the entire catalog with a <b>${ver.dt_s ?? 15}-second / ${ver.spatial_km ?? 140} km</b> sweep to prove no new conjunction is created.</p>
    <div class="modal-stats">
      <div class="modal-stat"><span>BURNS VERIFIED</span><b>${burns.verified ?? 0} / ${burns.plans_total ?? 0}</b></div>
      <div class="modal-stat"><span>NEW CONJUNCTIONS</span><b>${ver.no_new_conjunctions ? '0' : String(burns.new_conjunctions ?? '—')}</b></div>
      <div class="modal-stat"><span>RE-SCREEN</span><b>${ver.dt_s ?? 15}s · ${ver.spatial_km ?? 140} km</b></div>
    </div>
    <p class="mono-dim">Screening generated ${esc(snap.screening?.generated_at || '—')} · burn verification ${esc(burns.generated_at || '—')} · live WebSocket telemetry streams current ECEF positions and job progress.</p>
  `;
}

// ------------------------------------------------------------------ event listeners
function bindUI() {
  // Queue tabs
  els['queue-tabs'].addEventListener('click', (e) => {
    const btn = e.target.closest('.qtab');
    if (!btn) return;
    document.querySelectorAll('.qtab').forEach((b) => b.classList.toggle('active', b === btn));
    state.queue.tab = btn.dataset.tab;
    if (state.queue.tab === 'closest') els['queue-sort'].value = 'miss_asc';
    loadQueue(true);
  });
  els['queue-sort'].addEventListener('change', () => {
    state.queue.sort = els['queue-sort'].value;
    loadQueue(true);
  });
  let searchTimer = null;
  els['queue-search'].addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.queue.q = els['queue-search'].value.trim();
      loadQueue(true);
    }, 240);
  });
  els['event-list'].addEventListener('click', (e) => {
    const card = e.target.closest('.event-card');
    if (card) selectEvent(card.dataset.eventId);
  });
  els['btn-load-more'].addEventListener('click', () => loadQueue(false));

  // Globe controls
  els['btn-reset-view'].addEventListener('click', () => globe.resetView());
  els['btn-focus-event'].addEventListener('click', () => {
    if (state.selectedDetail) globe.focusOnEvent(state.selectedDetail);
  });
  els['layer-payloads'].addEventListener('change', (e) => globe.setLayer('payloads', e.target.checked));
  els['layer-debris'].addEventListener('change', (e) => globe.setLayer('debris', e.target.checked));
  els['layer-fleet'].addEventListener('change', (e) => globe.setLayer('fleet', e.target.checked));
  els['layer-orbits'].addEventListener('change', (e) => globe.setLayer('orbits', e.target.checked));
  els['obj-card-close'].addEventListener('click', () => els['object-card'].classList.add('hidden'));

  // Timeline controls
  els['btn-play'].addEventListener('click', () => {
    if (state.playing) {
      state.playing = false;
      updateModeUI();
      return;
    }
    state.live = false;
    state.playing = true;
    state.playLast = 0;
    if (state.currentT >= state.windowS - 1) state.currentT = 0;
    updateModeUI();
    timeline.setLive(false);
  });
  els['btn-live'].addEventListener('click', () => setLive(true));
  els['speed-select'].addEventListener('change', () => {
    state.speed = Number(els['speed-select'].value) || 120;
    updateModeUI();
  });

  // Burn planner
  els['direction-control'].addEventListener('click', (e) => {
    const btn = e.target.closest('button');
    if (!btn) return;
    state.burn.direction = btn.dataset.dir;
    syncBurnControls();
    schedulePreview();
  });
  els['dv-slider'].addEventListener('input', () => {
    state.burn.dv = Number(els['dv-slider'].value);
    els['dv-readout'].textContent = `${state.burn.dv.toFixed(2)} m/s`;
    schedulePreview();
  });
  els['lead-slider'].addEventListener('input', () => {
    state.burn.lead = Number(els['lead-slider'].value);
    els['lead-readout'].textContent = `${state.burn.lead} min before TCA`;
    schedulePreview();
  });
  els['btn-preview-burn'].addEventListener('click', () => runPreview());
  els['btn-load-plan'].addEventListener('click', () => {
    const plan = state.selectedDetail?.burn_plan;
    if (!plan || plan.direction === 'none') return;
    state.burn.direction = plan.direction === 'retrograde' ? 'retrograde' : 'prograde';
    state.burn.dv = Math.abs(Number(plan.delta_v_m_s) || 0.2);
    state.burn.lead = Math.round((plan.lead_time_s || 2400) / 60);
    syncBurnControls();
    showPlanAsPreview(plan);
  });
  els['btn-verify-fleet'].addEventListener('click', () => {
    if (state.job?.running) {
      toast('A background job is already running.');
      return;
    }
    if (wsSend({ type: 'run_verify' })) {
      toast('Fleet re-screen started — streaming progress live.');
      showJobBanner();
      els['job-title'].textContent = 'LIVE BURN VERIFICATION RE-SCREEN';
      setJobBar(0.0, 'starting fleet re-screen…');
    } else {
      toast('WebSocket is not connected yet.', 'error');
    }
  });

  // Modal
  const openModal = () => els['modal-backdrop'].classList.remove('hidden');
  const closeModal = () => els['modal-backdrop'].classList.add('hidden');
  els['btn-methodology'].addEventListener('click', openModal);
  els['modal-close'].addEventListener('click', closeModal);
  els['modal-done'].addEventListener('click', closeModal);
  els['modal-backdrop'].addEventListener('click', (e) => {
    if (e.target === els['modal-backdrop']) closeModal();
  });
  els['btn-run-screen'].addEventListener('click', () => {
    if (state.job?.running) {
      toast('A background job is already running.');
      return;
    }
    if (wsSend({ type: 'run_screen' })) {
      closeModal();
      toast('Full 7-day live screening started — progress streams over WebSocket.');
      showJobBanner();
      els['job-title'].textContent = 'LIVE SCREENING PIPELINE';
      setJobBar(0.0, 'starting coarse sweep…');
    } else {
      toast('WebSocket is not connected yet.', 'error');
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeModal();
  });
}

bindUI();
updateClock(0);
updateModeUI();
connectWS();

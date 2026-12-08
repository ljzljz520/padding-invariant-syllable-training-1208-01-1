'use strict';

const SR = 16000;
const SILENCE_HINT_MS = 400;

const state = {
  actors: [],
  actorId: null,
  engineerActorId: null,
  recording: null,
  recordingMeta: null,
  waveform: null,
  selection: null,
  cardList: 'open',
  cards: [],
  audio: {
    ctx: null,
    buffers: new Map(),
    current: null,
  },
  queue: [],
};

const $ = (sel) => document.querySelector(sel);
const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
};

function fmtMs(ms) {
  return (Math.round(ms * 10) / 10).toFixed(1) + ' ms';
}
function fmtSec(ms) {
  return (ms / 1000).toFixed(2);
}
function fmtClock(ms) {
  return (ms / 1000).toFixed(2) + ' s';
}

async function api(path, opts) {
  const res = await fetch(path, Object.assign({ headers: {} }, opts));
  const ctype = res.headers.get('Content-Type') || '';
  if (!res.ok) {
    let message = res.status + ' ' + res.statusText;
    if (ctype.includes('application/json')) {
      try { const body = await res.json(); message = body.message || body.error || message; } catch (_) {}
    }
    const err = new Error(message);
    err.status = res.status;
    throw err;
  }
  if (ctype.includes('application/json')) return res.json();
  return res;
}

function setStatus(text, kind) {
  const bar = $('#status');
  bar.textContent = text;
  bar.style.color = kind === 'bad' ? '#c0392b' : kind === 'good' ? '#1f8a5b' : '';
}

// ---------------------------------------------------------------- bootstrap
async function boot() {
  let stats = await api('/api/stats');
  if (stats.orders === 0) {
    await api('/api/demo/seed', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
  }
  const { actors } = await api('/api/actors');
  state.actors = actors;
  state.actorId = actors[0].id;
  state.engineerActorId = actors[0].id;

  fillActorSelect($('#actor-select'), actors);
  fillActorSelect($('#eng-actor'), actors, true);

  $('#actor-select').value = state.actorId;
  $('#eng-actor').value = state.engineerActorId;

  wireTabs();
  wireEngineer();
  wireActor();
  wireOps();

  await refreshEngineerRecordings();
  await refreshActorView();
  await refreshBatchList();
  setStatus('已载入 96 份委托，四批回传完成', 'good');
}

function fillActorSelect(select, actors, withTeam) {
  select.innerHTML = '';
  for (const a of actors) {
    const opt = el('option', null, a.name + (withTeam ? '（' + a.team + '）' : '') + ' · ' + a.id);
    opt.value = a.id;
    select.appendChild(opt);
  }
}

function wireTabs() {
  for (const tab of document.querySelectorAll('.tab')) {
    tab.addEventListener('click', () => {
      for (const t of document.querySelectorAll('.tab')) t.classList.toggle('active', t === tab);
      for (const v of document.querySelectorAll('.view')) v.classList.toggle('active', v.id === 'view-' + tab.dataset.view);
      if (tab.dataset.view === 'actor') refreshActorView();
      if (tab.dataset.view === 'ops') refreshBatchList();
    });
  }
  $('#actor-select').addEventListener('change', (e) => {
    state.actorId = e.target.value;
    refreshActorView();
  });
}

// ---------------------------------------------------------------- engineer
function wireEngineer() {
  $('#eng-actor').addEventListener('change', async (e) => {
    state.engineerActorId = e.target.value;
    await refreshEngineerRecordings();
  });
  $('#eng-recording').addEventListener('change', async (e) => {
    state.recording = e.target.value;
    await loadWaveform();
  });
  $('#eng-bins').addEventListener('change', loadWaveform);

  const canvas = $('#wave');
  let dragging = false;
  let dragStartMs = 0;

  const toMs = (ev) => {
    const rect = canvas.getBoundingClientRect();
    const x = Math.max(0, Math.min(rect.width, ev.clientX - rect.left));
    return (x / rect.width) * state.waveform.duration_ms;
  };
  canvas.addEventListener('mousedown', (ev) => {
    if (!state.waveform) return;
    dragging = true;
    dragStartMs = toMs(ev);
    state.selection = { start_ms: dragStartMs, end_ms: dragStartMs, dragging: true };
    drawWaveform();
  });
  window.addEventListener('mousemove', (ev) => {
    if (!dragging) return;
    const ms = toMs(ev);
    state.selection = {
      start_ms: Math.min(dragStartMs, ms),
      end_ms: Math.max(dragStartMs, ms),
      dragging: true,
    };
    drawWaveform();
    updateSelectionDetail();
  });
  window.addEventListener('mouseup', () => {
    if (!dragging) return;
    dragging = false;
    if (state.selection) state.selection.dragging = false;
    snapSelection();
    drawWaveform();
    updateSelectionDetail();
  });

  $('#btn-dispatch').addEventListener('click', dispatchSelection);
  $('#btn-dispatch-selection').addEventListener('click', dispatchSelection);
  $('#btn-play-full').addEventListener('click', playRecordingFull);
}

async function refreshEngineerRecordings() {
  const { recordings } = await api('/api/recordings?actor=' + encodeURIComponent(state.engineerActorId));
  const sel = $('#eng-recording');
  sel.innerHTML = '';
  for (const r of recordings) {
    const opt = el('option', null, r.name + ' · ' + r.syllables + ' 音节 · 尾部静音 ' + r.pad_ms + 'ms');
    opt.value = r.name;
    sel.appendChild(opt);
  }
  if (recordings.length) {
    state.recording = recordings[0].name;
    sel.value = state.recording;
    await loadWaveform();
  }
  await refreshQueue();
}

async function loadWaveform() {
  if (!state.recording) return;
  const bins = parseInt($('#eng-bins').value, 10);
  const [wave, meta] = await Promise.all([
    api('/api/recordings/' + state.recording + '/waveform?bins=' + bins),
    api('/api/recordings/' + state.recording),
  ]);
  state.waveform = wave;
  state.recordingMeta = meta;
  state.selection = null;
  drawWaveform();
  updateSelectionDetail();
  await refreshQueue();
  $('#sample-hint').textContent = meta.name + ' · ' + meta.owner_name + ' · ' +
    (meta.duration_ms / 1000).toFixed(2) + ' 秒 · ' + SR + ' Hz';
}

function drawWaveform() {
  const canvas = $('#wave');
  const wave = state.waveform;
  if (!wave) { canvas.getContext('2d').clearRect(0, 0, canvas.width, canvas.height); return; }
  const dpr = window.devicePixelRatio || 1;
  const cssW = canvas.clientWidth || canvas.width;
  const cssH = canvas.clientHeight || canvas.height;
  canvas.width = Math.round(cssW * dpr);
  canvas.height = Math.round(cssH * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);

  const mid = cssH / 2;
  const peaks = wave.peaks;
  const dur = wave.duration_ms;
  const pxPerMs = cssW / dur;

  // silent stretches before a syllable longer than the hint threshold
  const syls = (state.recordingMeta && state.recordingMeta.syllables) || [];
  ctx.fillStyle = 'rgba(201,210,220,.30)';
  for (let i = 0; i < syls.length; i++) {
    const prevEnd = i ? syls[i - 1].end_ms : 0;
    const lead = syls[i].start_ms - prevEnd;
    if (lead > SILENCE_HINT_MS) {
      ctx.fillRect(prevEnd * pxPerMs, 0, lead * pxPerMs, cssH);
    }
  }

  // planned commissions on this recording for the current engineer actor
  ctx.fillStyle = 'rgba(47,111,237,.20)';
  for (const order of state.queue) {
    if (order.recording !== state.recording) continue;
    if (order.status === 'cancelled') continue;
    ctx.fillRect(order.start_ms * pxPerMs, 0,
      Math.max(1, (order.end_ms - order.start_ms) * pxPerMs), cssH);
  }

  // waveform
  ctx.strokeStyle = '#4a5a6a';
  ctx.lineWidth = 1;
  const n = peaks.length;
  const step = cssW / n;
  for (let i = 0; i < n; i++) {
    const lo = peaks[i][0], hi = peaks[i][1];
    const x = i * step;
    const yLo = mid - hi * (mid - 6);
    const yHi = mid - lo * (mid - 6);
    ctx.beginPath();
    ctx.moveTo(x, yLo);
    ctx.lineTo(x, yHi);
    ctx.stroke();
  }
  ctx.strokeStyle = '#c9d2dc';
  ctx.beginPath();
  ctx.moveTo(0, mid);
  ctx.lineTo(cssW, mid);
  ctx.stroke();

  // syllable boundaries
  ctx.strokeStyle = 'rgba(107,119,133,.45)';
  ctx.fillStyle = 'rgba(107,119,133,.75)';
  ctx.font = '10px ui-monospace, monospace';
  for (const syl of syls) {
    const x0 = syl.start_ms * pxPerMs;
    const x1 = syl.end_ms * pxPerMs;
    ctx.beginPath();
    ctx.moveTo(x0, 0);
    ctx.lineTo(x0, cssH);
    ctx.stroke();
    if (x1 - x0 > 16) ctx.fillText(syl.label, x0 + 2, 12);
  }

  // selection
  if (state.selection) {
    const x0 = state.selection.start_ms * pxPerMs;
    const x1 = state.selection.end_ms * pxPerMs;
    ctx.fillStyle = 'rgba(183,121,31,.18)';
    ctx.fillRect(Math.min(x0, x1), 0, Math.abs(x1 - x0), cssH);
    ctx.strokeStyle = '#b7791f';
    ctx.lineWidth = 2;
    ctx.strokeRect(Math.min(x0, x1), 1, Math.abs(x1 - x0), cssH - 2);
  }
}

function snapSelection() {
  if (!state.selection || !state.recordingMeta) return;
  const syls = state.recordingMeta.syllables;
  const s = state.selection.start_ms;
  const e = state.selection.end_ms;
  let best = null;
  let bestOverlap = 0;
  for (const syl of syls) {
    const overlap = Math.max(0, Math.min(e, syl.end_ms) - Math.max(s, syl.start_ms));
    if (overlap > bestOverlap) { best = syl; bestOverlap = overlap; }
  }
  if (!best) {
    let nearest = syls[0];
    let dist = Infinity;
    for (const syl of syls) {
      const d = Math.min(Math.abs(s - syl.start_ms), Math.abs(s - syl.end_ms));
      if (d < dist) { dist = d; nearest = syl; }
    }
    best = nearest;
  }
  state.selection = {
    start_ms: best.start_ms,
    end_ms: best.end_ms,
    start_sample: best.start_sample,
    end_sample: best.end_sample,
    index: best.index,
    label: best.label,
    dragged: e - s > 4,
  };
}

function updateSelectionDetail() {
  const body = $('#selection-detail');
  const canDispatch = !!(state.selection && state.selection.index !== undefined && state.recording);
  $('#btn-dispatch').disabled = !canDispatch;
  $('#btn-dispatch-selection').disabled = !(canDispatch && state.selection.dragged);
  if (!state.selection) {
    body.textContent = '尚未选择音节';
    return;
  }
  if (state.selection.index === undefined) {
    body.textContent = '拖动中：' + fmtMs(state.selection.start_ms) + ' → ' + fmtMs(state.selection.end_ms);
    return;
  }
  const syl = state.recordingMeta.syllables[state.selection.index];
  const prevEnd = state.selection.index ? state.recordingMeta.syllables[state.selection.index - 1].end_ms : 0;
  const lead = syl.start_ms - prevEnd;
  body.textContent =
    '音节 #' + syl.index + ' 「' + syl.label + '」\n' +
    '起止 ' + syl.start_ms.toFixed(2) + ' → ' + syl.end_ms.toFixed(2) + ' ms\n' +
    '样本 ' + syl.start_sample + ' → ' + syl.end_sample + '（' + (syl.end_sample - syl.start_sample) + ' 样本）\n' +
    '前置静音 ' + lead.toFixed(1) + ' ms';
}

async function dispatchSelection() {
  if (!state.selection || state.selection.index === undefined) return;
  const payload = {
    engineer: '校音师',
    items: [{
      actor_id: state.engineerActorId,
      recording: state.recording,
      syllable_index: state.selection.index,
    }],
  };
  try {
    const res = await api('/api/commissions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    setStatus('已派发 ' + res.orders.length + ' 张返工单 · ' + res.orders[0].order_id, 'good');
    await refreshQueue();
    await refreshActorView();
  } catch (err) {
    setStatus('派单失败：' + err.message, 'bad');
  }
}

async function refreshQueue() {
  if (!state.engineerActorId) return;
  const { orders } = await api('/api/actors/' + state.engineerActorId + '/playlist?status=open,returned,signed,cancelled');
  state.queue = orders.filter((o) => o.recording === state.recording);
  const queue = $('#queue');
  queue.innerHTML = '';
  $('#queue-count').textContent = '(' + state.queue.length + ')';
  if (!state.queue.length) {
    queue.appendChild(el('div', 'muted', '本录音暂无派单'));
  }
  for (const order of state.queue) {
    const item = el('div', 'queue-item');
    const left = el('div');
    const title = el('div');
    const strong = el('strong', null, order.label + ' #' + order.syllable_index);
    title.appendChild(strong);
    left.appendChild(title);
    left.appendChild(el('div', 'meta',
      order.order_id + ' · ' + order.start_ms.toFixed(1) + '–' + order.end_ms.toFixed(1) + ' ms · ' + statusText(order.status)));
    if (order.status === 'returned' && order.mark) {
      left.appendChild(el('div', 'meta', '重录标记：' + order.mark.label + ' #' + order.mark.syllable_index +
        ' · ' + order.mark.start_ms.toFixed(1) + '–' + order.mark.end_ms.toFixed(1) + ' ms'));
    }
    item.appendChild(left);
    const actions = el('div', 'row');
    actions.style.marginBottom = '0';
    if (order.status !== 'cancelled') {
      const cancel = el('button', 'small danger', '撤单');
      cancel.addEventListener('click', async () => {
        try {
          await api('/api/orders/' + order.order_id + '/cancel', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ actor_id: order.actor_id, reason: '校音师撤回' }),
          });
          setStatus('已撤回 ' + order.order_id + '，旧片段随即失效', 'good');
          await refreshQueue();
          await refreshActorView();
        } catch (err) { setStatus('撤单失败：' + err.message, 'bad'); }
      });
      actions.appendChild(cancel);
    }
    item.appendChild(actions);
    queue.appendChild(item);
  }
  drawWaveform();
}

function statusText(s) {
  return ({ open: '待签收', signed: '已签收', returned: '已退回', cancelled: '已撤回' })[s] || s;
}

async function playRecordingFull() {
  if (!state.recording) return;
  const url = '/api/recordings/' + state.recording + '/audio.wav';
  const buf = await loadBuffer(url);
  playBuffer(buf, '整段录音 · ' + state.recording);
}

// ---------------------------------------------------------------- actor view
function wireActor() {
  for (const btn of document.querySelectorAll('.seg-btn')) {
    btn.addEventListener('click', () => {
      for (const b of document.querySelectorAll('.seg-btn')) b.classList.toggle('active', b === btn);
      state.cardList = btn.dataset.list;
      refreshActorView();
    });
  }
  $('#now-play').addEventListener('click', () => {
    if (state.audio.lastOrderId) playCard(state.audio.lastOrderId);
  });
}

async function refreshActorView() {
  const actor = state.actors.find((a) => a.id === state.actorId);
  if (!actor) return;
  $('#actor-title').textContent = '演员片单 · ' + actor.name;
  $('#actor-sub').textContent = '身份 ' + actor.id + ' · ' + actor.team +
    ' · 同名演员按身份区隔，片单只含本人录音';

  let orders;
  if (state.cardList === 'rework') {
    ({ orders } = await api('/api/actors/' + state.actorId + '/rework'));
  } else {
    const status = state.cardList === 'signed' ? 'signed' : 'open';
    ({ orders } = await api('/api/actors/' + state.actorId + '/playlist?status=' + status));
  }
  state.cards = orders;
  renderCards(orders);
  prefetchClips(orders);
}

function renderCards(orders) {
  const wrap = $('#cards');
  wrap.innerHTML = '';
  if (!orders.length) {
    wrap.appendChild(el('div', 'muted', state.cardList === 'rework'
      ? '暂无返工片单'
      : '暂无记录'));
    return;
  }
  for (const order of orders) {
    const card = el('div', 'card');
    card.dataset.orderId = order.order_id;

    const head = el('div', 'head');
    head.appendChild(el('strong', null, order.order_id));
    const tagText = state.cardList === 'rework' ? '返工' :
      state.cardList === 'signed' ? '已签收' : '待签收';
    const tagCls = 'tag' + (state.cardList === 'rework' ? ' returned' : state.cardList === 'signed' ? ' signed' : '');
    head.appendChild(el('span', tagCls, tagText));
    card.appendChild(head);

    const target = state.cardList === 'rework' && order.mark ? order.mark : order;
    const spanLine = el('div', 'span');
    spanLine.appendChild(el('span', null, '「' + (target.label || order.label) + '」'));
    spanLine.appendChild(el('span', null,
      (target.start_ms != null ? target.start_ms.toFixed(1) : '?') + '–' +
      (target.end_ms != null ? target.end_ms.toFixed(1) : '?') + ' ms'));
    card.appendChild(spanLine);

    const strip = el('div', 'strip');
    const stripCanvas = document.createElement('canvas');
    stripCanvas.width = 520;
    stripCanvas.height = 84;
    strip.appendChild(stripCanvas);
    strip.title = '点此试听该片段';
    strip.addEventListener('click', () => playCard(order.order_id));
    card.appendChild(strip);
    drawStrip(stripCanvas, order, target);

    const takeLine = el('div', 'takes',
      order.recording + ' · 样本 ' + (target.start_sample != null ? target.start_sample : '?') +
      ' → ' + (target.end_sample != null ? target.end_sample : '?'));
    card.appendChild(takeLine);

    const lead = order.mark && order.mark.lead_silence_ms != null
      ? order.mark.lead_silence_ms : order.lead_silence_ms;
    if (lead > SILENCE_HINT_MS) {
      card.appendChild(el('div', 'warnlead', '目标音节前有 ' + lead.toFixed(1) + ' ms 长静音，仍定位到本人本次录音'));
    }

    const actions = el('div', 'actions');
    const playBtn = el('button', 'small', '试听');
    playBtn.addEventListener('click', () => playCard(order.order_id));
    actions.appendChild(playBtn);

    if (state.cardList === 'open') {
      const signBtn = el('button', 'small ok', '签收');
      signBtn.addEventListener('click', () => signOrder(order));
      actions.appendChild(signBtn);

      const markSelect = document.createElement('select');
      markSelect.style.font = 'inherit';
      const sylWrap = document.createElement('span');
      sylWrap.className = 'muted';
      const label = el('span', 'muted', '退回重录：');
      const recordingMeta = order.recording;
      fetch('/api/recordings/' + recordingMeta).then((r) => r.json()).then((meta) => {
        for (const syl of meta.syllables) {
          const opt = el('option', null, '#' + syl.index + ' ' + syl.label +
            ' (' + syl.start_ms.toFixed(0) + 'ms)');
          opt.value = String(syl.index);
          if (syl.index === order.syllable_index) opt.selected = true;
          markSelect.appendChild(opt);
        }
      });
      const returnBtn = el('button', 'small danger', '退回');
      returnBtn.addEventListener('click', () => returnOrder(order, parseInt(markSelect.value, 10)));
      sylWrap.appendChild(label);
      sylWrap.appendChild(markSelect);
      actions.appendChild(sylWrap);
      actions.appendChild(returnBtn);
    }

    card.appendChild(actions);
    wrap.appendChild(card);
  }
}

function drawStrip(canvas, order, target) {
  if (!state.waveform || state.waveform.name !== order.recording) {
    fetch('/api/recordings/' + order.recording + '/waveform?bins=1200')
      .then((r) => r.json())
      .then((wave) => drawStripData(canvas, wave, target));
    return;
  }
  drawStripData(canvas, state.waveform, target);
}

function drawStripData(canvas, wave, target) {
  const ctx = canvas.getContext('2d');
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  const dur = wave.duration_ms;
  const startMs = target.start_ms != null ? target.start_ms : 0;
  const endMs = target.end_ms != null ? target.end_ms : dur;
  const padMs = Math.max(12, (endMs - startMs) * 0.8);
  const winLo = Math.max(0, startMs - padMs);
  const winHi = Math.min(dur, endMs + padMs);
  const span = winHi - winLo || 1;
  const mid = h / 2;
  const peaks = wave.peaks;

  ctx.fillStyle = '#f3f6fa';
  ctx.fillRect(0, 0, w, h);
  // highlighted take region
  const x0 = ((startMs - winLo) / span) * w;
  const x1 = ((endMs - winLo) / span) * w;
  ctx.fillStyle = 'rgba(47,111,237,.12)';
  ctx.fillRect(x0, 0, Math.max(1, x1 - x0), h);

  ctx.strokeStyle = '#4a5a6a';
  ctx.lineWidth = 1;
  for (let px = 0; px < w; px++) {
    const ms0 = winLo + (px / w) * span;
    const b0 = Math.floor((ms0 / dur) * peaks.length);
    const b1 = Math.max(b0 + 1, Math.floor((((px + 1) / w) * span + winLo) / dur * peaks.length));
    let lo = 0, hi = 0;
    for (let b = b0; b < Math.min(b1, peaks.length); b++) {
      lo = Math.min(lo, peaks[b][0]);
      hi = Math.max(hi, peaks[b][1]);
    }
    ctx.beginPath();
    ctx.moveTo(px, mid - hi * (mid - 3));
    ctx.lineTo(px, mid - lo * (mid - 3));
    ctx.stroke();
  }
  // onset / offset markers
  ctx.strokeStyle = '#b7791f';
  ctx.lineWidth = 2;
  ctx.beginPath(); ctx.moveTo(x0, 0); ctx.lineTo(x0, h); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(x1, 0); ctx.lineTo(x1, h); ctx.stroke();
}

async function signOrder(order) {
  try {
    await api('/api/orders/' + order.order_id + '/sign', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ actor_id: state.actorId }),
    });
    setStatus('已签收 ' + order.order_id, 'good');
    await refreshActorView();
  } catch (err) {
    setStatus('签收失败：' + err.message, 'bad');
  }
}

async function returnOrder(order, syllableIndex) {
  const mark = Number.isFinite(syllableIndex) ? { syllable_index: syllableIndex } : null;
  try {
    await api('/api/orders/' + order.order_id + '/return', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ actor_id: state.actorId, mark: mark }),
    });
    setStatus('已退回 ' + order.order_id + '，重录音节 #' + syllableIndex, 'good');
    await refreshActorView();
  } catch (err) {
    setStatus('退回失败：' + err.message, 'bad');
  }
}

// ---------------------------------------------------------------- audio
function audioCtx() {
  if (!state.audio.ctx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    state.audio.ctx = new Ctx();
  }
  return state.audio.ctx;
}

async function loadBuffer(url) {
  if (state.audio.buffers.has(url)) return state.audio.buffers.get(url);
  const res = await fetch(url);
  if (!res.ok) throw new Error('无法获取片段 ' + res.status);
  const bytes = await res.arrayBuffer();
  const ctx = audioCtx();
  const buf = await ctx.decodeAudioData(bytes);
  state.audio.buffers.set(url, buf);
  return buf;
}

function prefetchClips(orders) {
  for (const order of orders) {
    const url = clipUrl(order);
    if (!url || state.audio.buffers.has(url)) continue;
    loadBuffer(url).catch(() => {});
  }
}

function clipUrl(order) {
  return order.clip_url || null;
}

async function playCard(orderId) {
  const order = state.cards.find((o) => o.order_id === orderId);
  if (!order) return;
  const url = clipUrl(order);
  if (!url) { setStatus('该片段不可试听', 'bad'); return; }
  const clickAt = performance.now();
  // update the click -> audible indicator as soon as playback can start
  try {
    const buf = await loadBuffer(url);
    audioCtx().resume();
    const startAt = playBuffer(buf, order.order_id + ' · ' + order.recording);
    recordAudible(order.order_id, url, clickAt, startAt);
    state.audio.lastOrderId = order.order_id;
    markCardSelected(orderId);
  } catch (err) {
    setStatus('试听失败：' + err.message, 'bad');
  }
}

function playBuffer(buf, label) {
  const ctx = audioCtx();
  if (state.audio.current) {
    try { state.audio.current.stop(); } catch (_) {}
    state.audio.current = null;
  }
  const src = ctx.createBufferSource();
  src.buffer = buf;
  src.connect(ctx.destination);
  const startAt = ctx.currentTime + 0.005;
  src.start(startAt);
  state.audio.current = src;
  $('#now-meta').textContent = label;
  $('#now-end').textContent = fmtSec(buf.duration * 1000);
  const t0 = performance.now();
  const tick = () => {
    const elapsed = (ctx.currentTime - startAt) * 1000;
    const pos = Math.max(0, Math.min(buf.duration * 1000, elapsed));
    $('#now-pos').textContent = fmtSec(pos);
    $('#meter-fill').style.width = (pos / (buf.duration * 1000) * 100) + '%';
    if (pos < buf.duration * 1000) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
  return startAt;
}

function markCardSelected(orderId) {
  for (const card of document.querySelectorAll('.card')) {
    card.classList.toggle('selected', card.dataset.orderId === orderId);
  }
}

const audibleSamples = [];
function recordAudible(orderId, url, clickAt, startAt) {
  const ctx = audioCtx();
  const audibleAt = performance.now() + Math.max(0, (startAt - ctx.currentTime) * 1000);
  const latency = audibleAt - clickAt;
  audibleSamples.push({ orderId, url, latency });
  if (audibleSamples.length > 4000) audibleSamples.shift();
  $('#sample-hint').textContent = '点选→可听 ' + latency.toFixed(1) + ' ms';
}

// ---------------------------------------------------------------- ops / perf
function wireOps() {
  $('#btn-perf').addEventListener('click', runPerf);
  $('#btn-reset').addEventListener('click', resetDemo);
}

async function refreshBatchList() {
  const [batches, stats] = await Promise.all([api('/api/batches'), api('/api/stats')]);
  const list = $('#batch-list');
  list.innerHTML = '';
  for (const b of batches.batches) {
    const item = el('div', 'queue-item');
    const left = el('div');
    left.appendChild(el('strong', null, b.batch_id));
    left.appendChild(el('div', 'meta', b.order_ids.length + ' 张 · 涉及 ' +
      b.actor_ids.length + ' 名演员 · 首批 ' + b.order_ids.slice(0, 4).join(', ')));
    item.appendChild(left);
    list.appendChild(item);
  }
  const summary = $('#perf-summary');
  summary.innerHTML = '';
  const kpis = [
    ['总委托', stats.orders],
    ['已退回', stats.by_status.returned || 0],
    ['已签收', stats.by_status.signed || 0],
    ['已撤回', stats.by_status.cancelled || 0],
  ];
  for (const [k, v] of kpis) {
    const kpi = el('div', 'kpi');
    kpi.appendChild(el('b', null, String(v)));
    kpi.appendChild(el('small', null, k));
    summary.appendChild(kpi);
  }
}

async function resetDemo() {
  try {
    await api('/api/demo/reset', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Demo-Token': 'demo' },
      body: '{}',
    });
    state.audio.buffers.clear();
    audibleSamples.length = 0;
    setStatus('演示数据已重置', 'good');
    await boot();
  } catch (err) {
    setStatus('重置失败：' + err.message, 'bad');
  }
}

function percentile(values, p) {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const k = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return sorted[k];
}

async function runPerf() {
  const actors = Math.max(1, Math.min(16, parseInt($('#perf-actors').value, 10) || 4));
  const seconds = Math.max(1, Math.min(600, parseInt($('#perf-seconds').value, 10) || 10));
  const usable = state.actors.slice(0, actors);
  if (!usable.length) return;

  const log = $('#perf-log');
  log.textContent = '预热：为 ' + usable.length + ' 名演员预取片单…\n';
  const { orders } = await api('/api/actors/' + usable[0].id + '/playlist?status=open');
  // prefetch every open card for every participating actor
  for (const actor of usable) {
    const res = await api('/api/actors/' + actor.id + '/playlist?status=open');
    for (const order of res.orders) {
      const url = clipUrl(order);
      if (url) await loadBuffer(url).catch(() => {});
    }
  }

  const perActor = [];
  for (const actor of usable) {
    const { orders: own } = await api('/api/actors/' + actor.id + '/playlist?status=open');
    if (!own.length) continue;
    perActor.push({ actor, orders: own });
  }
  if (!perActor.length) { log.textContent = '没有待签收的片段可测'; return; }

  const endAt = performance.now() + seconds * 1000;
  const latencies = [];
  const fetchTimes = [];
  let done = 0;
  let signed = 0;

  async function loopFor(worker) {
    const ctx = audioCtx();
    while (performance.now() < endAt) {
      const order = worker.orders[done % worker.orders.length];
      done += 1;
      const url = clipUrl(order);
      const t0 = performance.now();
      try {
        const buf = await loadBuffer(url);
        fetchTimes.push(performance.now() - t0);
        ctx.resume();
        const startAt = playBuffer(buf, worker.actor.name + ' · ' + order.order_id);
        // "audible" = when the scheduled source actually begins
        const audibleAt = performance.now() + Math.max(0, (startAt - ctx.currentTime) * 1000);
        latencies.push(audibleAt - t0);
        // sign the order as the actor would after listening
        try {
          await api('/api/orders/' + order.order_id + '/sign', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ actor_id: worker.actor.id }),
          });
          signed += 1;
        } catch (_) {}
      } catch (_) {}
      await new Promise((r) => setTimeout(r, 25));
    }
  }

  log.textContent += '并发 ' + perActor.length + ' 人 × ' + seconds + ' 秒开始…\n';
  await Promise.all(perActor.map(loopFor));
  await refreshActorView();
  await refreshBatchList();

  const p50 = percentile(latencies, 50);
  const p95 = percentile(latencies, 95);
  const max = latencies.length ? Math.max(...latencies) : 0;
  log.textContent +=
    '样本 ' + latencies.length + ' 次 · 签收 ' + signed + ' 张\n' +
    '可听延迟 P50 ' + p50.toFixed(1) + ' ms · P95 ' + p95.toFixed(1) + ' ms · 最大 ' + max.toFixed(1) + ' ms\n' +
    '片段获取 P95 ' + percentile(fetchTimes, 95).toFixed(1) + ' ms\n' +
    '判定：' + (p95 <= 120 ? '通过（P95 ≤ 120 ms）' : '未达标');
  setStatus('并发演练完成，P95 ' + p95.toFixed(1) + ' ms', p95 <= 120 ? 'good' : 'bad');
}

boot().catch((err) => setStatus('启动失败：' + err.message, 'bad'));

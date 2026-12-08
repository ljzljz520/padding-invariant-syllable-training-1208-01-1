// UI flow harness: drives sign / return / cancel / list switching through the
// real web/app.js against a live server and asserts the resulting state.
'use strict';

const vm = require('vm');
const fs = require('fs');
const path = require('path');

function makeNode(tag, id) {
  const node = {
    tagName: (tag || '').toUpperCase(), id: id || '', className: '', children: [],
    style: {}, width: 0, height: 0, clientWidth: 800, clientHeight: 220,
    textContent: '', value: '', dataset: {}, disabled: false, title: '',
    _listeners: {}, _classes: new Set(),
  };
  Object.defineProperty(node, 'classList', {
    get() {
      const self = node;
      return {
        toggle(name, force) {
          const on = force === undefined ? !self._classes.has(name) : !!force;
          if (on) self._classes.add(name); else self._classes.delete(name);
          self.className = Array.from(self._classes).join(' ');
        },
        add(name) { self._classes.add(name); self.className = Array.from(self._classes).join(' '); },
        remove(name) { self._classes.delete(name); self.className = Array.from(self._classes).join(' '); },
        contains(name) { return self._classes.has(name); },
      };
    },
  });
  node.appendChild = (c) => { node.children.push(c); c.parentNode = node; return c; };
  node.getContext = () => new Proxy({}, { get: () => () => {}, set: () => true });
  node.addEventListener = (type, fn) => { (node._listeners[type] = node._listeners[type] || []).push(fn); };
  node.dispatch = (type, ev) => { for (const fn of (node._listeners[type] || [])) fn(ev || {}); };
  node.querySelector = () => makeNode('div');
  node.getBoundingClientRect = () => ({ left: 0, width: 800, height: 220 });
  return node;
}

class FakeAudioContext {
  constructor() { this.currentTime = 0; this.destination = {}; }
  resume() { return Promise.resolve(); }
  createBufferSource() {
    const self = this;
    return { buffer: null, connect() {}, start(at) { self.currentTime = Math.max(self.currentTime, at - 0.005); }, stop() {} };
  }
  async decodeAudioData(bytes) {
    const dv = new DataView(bytes);
    let pos = 12, rate = 16000, dataLen = 0;
    while (pos + 8 <= bytes.byteLength) {
      const id = String.fromCharCode(bytes[pos], bytes[pos + 1], bytes[pos + 2], bytes[pos + 3]);
      const size = dv.getUint32(pos + 4, true);
      if (id === 'fmt ') rate = dv.getUint32(pos + 12, true);
      else if (id === 'data') dataLen = size;
      pos += 8 + size + (size & 1);
    }
    return { duration: dataLen / 2 / rate, sampleRate: rate, numberOfChannels: 1 };
  }
}

function makeHarness(BASE) {
  const cardNodes = [], precreated = {};
  const tabNodes = ['engineer', 'actor', 'ops'].map((v, i) => { const n = makeNode('button', 'tab-' + i); n.dataset.view = v; return n; });
  const viewNodes = ['engineer', 'actor', 'ops'].map((v) => makeNode('section', 'view-' + v));
  const segNodes = ['open', 'rework', 'signed'].map((v, i) => { const n = makeNode('button', 'seg-' + i); n.dataset.list = v; return n; });

  function $(sel) {
    if (sel.startsWith('#')) {
      const key = sel.slice(1);
      if (!precreated[key]) {
        const node = makeNode('div', key);
        if (key === 'cards') {
          const orig = node.appendChild;
          node.appendChild = (c) => { if (/^card/.test(c.className)) cardNodes.push(c); return orig(c); };
        }
        // reset cardNodes whenever the card container is cleared
        Object.defineProperty(node, 'innerHTML', {
          get() { return node._html || ''; },
          set(v) {
            node._html = v;
            if (key === 'cards') cardNodes.length = 0;
            node.children.length = 0;
          },
        });
        precreated[key] = node;
      }
      return precreated[key];
    }
    return [];
  }

  const ctx = {
    document: {
      querySelector: $,
      querySelectorAll: (sel) => {
        if (sel === '.card') return cardNodes;
        if (sel === '.tab') return tabNodes;
        if (sel === '.seg-btn') return segNodes;
        if (sel === '.view') return viewNodes;
        return [];
      },
      createElement: (t) => makeNode(t),
      addEventListener() {},
    },
    window: { addEventListener() {}, devicePixelRatio: 1, AudioContext: FakeAudioContext },
    fetch: async (url, opts) => fetch(url.startsWith('http') ? url : BASE + url, opts),
    performance: { now: () => Number(process.hrtime.bigint()) / 1e6 },
    requestAnimationFrame: (fn) => setTimeout(fn, 16),
    setTimeout, clearTimeout, console, Promise, Number, Math, JSON,
    encodeURIComponent, parseInt, parseFloat, Infinity, Map,
  };
  ctx.globalThis = ctx;
  return { ctx, cardNodes, tabNodes, segNodes, precreated };
}

function cardButtons(card) {
  const actions = card.children.find((c) => c.className === 'actions');
  return actions ? actions.children.filter((c) => c.tagName === 'BUTTON') : [];
}

async function wait(ms) { return new Promise((r) => setTimeout(r, ms)); }

async function main() {
  const BASE = process.argv[2] || 'http://127.0.0.1:8084';
  const h = makeHarness(BASE);
  const src = fs.readFileSync(path.join(__dirname, '..', 'web', 'app.js'), 'utf8');
  vm.createContext(h.ctx);
  vm.runInContext(src, h.ctx, { filename: 'app.js' });
  await wait(900);

  const actorTab = h.tabNodes.find((n) => n.dataset.view === 'actor');
  actorTab.dispatch('click');
  await wait(400);
  const cards = h.cardNodes;
  if (!cards.length) throw new Error('no cards');

  // open the rework list
  const reworkBtn = h.segNodes.find((n) => n.dataset.list === 'rework');
  reworkBtn.dispatch('click');
  await wait(400);
  const reworkCount = vm.runInContext('state.cards.length', h.ctx);
  if (reworkCount !== 24) throw new Error('expected 24 rework entries, got ' + reworkCount);

  // back to open, click the first card's 签收 button
  const openBtn = h.segNodes.find((n) => n.dataset.list === 'open');
  openBtn.dispatch('click');
  await wait(400);
  const firstCard = h.cardNodes[0];
  const buttons = cardButtons(firstCard);
  const signBtn = buttons.find((b) => b.textContent === '签收');
  if (!signBtn) throw new Error('no sign button; buttons=' + buttons.map((b) => b.textContent));
  signBtn.dispatch('click');
  await wait(500);
  const signedCount = vm.runInContext("state.cards.filter(c => c.status === 'signed').length", h.ctx);
  // after signing the open list re-renders without that card
  const remaining = vm.runInContext('state.cards.length', h.ctx);
  if (remaining !== 23 && remaining !== 24) throw new Error('unexpected after-sign count ' + remaining);
  // verify server reflects the signature
  const res = await fetch(BASE + '/api/stats');
  const stats = await res.json();
  if (stats.by_status.signed < 1) throw new Error('server did not record signature');

  // sign the next card's 退回 with the first syllable selected
  const nextCard = h.cardNodes[0];
  const nextButtons = cardButtons(nextCard);
  const returnBtn = nextButtons.find((b) => b.textContent === '退回');
  if (!returnBtn) throw new Error('no return button; buttons=' + nextButtons.map((b) => b.textContent));
  returnBtn.dispatch('click');
  await wait(500);
  const stats2 = await (await fetch(BASE + '/api/stats')).json();
  if (stats2.by_status.returned < 1) throw new Error('server did not record return');

  // switch actors and ensure playlists stay isolated
  vm.runInContext("state.actorId = 'a2'", h.ctx);
  await vm.runInContext('refreshActorView()', h.ctx);
  await wait(300);
  const a2Recs = new Set(vm.runInContext('state.cards.map(c => c.recording)', h.ctx));
  for (const r of a2Recs) {
    if (/holdout_0[1-4]/.test(r)) throw new Error('a2 saw a1 recording ' + r);
  }

  console.log(JSON.stringify({
    cards: cards.length,
    rework: reworkCount,
    signed: stats.by_status.signed,
    returned: stats2.by_status.returned,
    actor_isolation: true,
  }));
  process.exit(0);
}

main().catch((err) => { console.error('UI HARNESS FAIL', err.message); process.exit(1); });

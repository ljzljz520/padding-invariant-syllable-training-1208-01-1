// Integration harness: loads the real web/app.js into a stubbed DOM/audio
// environment and drives the actor playlist against a live workbench server.
// Reports click-to-audible latency and verifies a clip starts playing.
'use strict';

const vm = require('vm');
const fs = require('fs');
const path = require('path');

function makeNode(tag, id) {
  const node = {
    tagName: (tag || '').toUpperCase(),
    id: id || '',
    className: '',
    children: [],
    style: {},
    width: 0,
    height: 0,
    clientWidth: 800,
    clientHeight: 220,
    textContent: '',
    value: '',
    dataset: {},
    disabled: false,
    title: '',
    _listeners: {},
    _classes: new Set(),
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
  node.addEventListener = (type, fn) => {
    (node._listeners[type] = node._listeners[type] || []).push(fn);
  };
  node.dispatch = (type, ev) => {
    for (const fn of (node._listeners[type] || [])) fn(ev || {});
  };
  node.querySelector = () => makeNode('div');
  node.getBoundingClientRect = () => ({ left: 0, width: 800, height: 220 });
  return node;
}

class FakeAudioContext {
  constructor() {
    this.currentTime = 0;
    this.destination = {};
    this._stopped = false;
  }
  resume() { return Promise.resolve(); }
  createBufferSource() {
    const self = this;
    return {
      buffer: null,
      onended: null,
      connect() {},
      start(at) { self.currentTime = Math.max(self.currentTime, at - 0.005); },
      stop() { self._stopped = true; },
    };
  }
  async decodeAudioData(bytes) {
    // Read WAV duration from the header; no real decoding needed.
    const dv = new DataView(bytes);
    let pos = 12;
    let rate = 16000;
    let dataLen = 0;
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
  const cardNodes = [];
  const precreated = {};
  const tabNodes = ['engineer', 'actor', 'ops'].map((v, i) => {
    const n = makeNode('button', 'tab-' + i);
    n.dataset.view = v;
    return n;
  });
  const viewNodes = ['engineer', 'actor', 'ops'].map((v) =>
    makeNode('section', 'view-' + v));
  const segNodes = ['open', 'rework', 'signed'].map((v, i) => {
    const n = makeNode('button', 'seg-' + i);
    n.dataset.list = v;
    return n;
  });

  function $(sel) {
    if (sel.startsWith('#')) {
      const key = sel.slice(1);
      if (!precreated[key]) {
        const node = makeNode('div', key);
        if (key === 'cards') {
          const orig = node.appendChild;
          node.appendChild = (c) => {
            if (/^card/.test(c.className)) cardNodes.push(c);
            return orig(c);
          };
          node.innerHTML = '';
        }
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
    window: {
      addEventListener() {},
      devicePixelRatio: 1,
      AudioContext: FakeAudioContext,
    },
    fetch: async (url, opts) => fetch(url.startsWith('http') ? url : BASE + url, opts),
    performance: { now: () => Number(process.hrtime.bigint()) / 1e6 },
    // one-shot timer: the playback progress loop never re-arms, so the
    // harness cannot be kept alive by virtual-clock animation frames
    requestAnimationFrame: (fn) => setTimeout(fn, 16),
    setTimeout, clearTimeout, console, Promise, Number, Math, JSON,
    encodeURIComponent, parseInt, parseFloat, Infinity, Map,
  };
  ctx.globalThis = ctx;
  return { ctx, cardNodes, tabNodes, segNodes, precreated };
}

async function main() {
  const BASE = process.argv[2] || 'http://127.0.0.1:8080';
  const h = makeHarness(BASE);
  const src = fs.readFileSync(path.join(__dirname, '..', 'web', 'app.js'), 'utf8');
  vm.createContext(h.ctx);
  vm.runInContext(src, h.ctx, { filename: 'app.js' });

  await new Promise((r) => setTimeout(r, 900));
  const st = vm.runInContext('state', h.ctx);
  if (!st.actors.length) throw new Error('app did not boot');

  const actorTab = h.tabNodes.find((n) => n.dataset.view === 'actor');
  actorTab.dispatch('click');
  await new Promise((r) => setTimeout(r, 500));
  const cards = h.cardNodes;
  if (!cards.length) throw new Error('no cards rendered');

  const card = cards[0];
  const strip = card.children.find((c) => c.className === 'strip');
  if (!strip) throw new Error('card has no waveform strip');

  strip.dispatch('click');
  await new Promise((r) => setTimeout(r, 700));
  const samples = vm.runInContext('audibleSamples', h.ctx);
  if (!samples.length) throw new Error('click did not produce an audible sample');
  const playing = vm.runInContext('state.audio.current', h.ctx);
  if (!playing) throw new Error('no active buffer source');

  const latency = samples[samples.length - 1].latency;
  const result = {
    cards: cards.length,
    actors: st.actors.length,
    click_to_audible_ms: Number(latency.toFixed(2)),
    playing: true,
  };
  console.log(JSON.stringify(result));
  process.exit(latency <= 120 ? 0 : 2);
}

main().catch((err) => {
  console.error('HARNESS FAIL', err.message);
  process.exit(1);
});

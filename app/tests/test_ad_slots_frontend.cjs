// Run with: node --test app/tests/test_ad_slots_frontend.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../../static/js/ad-slots.js"), "utf8");

class SandboxTokens extends Set {
  add(...tokens) {
    for (const token of tokens) super.add(token);
    return this;
  }
}

function browser({ gate = false, blocked = false, card = false, native = false } = {}) {
  const frames = [];
  const listeners = new Map();
  const observers = [];
  let resizeCallback;
  let gateCallback;
  const ageGate = { isConnected: gate, parentNode: {} };
  const creative = {
    dataset: { adWidth: "300", adHeight: "250", adUrl: "https://ads.example/creative", adTitle: "Publicidad" },
    box: { width: 300, height: 250 },
    get clientWidth() { return this.box.width; },
    get clientHeight() { return this.box.height; },
    offsetWidth: 300,
    offsetHeight: 250,
    style: { setProperty(name, value) { this[name] = value; } },
    hasAttribute(name) { return native && name === "data-ad-native"; },
    getBoundingClientRect() { return this.box; },
    querySelector() { return frames[0] || null; },
    append(frame) { frames.push(frame); },
  };
  const media = { querySelector() { return creative; } };

  class IntersectionObserver {
    constructor(callback, options) {
      this.callback = callback;
      this.options = options;
      this.disconnected = false;
      this.targets = new Set();
      observers.push(this);
    }
    observe(target) { this.targets.add(target); }
    unobserve(target) { this.targets.delete(target); }
    disconnect() { this.disconnected = true; this.targets.clear(); }
  }

  const document = {
    documentElement: { dataset: { accessBlocked: String(blocked) } },
    querySelectorAll(selector) {
      return selector === ".ad-slot__media" ? (card ? [media] : []) : [creative];
    },
    getElementById() { return gate ? ageGate : null; },
    addEventListener(name, callback) { listeners.set(name, callback); },
    createElement(tag) {
      assert.equal(tag, "iframe");
      return { sandbox: new SandboxTokens() };
    },
  };
  runInNewContext(source, {
    document,
    window: { IntersectionObserver },
    IntersectionObserver,
    ResizeObserver: class {
      constructor(callback) { resizeCallback = callback; }
      observe() {}
    },
    MutationObserver: class {
      constructor(callback) { gateCallback = callback; }
      observe() {}
      disconnect() {}
    },
  });

  return {
    frames, observers, creative,
    resizeCard(width, height) { resizeCallback([{ target: media, contentRect: { width, height } }]); },
    intersect(isIntersecting = true) {
      const observer = observers[0];
      if (observer?.targets.has(creative)) {
        observer.callback([{ target: creative, isIntersecting }]);
      }
    },
    acceptAge() { ageGate.isConnected = false; gateCallback(); },
    blockAccess() { listeners.get("soplax:access-blocked")(); },
  };
}

test("provider frame has a real origin and sends only the publisher origin cross-site", () => {
  const page = browser();
  page.intersect();
  const frame = page.frames[0];
  assert.equal(frame.src, "https://ads.example/creative");
  assert.equal(frame.title, "Publicidad");
  assert.equal(frame.width, "300");
  assert.equal(frame.height, "250");
  assert.equal(frame.scrolling, "no");
  assert.equal(frame.marginWidth, "0");
  assert.equal(frame.marginHeight, "0");
  assert.equal(frame.referrerPolicy, "strict-origin-when-cross-origin");
  assert.deepEqual([...frame.sandbox], ["allow-scripts", "allow-popups", "allow-same-origin"]);
  assert.equal(frame.sandbox.has("allow-top-navigation"), false);
});

test("waits for age confirmation and proximity without a timer or repeated load", () => {
  const page = browser({ gate: true });
  assert.equal(page.observers.length, 0);
  assert.equal(page.frames.length, 0);
  page.acceptAge();
  page.intersect(false);
  assert.equal(page.frames.length, 0);
  page.intersect();
  page.intersect();
  assert.equal(page.frames.length, 1);
});

test("hidden and undersized creatives do not load", () => {
  const page = browser();
  page.creative.box = { width: 0, height: 0 };
  page.intersect();
  page.creative.box = { width: 299, height: 250 };
  page.intersect();
  assert.equal(page.frames.length, 0);
  page.creative.box = { width: 300, height: 250 };
  page.intersect();
  assert.equal(page.frames.length, 1);
});

test("a video card fits the entire banner and loads at its original iframe size", () => {
  const page = browser({ card: true });
  page.resizeCard(288, 162);
  assert.equal(page.creative.style["--ad-scale"], 162 / 250);
  page.creative.getBoundingClientRect = () => ({ width: 194.4, height: 162 });
  page.intersect();
  assert.equal(page.frames.length, 1);
  assert.equal(page.frames[0].width, "300");
  assert.equal(page.frames[0].height, "250");
  page.resizeCard(392, 220.5);
  assert.equal(page.creative.style["--ad-scale"], 220.5 / 250);
  assert.equal(page.frames.length, 1);
});

test("native cards use the available width and reserve space for the widget text", () => {
  const page = browser({ card: true, native: true });
  page.creative.dataset.adWidth = "0";
  page.creative.dataset.adHeight = "0";
  page.resizeCard(289, 0);
  assert.equal(page.creative.style["--native-height"], "238.5625px");
  assert.equal(page.creative.style["--ad-scale"], undefined);
  page.creative.box = { width: 289, height: 238.5625 };
  page.intersect();
  assert.equal(page.frames[0].width, "289");
  assert.equal(page.frames[0].height, "239");
});

test("an access block prevents loading even after age acceptance", () => {
  const page = browser({ gate: true });
  page.blockAccess();
  page.acceptAge();
  page.intersect();
  assert.equal(page.frames.length, 0);
  assert.equal(page.observers.length, 0);
});

test("an access block disconnects the active observer", () => {
  const page = browser();
  page.blockAccess();
  page.intersect();
  assert.equal(page.observers[0].disconnected, true);
  assert.equal(page.frames.length, 0);
});

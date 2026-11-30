// Run with: node --test app/test_ad_slots_frontend.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../static/js/ad-slots.js"), "utf8");

class SandboxTokens extends Set {
  add(...tokens) {
    for (const token of tokens) super.add(token);
    return this;
  }
}

function browser({ gate = false, blocked = false } = {}) {
  const frames = [];
  const listeners = new Map();
  const observers = [];
  let gateCallback;
  const ageGate = { isConnected: gate, parentNode: {} };
  const creative = {
    dataset: { adWidth: "300", adHeight: "250", adUrl: "https://ads.example/creative" },
    box: { width: 300, height: 250 },
    getBoundingClientRect() { return this.box; },
    querySelector() { return frames[0] || null; },
    append(frame) { frames.push(frame); },
  };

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
    querySelectorAll() { return [creative]; },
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
    MutationObserver: class {
      constructor(callback) { gateCallback = callback; }
      observe() {}
      disconnect() {}
    },
  });

  return {
    frames, observers, creative,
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

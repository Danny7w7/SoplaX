const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");
const test = require("node:test");
const source = readFileSync(join(__dirname, "../../static/js/preroll.js"), "utf8");

function browser({ blocked = false, ageGate = false, last = 0, storageDenied = false, syncBridge = false } = {}) {
  class Element extends EventTarget {
    constructor() { super(); this.dataset = {}; this.hidden = true; this.inert = false; }
    remove() { this.removed = true; }
    focus() { this.focused = true; }
  }
  let now = 2_000_000;
  const stored = new Map(last ? [["soplax:preroll:last-start", String(last)]] : []);
  const timers = new Map();
  const frames = [];
  const status = new Element();
  const play = new Element();
  const controls = new Element();
  controls.querySelector = () => play;
  const overlay = new Element();
  overlay.querySelector = () => status;
  overlay.append = (frame) => frames.push(frame);
  const player = new Element();
  player.dataset.prerollFrame = "/ads/preroll/";
  player.querySelector = (selector) => selector === "[data-preroll]" ? overlay : controls;
  const video = new Element();
  video.closest = () => player;
  video.muted = false;
  video.volume = 0.75;
  video.plays = 0;
  video.unmutedPlays = 0;
  video.pause = () => { video.paused = true; };
  video.play = () => {
    video.plays++;
    if (!video.muted) video.unmutedPlays++;
    video.paused = false;
    video.dispatchEvent(new Event("play"));
    return Promise.resolve();
  };
  const document = new Element();
  document.documentElement = { dataset: { accessBlocked: String(blocked) } };
  document.getElementById = (id) => id === "my-video" ? video : ageGate ? new Element() : null;
  document.createElement = () => {
    const frame = new Element();
    frame.sandbox = new Set();
    frame.messages = [];
    frame.syncStarts = [];
    frame.contentWindow = { postMessage: (message, origin) => frame.messages.push({ message, origin }) };
    if (syncBridge) {
      frame.contentWindow.__soplaxPrerollStart = (options, meta) => {
        frame.syncStarts.push({ options, meta });
      };
    }
    return frame;
  };
  const window = new Element();
  window.setTimeout = (handler) => { const id = timers.size + 1; timers.set(id, handler); return id; };
  window.clearTimeout = (id) => timers.delete(id);
  const localStorage = {
    getItem: (key) => { if (storageDenied) throw new Error("denied"); return stored.get(key) || null; },
    setItem: (key, value) => { if (storageDenied) throw new Error("denied"); stored.set(key, value); },
  };
  runInNewContext(source, { document, window, localStorage, location: { origin: "http://site.example" }, Date: { now: () => now }, Event });
  return {
    video, document, window, overlay, frames, timers, stored, controls,
    advance(milliseconds) { now += milliseconds; },
    request() { return video.dispatchEvent(new Event("soplax:before-play", { cancelable: true })); },
    message(state, overrides = {}) {
      const event = new Event("message");
      Object.assign(event, { source: frames[0]?.contentWindow, origin: "http://site.example", data: { type: `soplax:preroll:${state}` }, ...overrides });
      window.dispatchEvent(event);
    },
    timeout() { [...timers.values()].forEach((handler) => handler()); },
  };
}

test("pre-mounted local shell makes no ad start until playback, and repeated attempts reuse one frame", () => {
  const ui = browser();
  assert.equal(ui.frames.length, 1);
  assert.equal(ui.frames[0].inert, true);
  assert.equal(ui.frames[0].messages.length, 0);
  assert.equal(ui.overlay.hidden, true);
  assert.equal(ui.request(), false);
  ui.request();
  ui.video.play();
  assert.equal(ui.frames.length, 1);
  assert.equal(ui.frames[0].inert, false);
  assert.equal(ui.video.paused, true);
  assert.equal(ui.video.muted, false);
  assert.equal(ui.overlay.hidden, false);
  ui.frames[0].dispatchEvent(new Event("load"));
  assert.equal(ui.frames[0].messages[0].message.volume, 0.75);
  assert.equal(ui.frames[0].messages[0].origin, "http://site.example");
});

test("synchronous bridge unlocks playback on Play tap and immediately plays main video when Skip finishes", () => {
  const ui = browser({ syncBridge: true });
  assert.equal(ui.frames.length, 1);
  assert.equal(ui.frames[0].syncStarts.length, 0);
  assert.equal(ui.request(), false);
  assert.equal(ui.frames[0].syncStarts.length, 1);
  assert.equal(ui.frames[0].syncStarts[0].meta.fromUserGesture, true);
  assert.equal(ui.video.paused, true);
  assert.equal(ui.video.muted, false);

  ui.frames[0].syncStarts[0].options.onDone();
  assert.equal(ui.overlay.hidden, true);
  assert.equal(ui.video.paused, false);
  assert.equal(ui.video.unmutedPlays, 1);
  // The finished ad stays hidden briefly so its skip or complete pixels are not cancelled.
  assert.equal(ui.frames[0].removed, undefined);
  assert.equal(ui.frames[0].inert, true);
  assert.equal(ui.timers.size, 1);
  ui.timeout();
  assert.equal(ui.frames[0].removed, true);
  assert.equal(ui.video.unmutedPlays, 1);
});

test("age and access restrictions prevent loading the ad or content", () => {
  for (const options of [{ blocked: true }, { ageGate: true }]) {
    const ui = browser(options);
    assert.equal(ui.frames.length, 0);
    assert.equal(ui.request(), false);
    assert.equal(ui.frames.length, 0);
    ui.video.play();
    assert.equal(ui.video.paused, true);
  }
});

test("no-fill and timeout resume content without retrying on the same page", () => {
  for (const [finish, fromAd] of [[(ui) => ui.timeout(), false], [(ui) => ui.message("done"), true]]) {
    const ui = browser();
    ui.request();
    finish(ui);
    assert.equal(ui.video.unmutedPlays, 1);
    assert.equal(ui.video.paused, false);
    assert.equal(ui.overlay.hidden, true);
    // A timed-out frame may still start its ad, so only a finished ad is kept for its pixels.
    assert.equal(ui.frames[0].removed, fromAd ? undefined : true);
    assert.equal(ui.timers.size, fromAd ? 1 : 0);
    ui.timeout();
    assert.equal(ui.frames[0].removed, true);
    assert.equal(ui.video.unmutedPlays, 1);
    assert.equal(ui.request(), true);
    assert.equal(ui.frames.length, 1);
  }
});

test("messages from other frames or origins cannot release playback", () => {
  const ui = browser(); ui.request();
  ui.message("started", { origin: "https://attacker.example" });
  ui.message("done", { source: {} });
  assert.equal(ui.video.unmutedPlays, 0);
  assert.equal(ui.timers.size, 1);
  ui.message("started");
  assert.equal(ui.timers.size, 0);
  ui.message("done");
  assert.equal(ui.video.unmutedPlays, 1);
  ui.message("done");
  assert.equal(ui.video.unmutedPlays, 1);
});

test("every video page loads pre-roll without cross-page cooldown", () => {
  const first = browser({ last: 1_999_000 });
  assert.equal(first.request(), false);
  assert.equal(first.frames.length, 1);
  first.message("started");
  first.message("done");
  assert.equal(first.video.unmutedPlays, 1);

  const second = browser({ last: 1_999_999, storageDenied: true });
  assert.equal(second.request(), false);
  assert.equal(second.frames.length, 1);
  second.message("started");
  second.message("done");
  assert.equal(second.video.unmutedPlays, 1);
});

test("blocking access or leaving during a pending ad cleans up and ignores late responses", () => {
  for (const leave of [(ui) => {
    ui.document.documentElement.dataset.accessBlocked = "true";
    ui.document.dispatchEvent(new Event("soplax:access-blocked"));
  }, (ui) => ui.window.dispatchEvent(new Event("pagehide"))]) {
    const ui = browser(); ui.request(); leave(ui); ui.message("done");
    assert.equal(ui.video.unmutedPlays, 0);
    assert.equal(ui.frames[0].removed, true);
    assert.equal(ui.timers.size, 0);
    assert.equal(ui.video.inert, false);
  }
});

const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../../static/js/reproducciones.js"), "utf8");

function playerFixture(duration = 30, { aperturaUrl, ageGate = null, blocked = false } = {}) {
  const video = new EventTarget();
  const document = new EventTarget();
  const window = new EventTarget();
  const requests = [];
  let clock = 0;
  let preroll = false;
  const form = { action: "/videos/1/reproduccion/", dataset: aperturaUrl ? { aperturaUrl } : {} };
  const observers = [];
  Object.assign(video, {
    currentTime: 0, duration, playbackRate: 1, readyState: 4, paused: false, seeking: false,
    closest: () => ({ hasAttribute: () => preroll }),
    played: { length: 0 },
  });
  Object.assign(document, {
    getElementById: (id) => id === "my-video" ? video : id === "age-gate" ? ageGate : null,
    querySelector: () => form,
    documentElement: { dataset: blocked ? { accessBlocked: "true" } : {} },
  });
  runInNewContext(source, {
    document, window, HTMLMediaElement: { HAVE_FUTURE_DATA: 3 }, performance: { now: () => clock },
    fetch: async (url, options) => { requests.push([url, options.method]); return { status: 204 }; },
    URLSearchParams, FormData: class { constructor() { return [["intento", "token"]]; } },
    MutationObserver: class {
      constructor(callback) { this.callback = callback; observers.push(this); }
      observe() {}
      disconnect() { this.callback = null; }
    },
  });
  return {
    video, requests, observers, preroll: (active) => { preroll = active; },
    sample(event, position = video.currentTime, seconds = 0) {
      clock += seconds * 1000;
      video.currentTime = position;
      video.dispatchEvent(new Event(event));
    },
  };
}

test("starts at actual playback and excludes preroll, buffering, pauses and seeking", () => {
  const { video, requests, preroll, sample } = playerFixture();
  preroll(true);
  sample("playing");
  sample("timeupdate", 7, 7);
  assert.equal(requests.length, 0);

  preroll(false);
  sample("playing", 0);
  sample("timeupdate", 2, 2);
  sample("waiting", 2, 5);
  sample("playing");
  sample("pause", 3, 1);
  sample("playing", 3, 25);
  video.seeking = true;
  sample("seeking", 24);
  video.seeking = false;
  sample("seeked", 24);
  sample("timeupdate", 25, 1);
  assert.equal(requests.length, 0);
  sample("timeupdate", 26, 1);
  sample("timeupdate", 29, 3);
  assert.deepEqual(requests, [["/videos/1/reproduccion/", "POST"]]);
});

test("short clips count only when they end with at least 90% played", () => {
  const { video, requests, sample } = playerFixture(2);
  video.played = { length: 1, start: () => 1.8, end: () => 2 };
  sample("ended", 2, 0.2);
  assert.equal(requests.length, 0);
  video.played = { length: 1, start: () => 0, end: () => 1.91 };
  sample("playing", 0);
  sample("timeupdate", 1.91, 1.91);
  assert.equal(requests.length, 0);
  sample("ended", 2, 0.09);
  assert.equal(requests.length, 1);
});

test("counts one click per page opening once the age gate is accepted", async () => {
  const opened = playerFixture(30, { aperturaUrl: "/videos/1/apertura/" });
  await Promise.resolve();
  assert.deepEqual(opened.requests, [["/videos/1/apertura/", "POST"]]);

  const ageGate = { isConnected: true, parentNode: {} };
  const gated = playerFixture(30, { aperturaUrl: "/videos/1/apertura/", ageGate });
  assert.equal(gated.requests.length, 0);
  gated.observers[0].callback();
  assert.equal(gated.requests.length, 0);
  ageGate.isConnected = false;
  gated.observers[0].callback();
  await Promise.resolve();
  assert.deepEqual(gated.requests, [["/videos/1/apertura/", "POST"]]);
});

test("does not count clicks when access is blocked or the page has no click URL", async () => {
  const blocked = playerFixture(30, { aperturaUrl: "/videos/1/apertura/", blocked: true });
  const missing = playerFixture(30);
  await Promise.resolve();
  assert.equal(blocked.requests.length, 0);
  assert.equal(missing.requests.length, 0);
});

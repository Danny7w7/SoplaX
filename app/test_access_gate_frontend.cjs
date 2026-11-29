/* Run with: node --test app/test_access_gate_frontend.cjs */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../static/js/access-check.js"), "utf8");

function browser(options = {}) {
  const timers = new Map();
  const intervals = new Map();
  const shortTimers = [];
  const requestedScripts = [];
  const networkRequests = [];
  const requests = [];
  const redirects = [];
  let time = 10000;
  let nextTimer = 1;
  let finishRevocation;
  let consoleCalls = 0;

  class Element extends EventTarget {
    constructor() {
      super();
      this.dataset = {};
      this.attributes = {};
      this.hidden = false;
      this.textContent = "";
      this.className = "";
      this.open = false;
    }
    setAttribute(name, value) { this.attributes[name] = value; }
    removeAttribute(name) { delete this.attributes[name]; }
    remove() { this.removed = true; }
    focus() { this.focused = true; }
    getBoundingClientRect() { return { width: 10, height: 10 }; }
  }
  const retry = new Element();
  const title = new Element();
  const message = new Element();
  const instructions = new Element();
  const hint = new Element();
  const serviceNote = new Element();
  const csrf = { value: "local-csrf" };
  const guard = new Element();
  guard.dataset = {
    accessMode: options.gate ? "gate" : "monitor",
    accessCheck: options.ads === false ? "false" : "true",
    accessDevtools: options.devtools ? "true" : "false",
    accessChallenge: "signed-test-challenge",
    accessVerifyUrl: "/access/verify/",
    accessHomeUrl: "/",
    accessProbeUrl: "/static/ads/advertisement.js",
    accessControlUrl: "/static/js/access-control.js",
    accessNetworkUrl: "https://a.magsrv.com/",
  };
  const selectors = {
    "[data-access-retry]": retry,
    "[data-access-title]": title,
    "[data-access-message]": message,
    "[data-access-instructions]": instructions,
    "[data-access-hint]": hint,
    "[data-access-service-note]": serviceNote,
    '[name="csrfmiddlewaretoken"]': csrf,
  };
  guard.querySelector = (selector) => selectors[selector];
  guard.showModal = () => { guard.open = true; };
  const source = new Element();
  source.dataset.guardedSrc = "/media/local-test.mp4";
  const video = new Element();
  video.dataset.guardedPoster = "/media/local-test.webp";
  video.loads = 0;
  video.pauses = 0;
  video.load = () => { video.loads++; };
  video.pause = () => { video.pauses++; };
  video.querySelectorAll = () => [source];
  source.closest = () => video;
  const win = new EventTarget();
  const doc = new EventTarget();
  doc.documentElement = { dataset: {} };
  doc.hidden = Boolean(options.hidden);
  doc.fullscreenElement = options.fullscreen ? video : null;
  doc.querySelector = (selector) => selector === "[data-access-guard]" ? guard : null;
  doc.querySelectorAll = (selector) => {
    if (selector === "video, audio") return [video];
    if (selector === "[data-guarded-src]") return source.dataset.guardedSrc ? [source] : [];
    if (selector === "[data-guarded-poster]") return video.dataset.guardedPoster ? [video] : [];
    return [];
  };
  doc.getElementById = () => null;
  doc.createElement = () => new Element();
  doc.body = { append() {} };
  doc.head = {
    append(element) {
      requestedScripts.push(element.src);
      const neutral = element.src.includes("access-control");
      const fail = neutral ? options.controlFails : options.probeFails;
      if (fail) {
        element.dispatchEvent(new Event("error"));
      } else {
        win.dispatchEvent(new Event(neutral ? "soplax:access-control" : "soplax:advertisement-probe"));
        element.dispatchEvent(new Event("load"));
      }
    },
  };
  win.outerWidth = options.mobile ? 400 : 1400;
  win.innerWidth = options.panel ? 1000 : win.outerWidth - 16;
  win.outerHeight = options.mobile ? 900 : 1000;
  win.innerHeight = options.mobile ? 500 : 880;
  if (options.geometry) Object.assign(win, options.geometry);
  win.visualViewport = { scale: options.zoom ? 1.5 : 1 };
  if (options.consoleProbe) {
    win.console = {
      table() {
        consoleCalls++;
        if (options.consoleThrows) throw new Error("Console unavailable");
        if (!options.consoleNoClock) time += options.consoleOpen ? 80 : 1;
      },
      log() { consoleCalls++; if (!options.consoleNoClock) time += 1; },
    };
  }
  win.matchMedia = () => ({ matches: !options.mobile });
  win.getComputedStyle = (element) => ({
    display: options.cosmeticBlocked && element.className.includes("adsbox") ? "none" : "block",
    opacity: "1",
    visibility: "visible",
  });
  win.location = {
    href: options.url || "http://localhost/videos/local-1/?campaign=hello",
    replace(url) { redirects.push(url); },
    reload() { redirects.push("reload"); },
  };
  win.history = { state: null, replaceState(state, title, url) { win.location.href = url; } };
  win.setTimeout = (handler, delay) => {
    const id = nextTimer++;
    timers.set(id, handler);
    if (delay <= 120) shortTimers.push(id);
    return id;
  };
  win.clearTimeout = (id) => timers.delete(id);
  win.setInterval = (handler) => { const id = nextTimer++; intervals.set(id, handler); return id; };
  win.clearInterval = (id) => intervals.delete(id);
  const storage = new Map();
  const sessionStorage = {
    getItem(key) { return storage.get(key) ?? null; },
    setItem(key, value) { storage.set(key, value); },
    removeItem(key) { storage.delete(key); },
  };
  const navigator = { onLine: options.offline ? false : true };
  const context = {
    window: win, document: doc, navigator, Event, URL, AbortController, sessionStorage,
    performance: { now: () => time },
    Date: { now: () => time },
    fetch: async (url, request) => {
      if (url === guard.dataset.accessNetworkUrl) {
        networkRequests.push({ url, ...request });
        // Fetch Standard main-fetch: no-cors only permits redirect=follow.
        // Model that rule so an impossible opaque success cannot hide a bug.
        if (request.mode === "no-cors" && request.redirect !== "follow") {
          throw new TypeError('Request mode is "no-cors" but redirect mode is not "follow"');
        }
        if (options.networkFails) throw new TypeError("Failed to fetch");
        return { type: "opaque", status: 0, ok: false };
      }
      requests.push({ url, ...request });
      if (options.deferRevocation && JSON.parse(request.body).allowed === false) {
        await new Promise((resolve) => { finishRevocation = resolve; });
      }
      return { ok: options.expired ? false : true, status: options.expired ? 400 : 204 };
    },
  };
  vm.runInNewContext(script, context);
  async function flush() {
    for (let cycle = 0; cycle < 20; cycle++) {
      while (shortTimers.length) {
        const id = shortTimers.shift();
        const handler = timers.get(id);
        timers.delete(id);
        handler?.();
      }
      await Promise.resolve();
    }
  }
  async function advance(milliseconds) {
    time += milliseconds;
    for (const handler of [...intervals.values()]) handler();
    await flush();
  }
  return { win, doc, navigator, guard, source, video, title, message, retry, instructions, serviceNote, requestedScripts, networkRequests, requests, redirects, intervals, flush, advance, get consoleCalls() { return consoleCalls; }, finishRevocation: () => finishRevocation?.() };
}

test("detached tools can redirect without any viewport change when console rendering is consistently slower", async () => {
  const page = browser({ ads: false, devtools: true, consoleProbe: true, consoleOpen: true });
  await page.flush();
  assert.equal(page.source.attributes.src, undefined);
  assert.equal(page.redirects.length, 0);
  await page.advance(1600);
  assert.deepEqual(page.redirects, ["/"]);
  assert.equal(page.source.attributes.src, undefined);
  assert.equal(page.video.pauses, 1);
});

test("ordinary console costs do not redirect a visitor or leave media withheld", async () => {
  const page = browser({ ads: false, devtools: true, consoleProbe: true });
  await page.advance(1600);
  await page.advance(1600);
  assert.equal(page.redirects.length, 0);
  assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  assert.ok(page.consoleCalls > 0);
});

test("opening detached tools after playback stops the media before redirecting", async () => {
  const scenario = { ads: false, devtools: true, consoleProbe: true, consoleOpen: false };
  const page = browser(scenario);
  assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  scenario.consoleOpen = true;
  await page.advance(1600);
  assert.equal(page.redirects.length, 0);
  await page.advance(1600);
  assert.deepEqual(page.redirects, ["/"]);
  assert.equal(page.source.attributes.src, undefined);
});

test("console probes never run with the DevTools guard disabled", async () => {
  const page = browser({ consoleProbe: true, consoleOpen: true });
  await page.flush();
  await page.advance(1600);
  assert.equal(page.consoleCalls, 0);
  assert.equal(page.redirects.length, 0);
});

test("a single slow console sample recovers playback instead of redirecting", async () => {
  const scenario = { ads: false, devtools: true, consoleProbe: true, consoleOpen: true };
  const page = browser(scenario);
  assert.equal(page.source.attributes.src, undefined);
  for (let index = 0; index < 10; index++) page.win.dispatchEvent(new Event("resize"));
  assert.equal(page.consoleCalls, 3, "Resize events must not amplify console probes");
  assert.equal(page.redirects.length, 0);
  scenario.consoleOpen = false;
  await page.advance(1600);
  assert.equal(page.redirects.length, 0);
  assert.equal(page.source.attributes.src, "/media/local-test.mp4");
});

test("restricted consoles and imprecise clocks do not prevent playback", async () => {
  for (const limitation of [{ consoleThrows: true }, { consoleNoClock: true }]) {
    const page = browser({ ads: false, devtools: true, consoleProbe: true, consoleOpen: true, ...limitation });
    await page.advance(1600);
    await page.advance(1600);
    assert.equal(page.redirects.length, 0);
    assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  }
});

test("hidden tabs defer console probes and inspect again when made visible", async () => {
  const page = browser({ ads: false, devtools: true, consoleProbe: true, consoleOpen: true, hidden: true });
  await page.advance(1600);
  assert.equal(page.consoleCalls, 0);
  page.doc.hidden = false;
  page.doc.dispatchEvent(new Event("visibilitychange"));
  assert.equal(page.consoleCalls, 3);
  assert.equal(page.redirects.length, 0);
  await page.advance(1600);
  assert.deepEqual(page.redirects, ["/"]);
});

test("Opera blocking the advertiser is detected even when local bait remains allowed", async () => {
  const page = browser({ networkFails: true, gate: true });
  await page.flush();
  assert.match(page.title.textContent, /patita/);
  assert.equal(page.serviceNote.hidden, false);
  assert.equal(page.requestedScripts.length, 2);
  assert.equal(page.networkRequests.length, 1);
  assert.equal(page.source.attributes.src, undefined);
  assert.equal(page.redirects.length, 0);
  assert.equal(JSON.parse(page.requests[0].body).allowed, false);
});

test("an opaque advertiser HEAD succeeds without sending credentials, referrer or a creative request", async () => {
  const page = browser({ gate: true });
  await page.flush();
  assert.equal(page.networkRequests.length, 1);
  const request = page.networkRequests[0];
  assert.equal(request.url, "https://a.magsrv.com/");
  assert.equal(request.method, "HEAD");
  assert.equal(request.mode, "no-cors");
  assert.equal(request.credentials, "omit");
  assert.equal(request.referrerPolicy, "no-referrer");
  assert.equal(request.redirect, "follow");
  assert.equal(JSON.parse(page.requests[0].body).allowed, true);
});

test("disabling the blocker then retrying unlocks both first visits and already-open pages", async () => {
  for (const gate of [true, false]) {
    const scenario = { gate, networkFails: true };
    const page = browser(scenario);
    await page.flush();
    assert.match(page.title.textContent, /patita/);
    scenario.networkFails = false;
    page.retry.dispatchEvent(new Event("click"));
    await page.flush();
    assert.equal(JSON.parse(page.requests.at(-1).body).allowed, true);
    assert.equal(page.redirects.length, 1);
    assert.match(page.redirects[0], /__access_checked=1/);
  }
});

test("a pending grant revocation finishes before a successful retry can mint a new grant", async () => {
  const scenario = { gate: true, networkFails: true, deferRevocation: true };
  const page = browser(scenario);
  await page.flush();
  assert.equal(page.requests.length, 1);
  assert.equal(JSON.parse(page.requests[0].body).allowed, false);
  scenario.networkFails = false;
  page.retry.dispatchEvent(new Event("click"));
  await page.flush();
  assert.equal(page.requests.length, 1, "The old delete-cookie response must precede a new grant");
  assert.equal(page.redirects.length, 0);
  page.finishRevocation();
  await page.flush();
  assert.equal(page.requests.length, 2);
  assert.equal(JSON.parse(page.requests[1].body).allowed, true);
  assert.equal(page.redirects.length, 1);
});

test("a failed advertiser plus failed neutral control is a network error without an ad-block accusation", async () => {
  const page = browser({ networkFails: true, controlFails: true, gate: true });
  await page.flush();
  assert.equal(page.title.textContent, "No pudimos comprobar el acceso");
  assert.equal(page.instructions.hidden, true);
  assert.equal(page.requests.length, 0);
  assert.equal(page.redirects.length, 0);
});

test("verified pages release deferred media after local probes without server polling", async () => {
  const page = browser();
  assert.equal(page.source.attributes.src, undefined);
  await page.flush();
  assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  assert.equal(page.video.attributes.poster, "/media/local-test.webp");
  assert.equal(page.video.loads, 1);
  await page.advance(60000);
  assert.equal(page.requestedScripts.length, 2);
  assert.equal(page.requests.length, 0);
});

test("first entry posts a CSRF-protected signed challenge then reloads the same URL", async () => {
  const page = browser({ gate: true });
  await page.flush();
  assert.equal(page.requests.length, 1);
  const request = page.requests[0];
  assert.equal(request.method, "POST");
  assert.equal(request.credentials, "same-origin");
  assert.equal(request.headers["X-CSRFToken"], "local-csrf");
  assert.deepEqual(JSON.parse(request.body), { challenge: "signed-test-challenge", allowed: true });
  assert.equal(page.redirects[0], "http://localhost/videos/local-1/?campaign=hello&__access_checked=1");
  assert.equal(page.source.attributes.src, undefined);
});

test("cosmetic blocking stops media, makes the page inert via modal and revokes its grant", async () => {
  const page = browser({ cosmeticBlocked: true });
  await page.flush();
  assert.equal(page.guard.open, true);
  assert.match(page.title.textContent, /patita/);
  assert.equal(page.instructions.hidden, false);
  assert.equal(page.source.attributes.src, undefined);
  assert.equal(page.video.pauses, 1);
  assert.equal(page.doc.documentElement.dataset.accessBlocked, "true");
  assert.equal(JSON.parse(page.requests[0].body).allowed, false);
  assert.equal(page.requestedScripts.length, 0);
});

test("a failed probe with a healthy neutral file is treated as blocking", async () => {
  const page = browser({ probeFails: true });
  await page.flush();
  assert.equal(page.guard.open, true);
  assert.match(page.title.textContent, /patita/);
  assert.equal(page.requestedScripts.length, 2);
});

test("network failure blocks with a neutral message and does not accuse an ad blocker", async () => {
  for (const options of [{ offline: true }, { probeFails: true, controlFails: true }]) {
    const page = browser(options);
    await page.flush();
    assert.equal(page.guard.open, true);
    assert.equal(page.title.textContent, "No pudimos comprobar el acceso");
    assert.equal(page.instructions.hidden, true);
    assert.equal(page.source.attributes.src, undefined);
    assert.equal(page.requests.length, 0);
  }
});

test("docked tools detected before playback redirect home only after a sustained panel", async () => {
  const page = browser({ ads: false, devtools: true, panel: true });
  await page.flush();
  assert.equal(page.source.attributes.src, undefined);
  await page.advance(400);
  assert.equal(page.redirects.length, 0);
  await page.advance(400);
  assert.deepEqual(page.redirects, ["/"]);
  assert.equal(page.source.attributes.src, undefined);
  assert.equal(page.video.pauses, 1);
});

test("repeated resize events alone cannot turn a momentary panel into sustained detection", async () => {
  const page = browser({ ads: false, devtools: true, panel: true });
  for (let index = 0; index < 10; index++) page.win.dispatchEvent(new Event("resize"));
  assert.equal(page.redirects.length, 0);
  page.win.innerWidth = page.win.outerWidth - 16;
  page.win.dispatchEvent(new Event("resize"));
  assert.equal(page.source.attributes.src, "/media/local-test.mp4");
});

test("mobile keyboards, pinch zoom and fullscreen do not trigger the panel heuristic", async () => {
  for (const options of [{ mobile: true }, { panel: true, zoom: true }, { panel: true, fullscreen: true }]) {
    const page = browser({ ads: false, devtools: true, ...options });
    await page.advance(1000);
    assert.equal(page.redirects.length, 0);
    assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  }
});

test("desktop page zoom with visualViewport scale 1 never redirects for two-axis or proportional shrinkage", async () => {
  for (const geometry of [
    { outerWidth: 1200, outerHeight: 900, innerWidth: 800, innerHeight: 520 },
    { outerWidth: 1200, outerHeight: 900, innerWidth: 960, innerHeight: 620 },
    { outerWidth: 3000, outerHeight: 900, innerWidth: 2727, innerHeight: 709 },
  ]) {
    const page = browser({ ads: false, devtools: true, geometry });
    assert.equal(page.win.visualViewport.scale, 1);
    await page.advance(400);
    await page.advance(400);
    await page.advance(400);
    assert.equal(page.redirects.length, 0);
    assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  }
});

test("a sustained panel docked at the bottom is still detected", async () => {
  const page = browser({
    ads: false,
    devtools: true,
    geometry: { outerWidth: 1400, outerHeight: 1000, innerWidth: 1384, innerHeight: 580 },
  });
  await page.advance(400);
  assert.equal(page.redirects.length, 0);
  await page.advance(400);
  assert.deepEqual(page.redirects, ["/"]);
  assert.equal(page.source.attributes.src, undefined);
});

test("opening a docked panel later stops an already loaded video before redirect", async () => {
  const page = browser({ ads: false, devtools: true });
  assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  page.win.innerWidth = 1000;
  await page.advance(400);
  await page.advance(400);
  await page.advance(400);
  assert.deepEqual(page.redirects, ["/"]);
  assert.equal(page.source.attributes.src, undefined);
});

test("disabled cookies cannot cause an automatic reload loop", async () => {
  const page = browser({ gate: true, url: "http://localhost/?__access_checked=1" });
  await page.flush();
  assert.equal(page.title.textContent, "Permite las cookies del sitio");
  assert.equal(page.requests.length, 0);
  assert.equal(page.redirects.length, 0);
});

test("expired challenge offers reload rather than retrying the stale token forever", async () => {
  const page = browser({ gate: true, expired: true });
  await page.flush();
  assert.equal(page.title.textContent, "Actualiza la comprobación");
  page.retry.dispatchEvent(new Event("click"));
  assert.deepEqual(page.redirects, ["reload"]);
});

test("pagehide stops periodic checks and BFCache restoration restarts them", async () => {
  const page = browser({ ads: true, devtools: true });
  await page.flush();
  assert.equal(page.intervals.size, 2);
  page.win.dispatchEvent(new Event("pagehide"));
  assert.equal(page.intervals.size, 0);
  const restore = new Event("pageshow");
  restore.persisted = true;
  page.win.dispatchEvent(restore);
  await page.flush();
  assert.equal(page.intervals.size, 2);
  assert.equal(page.requestedScripts.length, 2);
});

test("an offline event stops playback immediately and checks again when back online", async () => {
  const page = browser();
  await page.flush();
  page.navigator.onLine = false;
  page.win.dispatchEvent(new Event("offline"));
  assert.equal(page.guard.open, true);
  assert.equal(page.source.attributes.src, undefined);
  assert.match(page.message.textContent, /conexión/);
  page.navigator.onLine = true;
  page.win.dispatchEvent(new Event("online"));
  await page.flush();
  assert.equal(JSON.parse(page.requests[0].body).allowed, true);
  assert.equal(page.redirects.length, 1);
});

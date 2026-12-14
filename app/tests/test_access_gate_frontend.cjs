/* Run with: node --test app/tests/test_access_gate_frontend.cjs */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../../static/js/access-check.js"), "utf8");

function browser(options = {}) {
  const timers = new Map();
  const timerDelays = new Map();
  const intervals = new Map();
  const shortTimers = [];
  const requestedScripts = [];
  const requests = [];
  const redirects = [];
  let time = 10000;
  let nextTimer = 1;
  const paints = [];
  const created = [];
  const observers = [];
  let consoleCalls = 0;
  let frameStyleReads = 0;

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
    setAttribute(name, value) { this.attributes[name] = value; if (name === "open") this.open = true; }
    hasAttribute(name) { return name in this.attributes; }
    removeAttribute(name) { delete this.attributes[name]; if (name === "open") this.open = false; }
    remove() { this.removed = true; }
    focus() { this.focused = true; }
    getBoundingClientRect() { return { width: 10, height: 10 }; }
  }
  const retry = new Element();
  const title = new Element();
  const message = new Element();
  const instructions = new Element();
  const hint = new Element();
  const guard = new Element();
  guard.dataset = {
    accessCheck: options.ads === false ? "false" : "true",
    accessDevtools: options.devtools ? "true" : "false",
    accessHomeUrl: "/",
    accessProbeUrl: "/static/ads/advertisement.js",
    accessControlUrl: "/static/js/access-check.js",
    accessNetworkUrls: "https://a.magsrv.com/ https://ads.trafficjunky.net/",
    accessNetworkControls: "https://www.gstatic.com/generate_204 https://cdnjs.cloudflare.com/",
  };
  const selectors = {
    "[data-access-retry]": retry,
    "[data-access-title]": title,
    "[data-access-message]": message,
    "[data-access-instructions]": instructions,
    "[data-access-hint]": hint,
  };
  guard.querySelector = (selector) => selectors[selector];
  guard.showModal = options.fallback ? undefined : () => { guard.open = true; };
  guard.close = () => { guard.open = false; };
  guard.dataset.accessState = "pending";
  const source = new Element();
  if (options.devtools) source.dataset.guardedSrc = "/media/local-test.mp4";
  else source.attributes.src = "/media/local-test.mp4";
  const video = new Element();
  video.attributes.poster = "/media/local-test.webp";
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
  const ageGate = new Element();
  ageGate.open = true;
  const main = new Element();
  const header = new Element();
  const frame = new Element();
  frame.attributes.src = "/test-ad/";
  const card = new Element();
  card.dataset.previewSrc = "/preview.mp4";
  const ad = new Element();
  ad.dataset.adUrl = "/test-ad/";
  frame.parentElement = ad;
  ad.getBoundingClientRect = () => ({ width: options.zoneHidden ? 0 : 300, height: options.zoneHidden ? 0 : 250 });
  const originalQueryAll = doc.querySelectorAll;
  doc.querySelectorAll = (selector) => {
    if (selector === "iframe") return [frame];
    if (selector === "[data-preview-src]") return [card];
    if (selector === "[data-ad-url]") return [ad];
    if (selector === "[data-ad-url] .ad-slot__frame") return options.noAdFrame ? [] : [frame];
    return originalQueryAll(selector);
  };
  doc.activeElement = main;
  main.isConnected = true;
  doc.getElementById = () => ageGate;
  doc.createElement = (tag) => { const element = new Element(); element.tagName = tag.toUpperCase(); created.push(element); return element; };
  doc.body = { children: [main, header, ageGate, guard], append() {} };
  doc.head = {
    append(element) {
      requestedScripts.push(element.src);
      const fail = options.probeFails || requestedScripts.length <= (options.probeFailures || 0);
      if (options.probeTimeout || options.deferProbe) return;
      if (fail) {
        element.dispatchEvent(new Event("error"));
      } else {
        if (!options.noProbeEvent) win.dispatchEvent(new Event("soplax:advertisement-probe"));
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
    display: options.controlHidden || (options.cosmeticBlocked && element.className.includes("adsbox")) ||
      (options.insBlocked && element.tagName === "INS") || (options.idBlocked && element.id === "ad_container") ||
      (element === frame && (options.frameHidden || (options.transientFrameHidden && frameStyleReads++ === 0))) ? "none" : "block",
    opacity: "1",
    visibility: "visible",
  });
  const computedStyle = win.getComputedStyle;
  win.getComputedStyle = (element) => { if (options.styleError) throw new Error("Styles unavailable"); return computedStyle(element); };
  win.requestAnimationFrame = (handler) => paints.push(handler);
  win.location = {
    href: options.url || "http://localhost/videos/local-1/?campaign=hello",
    replace(url) { redirects.push(url); },
    reload() { redirects.push("reload"); },
  };
  win.history = { state: null, replaceState(state, title, url) { win.location.href = url; } };
  win.setTimeout = (handler, delay) => {
    const id = nextTimer++;
    timers.set(id, handler);
    timerDelays.set(id, delay);
    if (delay <= 120) shortTimers.push(id);
    return id;
  };
  win.clearTimeout = (id) => timers.delete(id);
  win.setInterval = (handler, delay) => { const id = nextTimer++; intervals.set(id, { handler, delay, previous: time }); return id; };
  win.clearInterval = (id) => intervals.delete(id);
  const navigator = { onLine: options.offline ? false : true, webdriver: Boolean(options.webdriver) };
  const context = {
    window: win, document: doc, navigator, Event, URL, AbortController,
    MutationObserver: class {
      constructor(callback) { this.callback = callback; observers.push(this); }
      observe() { this.active = true; }
      disconnect() { this.active = false; }
    },
    performance: { now: () => time },
    Date: { now: () => time },
    fetch: async (url, request) => {
      requests.push({ url, ...request });
      const advertising = guard.dataset.accessNetworkUrls.split(" ").includes(url);
      const external = new URL(url).origin !== new URL(win.location.href).origin;
      const attempt = requests.filter(entry => entry.url === url).length;
      if (advertising && options.headTimeout) {
        await new Promise((resolve, reject) => request.signal.addEventListener("abort", () => reject(new Error("Aborted")), { once: true }));
      }
      if (advertising && options.policyBlocked) {
        const violation = new Event("securitypolicyviolation");
        violation.effectiveDirective = "connect-src";
        violation.blockedURI = url;
        doc.dispatchEvent(violation);
        throw new TypeError("CSP blocked");
      }
      if (advertising && options.offlineOnConfirmation && attempt === 2) navigator.onLine = false;
      if (options.networkFails || (advertising && (options.advertiserFails || attempt <= (options.advertiserFailures || 0))) ||
          (advertising && options.oneAdvertiserFails && url.includes("magsrv")) ||
          (!advertising && (options.controlFails || (!external && options.localControlFails) ||
            (external && options.externalControlFails) || (options.controlFailsOnConfirmation && attempt > 1)))) {
        throw new TypeError("Failed to fetch");
      }
      if (external) return { type: "opaque", status: 0, ok: false };
      return { ok: !options.localControlMissing, status: options.localControlMissing ? 404 : 200 };
    },
  };
  vm.runInNewContext(script, context);
  async function flush() {
    while (paints.length) paints.shift()();
    for (let cycle = 0; cycle < 80; cycle++) {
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
    for (const interval of [...intervals.values()]) {
      if (time - interval.previous >= interval.delay) { interval.previous = time; interval.handler(); }
    }
    await flush();
  }
  return { ageGate, main, header, frame, card, ad, created, timers, win, doc, navigator, guard, source, video, title, message, retry, instructions, requestedScripts, requests, redirects, intervals, flush, advance,
    notifyAdChange() { observers.filter(observer => observer.active).forEach(observer => observer.callback()); },
    releaseProbe() { win.dispatchEvent(new Event("soplax:advertisement-probe")); created.filter(el => el.tagName === "SCRIPT").forEach(el => el.dispatchEvent(new Event("load"))); },
    async runScheduled(delay) { for (const [id, handler] of [...timers]) { if (timerDelays.get(id) === delay) { timers.delete(id); handler(); } } await flush(); },
    get consoleCalls() { return consoleCalls; } };
}

test("tag-specific and ID-based cosmetic filters are checked independently", async () => {
  for (const options of [{ insBlocked: true }, { idBlocked: true }]) {
    const page = browser(options);
    await page.flush();
    assert.equal(page.guard.dataset.accessState, "detected");
    assert.equal(page.guard.open, true);
    assert.ok(page.created.every(el => el.removed));
  }
});

test("two repeatedly inaccessible advertisers plus healthy controls confirm selective blocking", async () => {
  const page = browser({ advertiserFails: true });
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "detected");
  assert.equal(page.guard.dataset.accessEvidence, "selective-network");
  assert.equal(page.guard.open, true);
  assert.equal(page.requests.length, 10);
  for (const request of page.requests) {
    assert.equal(request.method, "HEAD");
    assert.equal(request.credentials, "omit");
    assert.equal(request.referrerPolicy, "no-referrer");
    assert.equal(request.redirect, "follow");
    assert.equal(request.cache, "no-store");
    assert.equal(request.body, undefined);
  }
  assert.equal(page.frame.removed, undefined);
  assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  assert.deepEqual(page.redirects, []);
});

test("general outages, failing controls, single providers and CSP failures remain indeterminate", async () => {
  for (const options of [
    { networkFails: true }, { oneAdvertiserFails: true },
    { advertiserFails: true, controlFails: true }, { advertiserFails: true, externalControlFails: true },
    { advertiserFails: true, localControlFails: true }, { advertiserFails: true, localControlMissing: true },
    { advertiserFails: true, controlFailsOnConfirmation: true },
    { advertiserFails: true, offlineOnConfirmation: true }, { policyBlocked: true },
  ]) {
    const page = browser(options);
    await page.flush();
    assert.equal(page.guard.dataset.accessState, "pending", JSON.stringify(options));
    assert.equal(page.guard.open, false);
    assert.equal(page.video.pauses, 0);
  }
});

test("advertisers recovering in the second round never cause blocking", async () => {
  const page = browser({ advertiserFailures: 1 });
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "not-detected");
  assert.equal(page.guard.open, false);
});

test("advertiser timeouts never count as evidence of blocking", async () => {
  const page = browser({ headTimeout: true });
  await page.flush();
  await page.runScheduled(3500);
  assert.equal(page.guard.dataset.accessState, "pending");
  assert.equal(page.guard.open, false);
});

test("retry can release a network restriction without reloading or losing catalog nodes", async () => {
  const options = { advertiserFails: true };
  const page = browser(options);
  await page.flush();
  assert.equal(page.guard.open, true);
  options.advertiserFails = false;
  page.retry.dispatchEvent(new Event("click"));
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "not-detected");
  assert.equal(page.guard.dataset.accessEvidence, undefined);
  assert.equal(page.guard.open, false);
  assert.equal(page.frame.removed, undefined);
  assert.equal(page.card.dataset.previewSrc, "/preview.mp4");
  assert.deepEqual(page.redirects, []);
});

test("startup follow-ups catch cosmetic filters injected after initial detection", async () => {
  const options = {};
  const page = browser(options);
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "not-detected");
  options.insBlocked = true;
  await page.runScheduled(1000);
  assert.equal(page.guard.dataset.accessState, "detected");
  assert.equal(page.guard.open, true);
});

test("a one-sample change in frame visibility is not enough to block", async () => {
  const page = browser({ transientFrameHidden: true });
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "not-detected");
  assert.equal(page.guard.open, false);
});

test("a transient script error is retried and cannot block", async () => {
  const page = browser({ probeFailures: 1 });
  await page.flush();
  assert.equal(page.requestedScripts.length, 2);
  assert.equal(page.guard.dataset.accessState, "not-detected");
  assert.equal(page.guard.open, false);
});

test("late positive evidence is retained while a script probe is in flight", async () => {
  const options = { deferProbe: true };
  const page = browser(options);
  await page.flush();
  assert.equal(page.requestedScripts.length, 1);
  options.frameHidden = true;
  page.notifyAdChange();
  await page.flush();
  page.releaseProbe();
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "detected");
  assert.equal(page.guard.open, true);
});

test("leaving the page disconnects ad observers and ignores in-flight results", async () => {
  const options = { deferProbe: true };
  const page = browser(options);
  await page.flush();
  page.win.dispatchEvent(new Event("pagehide"));
  options.frameHidden = true;
  page.notifyAdChange();
  page.releaseProbe();
  await page.flush();
  assert.equal(page.guard.open, false);
  assert.equal(page.intervals.size, 0);
});

test("Opera hiding a real ad frame is positive evidence even when the generic bait is allowed", async () => {
  const page = browser({ frameHidden: true, probeFails: true });
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "detected");
  assert.equal(page.guard.open, true);
  assert.equal(page.frame.removed, undefined);
  assert.equal(page.card.dataset.previewSrc, "/preview.mp4");
  assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  assert.deepEqual(page.redirects, []);
});

test("responsive hidden slots and absent ads are not positive evidence", async () => {
  for (const options of [{ frameHidden: true, zoneHidden: true }, { frameHidden: true, noAdFrame: true }, { probeFails: true }]) {
    const page = browser(options);
    await page.flush();
    assert.notEqual(page.guard.dataset.accessState, "detected");
    assert.equal(page.guard.open, false);
  }
});

test("late cosmetic changes to ad frames trigger a check without waiting a minute", async () => {
  const options = {};
  const page = browser(options);
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "not-detected");
  options.frameHidden = true;
  page.notifyAdChange();
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "detected");
  assert.equal(page.guard.open, true);
  options.frameHidden = false;
  page.retry.dispatchEvent(new Event("click"));
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "not-detected");
  assert.equal(page.guard.open, false);
  assert.deepEqual(page.redirects, []);
});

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

test("initial render is interactive and detection waits for a paint", async () => {
  const page = browser();
  assert.equal(page.guard.dataset.accessState, "pending");
  assert.equal(page.guard.open, false);
  assert.equal(page.created.length, 0);
  assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "not-detected");
  assert.equal(page.guard.open, false);
  assert.equal(page.requests.length, 2, "Only anonymous advertiser HEAD probes on the healthy path");
  assert.ok(page.requests.every(request => request.method === "HEAD"));
  assert.deepEqual(page.redirects, []);
});

test("positive cosmetic evidence blocks without deleting content or legal controls", async () => {
  const page = browser({ cosmeticBlocked: true });
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "detected");
  assert.equal(page.guard.open, true);
  assert.equal(page.doc.documentElement.dataset.accessBlocked, "true");
  assert.equal(page.video.pauses, 1);
  const play = new Event("play");
  Object.defineProperty(play, "target", { value: page.video });
  page.doc.dispatchEvent(play);
  assert.equal(page.video.pauses, 2, "Playback cannot restart behind the modal");
  assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  assert.equal(page.video.attributes.poster, "/media/local-test.webp");
  assert.equal(page.frame.removed, undefined);
  assert.equal(page.frame.attributes.src, "/test-ad/");
  assert.equal(page.card.dataset.previewSrc, "/preview.mp4");
  assert.equal(page.ad.dataset.adUrl, "/test-ad/");
  assert.equal(page.ageGate.removed, undefined);
  assert.equal(page.ageGate.open, true);
  const cancel = new Event("cancel", { cancelable: true });
  page.guard.dispatchEvent(cancel);
  assert.equal(cancel.defaultPrevented, true);
  assert.equal(page.retry.focused, true);
  assert.equal(page.requestedScripts.length, 0);
  assert.equal(page.requests.length, 0);
  assert.deepEqual(page.redirects, []);
});

test("network errors, missing scripts, timeouts and hidden controls never confirm blocking", async () => {
  for (const options of [
    { offline: true }, { probeFails: true }, { probeTimeout: true },
    { noProbeEvent: true }, { cosmeticBlocked: true, controlHidden: true }, { styleError: true },
  ]) {
    const page = browser(options);
    await page.flush();
    if (options.probeTimeout) {
      for (const handler of [...page.timers.values()]) handler();
      await page.flush();
    }
    assert.equal(page.guard.open, false);
    assert.equal(page.doc.documentElement.dataset.accessBlocked, "false");
    assert.equal(page.guard.dataset.accessState, "pending");
    assert.equal(page.source.attributes.src, "/media/local-test.mp4");
    assert.equal(page.video.pauses, 0);
    assert.equal(page.requests.length, 0);
    assert.deepEqual(page.redirects, []);
    assert.ok(page.created.every((element) => element.removed));
  }
});

test("retry unlocks in place, restores focus and preserves the age gate", async () => {
  for (const result of ["not-detected", "pending"]) {
    const scenario = { cosmeticBlocked: true };
    const page = browser(scenario);
    await page.flush();
    scenario.cosmeticBlocked = false;
    scenario.probeFails = result === "pending";
    page.retry.dispatchEvent(new Event("click"));
    await page.flush();
    assert.equal(page.guard.dataset.accessState, result);
    assert.equal(page.guard.open, false);
    assert.equal(page.doc.documentElement.dataset.accessBlocked, "false");
    assert.equal(page.ageGate.open, true);
    assert.equal(page.main.focused, true);
    assert.equal(page.source.attributes.src, "/media/local-test.mp4");
    assert.deepEqual(page.redirects, []);
  }
});

test("rechecking a still-active blocker keeps the modal and permits later retries", async () => {
  const scenario = { cosmeticBlocked: true };
  const page = browser(scenario);
  await page.flush();
  page.retry.dispatchEvent(new Event("click"));
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "detected");
  assert.equal(page.guard.open, true);
  assert.equal(page.retry.disabled, false);
  scenario.cosmeticBlocked = false;
  page.retry.dispatchEvent(new Event("click"));
  await page.flush();
  assert.equal(page.guard.open, false);
});

test("periodic and visibility checks detect a blocker enabled after entry", async () => {
  const scenario = {};
  const page = browser(scenario);
  await page.flush();
  scenario.cosmeticBlocked = true;
  await page.advance(60000);
  assert.equal(page.guard.dataset.accessState, "detected");
  assert.equal(page.guard.open, true);
  scenario.cosmeticBlocked = false;
  await page.advance(16000);
  page.doc.dispatchEvent(new Event("visibilitychange"));
  await page.flush();
  assert.equal(page.guard.open, false);
});

test("offline and online events do not interrupt content or redirect", async () => {
  const page = browser();
  await page.flush();
  page.navigator.onLine = false;
  page.win.dispatchEvent(new Event("offline"));
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "pending");
  assert.equal(page.guard.open, false);
  assert.equal(page.video.pauses, 0);
  page.navigator.onLine = true;
  page.win.dispatchEvent(new Event("online"));
  await page.flush();
  assert.equal(page.guard.dataset.accessState, "not-detected");
  assert.deepEqual(page.redirects, []);
});

test("fallback makes the entire background inert and restores only its own attributes", async () => {
  const scenario = { cosmeticBlocked: true, fallback: true };
  const page = browser(scenario);
  page.header.setAttribute("inert", "");
  await page.flush();
  assert.equal(page.main.hasAttribute("inert"), true);
  assert.equal(page.header.hasAttribute("inert"), true);
  assert.equal(page.ageGate.hasAttribute("inert"), true);
  assert.equal(page.guard.hasAttribute("inert"), false);
  scenario.cosmeticBlocked = false;
  page.retry.dispatchEvent(new Event("click"));
  await page.flush();
  assert.equal(page.main.hasAttribute("inert"), false);
  assert.equal(page.ageGate.hasAttribute("inert"), false);
  assert.equal(page.header.hasAttribute("inert"), true);
  assert.equal(page.guard.open, false);
});

test("headless crawlers never get redirected away from video pages by devtools heuristics", async () => {
  for (const options of [
    { ads: false, devtools: true, consoleProbe: true, consoleOpen: true, webdriver: true },
    { ads: false, devtools: true, consoleProbe: true, consoleOpen: true, geometry: { outerWidth: 0, outerHeight: 0 } },
  ]) {
    const page = browser(options);
    await page.advance(4000);
    assert.deepEqual(page.redirects, []);
    assert.equal(page.source.attributes.src, "/media/local-test.mp4");
  }
});

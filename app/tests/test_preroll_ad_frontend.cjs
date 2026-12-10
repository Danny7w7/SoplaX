const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");
const test = require("node:test");
const source = readFileSync(join(__dirname, "../../static/js/preroll-ad.js"), "utf8").replace(/^import[^\n]+\n/, "");

function browser({ destination = "https://advertiser.example/offer", autoplay = "play", userAgent = "Chromium" } = {}) {
  class Element extends EventTarget {
    constructor() {
      super(); this.hidden = true; this.dataset = {}; this.attributes = new Map(); this.value = 0;
      this.style = { setProperty() {} };
    }
    setAttribute(name, value) { this.attributes.set(name, value); }
    removeAttribute(name) { this.attributes.delete(name); }
    hasAttribute(name) { return this.attributes.has(name); }
    toggleAttribute(name, force) { force ? this.setAttribute(name, "") : this.removeAttribute(name); }
    set href(value) { this.setAttribute("href", value); }
    get href() { return this.attributes.get("href"); }
    click() { return this.dispatchEvent(new Event("click", { cancelable: true })); }
  }
  class Media extends Element {
    constructor() {
      super();
      this.paused = true;
      this.currentTime = 0;
      this.duration = 20;
      this._muted = false;
      this._volume = 1;
      this.loads = 0;
      this.playAttempts = [];
    }
    canPlayType() { return "probably"; }
    play() {
      this.playAttempts.push({ src: this.src || "", muted: this._muted });
      if (!this.src) {
        const error = new Error("No supported source yet");
        error.name = "NotSupportedError";
        return Promise.reject(error);
      }
      if (autoplay === "blocked" || (autoplay === "muted-only" && !this._muted)) {
        const error = new Error("User gesture required");
        error.name = "NotAllowedError";
        return Promise.reject(error);
      }
      if (autoplay === "pending") {
        return new Promise((resolve) => {
          this._finishPlay = () => {
            this.paused = false;
            this.dispatchEvent(new Event("playing"));
            resolve();
          };
        });
      }
      this.paused = false;
      this.dispatchEvent(new Event("playing"));
      return Promise.resolve();
    }
    pause() { if (!this.paused) { this.paused = true; this.dispatchEvent(new Event("pause")); } }
    load() { this.loads++; }
    set muted(value) { this._muted = value; this.dispatchEvent(new Event("volumechange")); }
    get muted() { return this._muted; }
    set volume(value) { this._volume = value; this.dispatchEvent(new Event("volumechange")); }
    get volume() { return this._volume; }
  }
  const selectors = new Map();
  for (const name of [".preroll__heading", ".preroll__controls", "[data-ad-pause]", "[data-ad-mute]", "[data-ad-skip]", "[data-ad-skip-label]", "[data-ad-resume]", "[data-ad-fullscreen]", "[data-ad-volume]", "[data-ad-current]", "[data-ad-duration]", "[data-ad-progress]"]) selectors.set(name, new Element());
  selectors.get("[data-ad-skip-label]").textContent = "Skip ad";
  const playIcon = new Element(); const pauseIcon = new Element();
  selectors.get("[data-ad-pause]").querySelector = (selector) => selector.includes('"play"') ? playIcon : pauseIcon;
  const links = [new Element(), new Element()];
  const video = new Media(); selectors.set("video", video);
  const document = new Element();
  document.body = { dataset: { vastUrl: "https://ads.example/vast" } };
  document.querySelector = (selector) => selectors.get(selector);
  document.querySelectorAll = () => links;
  document.fullscreenEnabled = true;
  document.documentElement = { requestFullscreen: async () => { document.fullscreenElement = document.documentElement; document.dispatchEvent(new Event("fullscreenchange")); } };
  document.exitFullscreen = async () => { document.fullscreenElement = null; document.dispatchEvent(new Event("fullscreenchange")); };
  const window = new Element();
  const notices = []; const timers = new Map();
  window.parent = { postMessage: (data) => notices.push(data.type) };
  window.setTimeout = (callback) => { const id = timers.size + 1; timers.set(id, callback); return id; };
  window.clearTimeout = (id) => timers.delete(id);
  const calls = [];
  class VASTClient {
    addURLTemplateFilter() {}
    async get() { return { ads: [{ creatives: [{ type: "linear", skipDelay: 5, mediaFiles: [{ fileURL: "https://ads.example/clip.mp4", mimeType: "video/mp4", width: 640 }], videoClickThroughURLTemplate: { url: destination } }] }] }; }
  }
  class VASTTracker {
    constructor() { this.handlers = new Map(); }
    on(type, handler) { this.handlers.set(type, handler); }
    trackImpression() { calls.push("impression"); }
    track(event) { calls.push(event); }
    setPaused(value) { calls.push(value ? "pause" : "resume"); }
    setProgress() {}
    setDuration() {}
    setMuted() {}
    setFullscreen() { calls.push("fullscreen"); }
    load() {}
    close() {}
    error() { calls.push("error"); }
    skip() { calls.push("skip"); }
    complete() { calls.push("complete"); }
    click() { calls.push("click"); this.handlers.get("clickthrough")?.("https://advertiser.example/resolved"); }
  }
  runInNewContext(source, { document, window, VASTClient, VASTTracker, navigator: { userAgent }, innerWidth: 640, devicePixelRatio: 1, location: { origin: "https://site.example", href: "https://site.example/ads/preroll/" }, URL, Event });
  const control = (name) => selectors.get(`[data-ad-${name}]`);
  return {
    video, document, window, links, notices, calls, control,
    heading: selectors.get(".preroll__heading"),
    async start() {
      const event = new Event("message");
      Object.assign(event, { source: window.parent, origin: "https://site.example", data: { type: "soplax:preroll:start", volume: 0.75 } });
      window.dispatchEvent(event);
      await new Promise(setImmediate);
    },
    async startSync(options = {}) {
      const promise = window.__soplaxPrerollStart({ muted: false, volume: 0.75, ...options }, { fromUserGesture: true });
      await promise;
    },
    tick(seconds) { video.currentTime = seconds; video.dispatchEvent(new Event("timeupdate")); },
  };
}

test("creative and labelled CTA links record one explicit click each and resolve the destination", async () => {
  const ui = browser();
  assert.equal(ui.links[0].click(), false);
  assert.equal(ui.calls.includes("click"), false);
  await ui.start();
  assert.equal(ui.links.every((link) => !link.hidden), true);
  for (const link of ui.links) {
    const before = ui.calls.filter((call) => call === "click").length;
    assert.equal(link.click(), true);
    assert.equal(ui.calls.filter((call) => call === "click").length, before + 1);
    assert.equal(link.href, "https://advertiser.example/resolved");
    assert.equal(ui.video.paused, true);
  }
});

test("pause, resume, mute, volume and fullscreen keep their function without advertiser clicks", async () => {
  const ui = browser(); await ui.start();
  ui.control("pause").click(); assert.equal(ui.video.paused, true);
  ui.control("resume").click(); assert.equal(ui.video.paused, false);
  ui.control("mute").click(); assert.equal(ui.video.muted, true);
  ui.control("volume").value = "0.4";
  ui.control("volume").dispatchEvent(new Event("input"));
  assert.equal(ui.video.volume, 0.4); assert.equal(ui.video.muted, false);
  ui.control("fullscreen").click(); await new Promise(setImmediate);
  assert.ok(ui.document.fullscreenElement);
  assert.equal(ui.calls.includes("click"), false);
});

test("progress is read-only and skip only finishes playback after the VAST skip delay", async () => {
  const ui = browser(); await ui.start();
  ui.tick(2);
  assert.equal(ui.control("progress").value, 0.1);
  ui.control("progress").click();
  assert.equal(ui.video.currentTime, 2);
  ui.control("skip").click();
  assert.equal(ui.calls.includes("skip"), false);
  ui.tick(5); ui.control("skip").click();
  assert.equal(ui.calls.filter((call) => call === "skip").length, 1);
  assert.equal(ui.notices.at(-1), "soplax:preroll:done");
  assert.equal(ui.calls.includes("click"), false);
});

test("a missing or unsafe advertiser URL leaves the video area without a link", async () => {
  for (const destination of [null, "javascript:alert(1)"]) {
    const ui = browser({ destination }); await ui.start();
    assert.equal(ui.links.every((link) => link.hidden), true);
    assert.equal(ui.links[0].click(), false);
    assert.equal(ui.calls.includes("click"), false);
  }
});

test("skip stays hidden while buffering or waiting for tap, then starts with countdown text", async () => {
  const buffering = browser({ autoplay: "pending" });
  await buffering.start();
  buffering.video.dispatchEvent(new Event("loadedmetadata"));
  assert.equal(buffering.control("skip").hidden, true);
  assert.equal(buffering.control("skip").disabled, true);
  assert.equal(buffering.heading.hidden, true);

  buffering.video._finishPlay();
  await new Promise(setImmediate);
  assert.equal(buffering.heading.hidden, false);
  assert.equal(buffering.control("skip").hidden, false);
  assert.equal(buffering.control("skip").disabled, true);
  assert.equal(buffering.control("skip").dataset.skipReady, "false");
  assert.equal(buffering.control("skip-label").textContent, "Skip in 5 s");

  buffering.tick(5);
  assert.equal(buffering.control("skip").disabled, false);
  assert.equal(buffering.control("skip").dataset.skipReady, "true");
  assert.equal(buffering.control("skip-label").textContent, "Skip ad");

  const blocked = browser({ autoplay: "blocked" });
  await blocked.start();
  assert.equal(blocked.notices.at(-1), "soplax:preroll:interaction");
  assert.equal(blocked.control("resume").hidden, false);
  assert.equal(blocked.heading.hidden, false);
  assert.equal(blocked.control("skip").hidden, true);
  assert.equal(blocked.video.muted, false);
});

test("mobile autoplay falls back to muted playback without requiring a second play tap", async () => {
  const ui = browser({ autoplay: "muted-only" });
  await ui.start();
  assert.equal(ui.video.muted, true);
  assert.equal(ui.video.defaultMuted, true);
  assert.equal(ui.video.paused, false);
  assert.equal(ui.control("resume").hidden, true);
  assert.equal(ui.notices.at(-1), "soplax:preroll:started");
  assert.equal(ui.control("skip").hidden, false);
  assert.equal(ui.control("skip").disabled, true);
  assert.equal(ui.control("skip-label").textContent, "Skip in 5 s");
});

test("iOS Safari synchronous gesture start primes the ad video and Skip invokes onDone synchronously", async () => {
  let doneCalls = 0;
  const ui = browser({ userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15" });
  const startPromise = ui.window.__soplaxPrerollStart(
    { muted: false, volume: 0.8, onDone: () => { doneCalls += 1; } },
    { fromUserGesture: true },
  );
  // Priming happens synchronously inside the Play tap before VAST resolves.
  assert.equal(ui.video.loads, 1);
  assert.equal(ui.video.playAttempts.length, 1);
  assert.equal(ui.video.playAttempts[0].src, "");
  assert.equal(ui.video.playAttempts[0].muted, true);
  // Premature error events before an ad media file is assigned must be ignored.
  ui.video.dispatchEvent(new Event("error"));
  assert.equal(doneCalls, 0);

  await startPromise;
  assert.equal(ui.video.paused, false);
  assert.equal(ui.video.muted, false);
  assert.equal(ui.control("resume").hidden, true);
  assert.equal(ui.control("skip").hidden, false);
  assert.equal(ui.control("skip-label").textContent, "Skip in 5 s");

  ui.tick(5);
  ui.control("skip").click();
  // Synchronous callback runs immediately during Skip click (before any async postMessage).
  assert.equal(doneCalls, 1);
  assert.equal(ui.calls.filter((call) => call === "skip").length, 1);
});

test("mobile async fallback starts muted directly when iframe was not pre-unlocked", async () => {
  const ui = browser({
    autoplay: "muted-only",
    userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15",
  });
  await ui.start();
  assert.equal(ui.video.playAttempts.length, 1);
  assert.equal(ui.video.playAttempts[0].muted, true);
  assert.equal(ui.video.paused, false);
  assert.equal(ui.control("resume").hidden, true);
});

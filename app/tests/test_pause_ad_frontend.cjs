const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");
const test = require("node:test");

const source = readFileSync(join(__dirname, "../../static/js/pause-ad.js"), "utf8");
const creativeSource = readFileSync(join(__dirname, "../../static/js/pause-creative.js"), "utf8").replace(/^import[^\n]+\n/, "");

function browser() {
  class Element extends EventTarget {
    constructor() {
      super();
      this.dataset = {};
      this.hidden = false;
      this.inert = false;
      this.removed = false;
      this.attributes = new Set();
    }
    hasAttribute(name) { return this.attributes.has(name); }
    remove() { this.removed = true; }
    focus() { this.focused = true; }
  }

  const frames = [];
  const surface = new Element();
  surface.clientHeight = 200;
  surface.append = (frame) => frames.push(frame);
  const playButton = new Element();
  const player = new Element();
  player.dataset.pauseAdFrame = "/ads/pause/";
  player.querySelector = (selector) => selector === "[data-player-play]" ? playButton : null;

  const video = new Element();
  video.parentElement = surface;
  video.closest = () => player;
  video.paused = true;
  video.currentTime = 0;
  video.ended = false;
  video.error = null;

  const document = new Element();
  document.documentElement = { dataset: {} };
  document.getElementById = (id) => id === "my-video" ? video : null;
  document.createElement = () => {
    const frame = new Element();
    frame.messages = [];
    frame.contentWindow = { postMessage: (message, origin) => frame.messages.push({ message, origin }) };
    return frame;
  };
  const window = new Element();
  window.setTimeout = () => 1;
  window.clearTimeout = () => {};

  runInNewContext(source, { document, window, location: { origin: "http://site.example" }, Event });

  function message(type, frame = frames[frames.length - 1]) {
    const event = new Event("message");
    Object.assign(event, {
      origin: "http://site.example",
      source: frame?.contentWindow,
      data: { type: `soplax:pause-ad:${type}` },
    });
    window.dispatchEvent(event);
  }

  return { video, frames, message };
}

test("pause ad cannot be dismissed once shown and only disappears when playback resumes", () => {
  const ui = browser();
  ui.video.paused = false;
  ui.video.dispatchEvent(new Event("playing"));

  ui.video.paused = true;
  ui.video.dispatchEvent(new Event("pause"));
  assert.equal(ui.frames.length, 1);
  assert.equal(ui.frames[0].inert, true);
  assert.equal(ui.frames[0].dataset.ready, undefined);

  ui.message("ready");
  assert.equal(ui.frames[0].inert, false);
  assert.equal(ui.frames[0].dataset.ready, "true");
  assert.equal(ui.frames[0].removed, false);

  // Even if a done message arrives after display, the pause ad stays until playback resumes.
  ui.message("done");
  assert.equal(ui.frames[0].removed, false);

  ui.video.paused = false;
  ui.video.dispatchEvent(new Event("play"));
  assert.equal(ui.frames[0].removed, true);
});

test("pause ad still cleans up its hidden frame when loading fails before ready", () => {
  const ui = browser();
  ui.video.paused = false;
  ui.video.dispatchEvent(new Event("playing"));

  ui.video.paused = true;
  ui.video.dispatchEvent(new Event("pause"));
  assert.equal(ui.frames.length, 1);

  ui.message("done");
  assert.equal(ui.frames[0].removed, true);
});

test("pause creative accepts webp images and survives decode rejections once the image loads", async () => {
  class Element extends EventTarget {
    constructor() { super(); this.attributes = new Map(); this.naturalWidth = 300; this.complete = false; }
    setAttribute(name, value) { this.attributes.set(name, value); }
    hasAttribute(name) { return this.attributes.has(name); }
    set href(value) { this.setAttribute("href", value); }
    get href() { return this.attributes.get("href"); }
    set src(value) {
      this._src = value;
      queueMicrotask(() => {
        this.complete = true;
        this.dispatchEvent(new Event("load"));
      });
    }
    decode() { return Promise.reject(new Error("decode rejected in hidden frame")); }
  }
  const image = new Element();
  const link = new Element();
  link.querySelector = () => image;
  const document = new Element();
  document.body = { dataset: { vastUrl: "https://ads.example/pause-vast" } };
  document.querySelector = () => link;
  const notices = [];
  const window = new Element();
  window.parent = { postMessage: (data) => notices.push(data.type) };
  class VASTClient {
    addURLTemplateFilter() {}
    async get() {
      return {
        ads: [{
          creatives: [{
            type: "nonlinear",
            variations: [{
              type: "image/webp",
              staticResource: "//cdn.ads.example/banner.webp",
              nonlinearClickThroughURLTemplate: "https://advertiser.example/click",
            }],
          }],
        }],
      };
    }
  }
  class VASTTracker {
    on() {}
    trackImpression() {}
    click() {}
  }
  runInNewContext(creativeSource, {
    document, window, VASTClient, VASTTracker, URL, Event,
    location: { origin: "https://site.example", href: "https://site.example/ads/pause/" },
  });
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(notices.at(-1), "soplax:pause-ad:ready");
  assert.equal(link.href, "https://advertiser.example/click");
});

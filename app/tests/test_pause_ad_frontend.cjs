const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");
const test = require("node:test");

const source = readFileSync(join(__dirname, "../../static/js/pause-ad.js"), "utf8");

function browser() {
  class Element extends EventTarget {
    constructor() {
      super();
      this.dataset = {};
      this.hidden = false;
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
  assert.equal(ui.frames[0].hidden, true);

  ui.message("ready");
  assert.equal(ui.frames[0].hidden, false);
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

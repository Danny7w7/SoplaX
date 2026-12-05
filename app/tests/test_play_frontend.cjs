const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../../static/js/play.js"), "utf8");

function browser() {
  class Element extends EventTarget {
    constructor(tag = "div", children = {}) {
      super();
      this.tag = tag;
      this.children = children;
      this.dataset = {};
      this.style = { setProperty() {} };
      this.classList = { remove() {} };
    }
    querySelector(selector) { return this.children[selector] ?? null; }
    closest(selectors) { return selectors.split(/,\s*/).includes(this.tag) ? this : null; }
    setAttribute() {}
    toggleAttribute() {}
    get valueAsNumber() { return Number(this.value); }
  }

  const seek = new Element("input");
  seek.max = "1000";
  const volume = new Element("input");
  volume.stepUp = () => { volume.value = Math.min(100, Math.round(volume.valueAsNumber * 100) + 5) / 100; };
  volume.stepDown = () => { volume.value = Math.max(0, Math.round(volume.valueAsNumber * 100) - 5) / 100; };
  const mute = new Element("button");
  const controls = new Element("div", {
    ".player__seek": seek,
    ".player__preview": new Element("div", { video: new Element("video") }),
    "[data-player-play]": new Element("button", {
      '[data-icon="play"]': new Element(), '[data-icon="pause"]': new Element(),
    }),
    "[data-player-current]": new Element(),
    "[data-player-duration]": new Element(),
    "[data-player-mute]": mute,
    ".player__volume": volume,
    ".player__rate": new Element("select"),
    "[data-player-pip]": new Element("button"),
    "[data-player-fullscreen]": new Element("button"),
  });
  const video = new Element("video");
  Object.assign(video, {
    controls: true, paused: true, currentTime: 0, duration: 40, volume: 0.5, readyState: 4, buffered: { length: 0 },
    play() { this.paused = false; this.dispatchEvent(new Event("play")); return Promise.resolve(); },
    pause() { this.paused = true; this.dispatchEvent(new Event("pause")); },
  });
  const seekFeedback = new Element("span");
  const volumePercent = new Element("span");
  const volumeFeedback = new Element("div", { "[data-player-volume-percent]": volumePercent });
  const player = new Element("div", {
    ".player__controls": controls,
    "[data-player-seek-feedback]": seekFeedback,
    "[data-player-volume-feedback]": volumeFeedback,
  });
  video.closest = () => player;

  const document = new EventTarget();
  const window = new EventTarget();
  let modalOpen = false;
  Object.assign(document, {
    body: new Element("body"), documentElement: new Element("html"),
    getElementById: id => id === "my-video" ? video : null,
    querySelector: selector => selector === "dialog[open]" && modalOpen ? new Element("dialog") : null,
  });
  Object.assign(window, { PointerEvent: class {}, setTimeout() {}, clearTimeout() {} });
  runInNewContext(source, {
    document, window, Element, Event, navigator: { userAgent: "Chromium" },
    CSS: { supports: () => false }, HTMLMediaElement: { HAVE_METADATA: 1 },
  });

  return {
    video, player, controls, seek, volume, mute, seekFeedback, volumeFeedback, volumePercent, document, Element,
    openModal() { modalOpen = true; },
    press(key, target = document.body, options = {}) {
      const event = new Event("keydown", { cancelable: true });
      Object.defineProperty(event, "target", { value: target });
      Object.assign(event, { key, ...options });
      document.dispatchEvent(event);
      return event.defaultPrevented;
    },
  };
}

test("arrows adjust playback when a page link or either player slider has focus", () => {
  const { video, player, press, Element, seek, volume, seekFeedback } = browser();
  const link = new Element("a");
  assert.equal(press("ArrowRight", link), true);
  assert.equal(video.currentTime, 5);
  assert.equal(player.dataset.feedback, "seek");
  assert.equal(player.dataset.seekSide, "right");
  assert.equal(seekFeedback.textContent, "+5 s");
  assert.equal(press("ArrowDown", seek), true);
  assert.equal(video.volume, 0.45);
  assert.equal(press("ArrowLeft", volume), true);
  assert.equal(video.currentTime, 0);
  assert.equal(player.dataset.seekSide, "left");
  assert.equal(seekFeedback.textContent, "−5 s");
  assert.equal(press("ArrowUp", link), true);
  assert.equal(video.volume, 0.5);
});

test("volume feedback shows the resulting level in either direction", () => {
  const { video, player, volume, mute, volumeFeedback, volumePercent, press } = browser();
  video.dispatchEvent(new Event("volumechange"));
  assert.equal(player.dataset.feedback, undefined);

  press("ArrowUp");
  video.dispatchEvent(new Event("volumechange"));
  assert.equal(player.dataset.feedback, "volume");
  assert.equal(volumePercent.textContent, "55%");

  volume.value = "0.2";
  volume.dispatchEvent(new Event("input"));
  video.dispatchEvent(new Event("volumechange"));
  assert.equal(player.dataset.feedback, "volume");
  assert.equal(volumePercent.textContent, "20%");

  mute.dispatchEvent(new Event("click"));
  video.dispatchEvent(new Event("volumechange"));
  assert.equal(volumePercent.textContent, "0%");
  assert.equal(volumeFeedback.dataset.muted, "true");
  mute.dispatchEvent(new Event("click"));
  video.dispatchEvent(new Event("volumechange"));
  assert.equal(volumePercent.textContent, "20%");
  assert.equal(volumeFeedback.dataset.muted, "false");
});

test("Space toggles playback once per press and consults the existing playback gate", () => {
  const { video, press } = browser();
  video.addEventListener("soplax:before-play", event => event.preventDefault(), { once: true });
  assert.equal(press(" "), true);
  assert.equal(video.paused, true);
  assert.equal(press(" "), true);
  assert.equal(video.paused, false);
  assert.equal(press(" ", undefined, { repeat: true }), true);
  assert.equal(video.paused, false);
  assert.equal(press(" "), true);
  assert.equal(video.paused, true);
});

test("form fields, dialogs and playback restrictions keep their keyboard handling", () => {
  const { video, document, controls, press, Element, openModal } = browser();
  const editable = new Element();
  editable.isContentEditable = true;
  for (const control of [new Element("input"), new Element("select"), editable]) {
    assert.equal(press("ArrowDown", control), false);
    assert.equal(press(" ", control), false);
  }
  assert.equal(press(" ", new Element("button")), false);
  assert.equal(press(" ", undefined, { shiftKey: true }), false);
  controls.inert = true;
  assert.equal(press(" "), false);
  controls.inert = false;
  document.documentElement.dataset.accessBlocked = "true";
  assert.equal(press("ArrowDown"), false);
  delete document.documentElement.dataset.accessBlocked;
  openModal();
  assert.equal(press("ArrowRight"), false);
  assert.equal(press(" "), false);
  assert.equal(video.currentTime, 0);
  assert.equal(video.volume, 0.5);
  assert.equal(video.paused, true);
});

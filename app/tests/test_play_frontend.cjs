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
    matches() { return false; }
    focus() {}
    getBoundingClientRect() { return { left: 0, top: 0, width: 400, height: 225, right: 400, bottom: 225 }; }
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
  let now = 1_000;
  let nextTimerId = 1;
  const timers = new Map();
  Object.assign(document, {
    body: new Element("body"), documentElement: new Element("html"),
    getElementById: id => id === "my-video" ? video : null,
    querySelector: selector => selector === "dialog[open]" && modalOpen ? new Element("dialog") : null,
  });
  Object.assign(window, {
    PointerEvent: class {},
    setTimeout(handler, delay = 0) {
      const id = nextTimerId++;
      timers.set(id, { at: now + Math.max(0, Number(delay) || 0), handler });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
  });
  runInNewContext(source, {
    document, window, Element, Event, navigator: { userAgent: "Chromium" },
    CSS: { supports: () => false }, HTMLMediaElement: { HAVE_METADATA: 1 },
    performance: { now: () => now },
    getComputedStyle: () => ({ transitionDuration: "0.2s" }),
  });

  function advance(ms) {
    const target = now + ms;
    while (true) {
      let nextId = null;
      let nextTimer = null;
      for (const [id, entry] of timers) {
        if (entry.at <= target && (!nextTimer || entry.at < nextTimer.at)) {
          nextId = id;
          nextTimer = entry;
        }
      }
      if (!nextTimer) break;
      timers.delete(nextId);
      now = nextTimer.at;
      nextTimer.handler();
    }
    now = target;
  }

  function pointerEvent(type, target, props = {}) {
    const event = new Event(type, { cancelable: true });
    Object.defineProperty(event, "target", { value: target });
    Object.assign(event, { pointerId: 1, pointerType: "touch", isPrimary: true, clientX: 300, clientY: 100, ...props });
    return event;
  }

  function tapVideo(clientX = 300, {
    clickPointerType = "mouse",
    phantomMouseMove = false,
    holdMs = 40,
    moveX = 0,
    moveY = 0,
  } = {}) {
    const down = pointerEvent("pointerdown", video, { clientX, clientY: 100 });
    document.dispatchEvent(down);
    video.dispatchEvent(down);
    if (moveX || moveY) {
      video.dispatchEvent(pointerEvent("pointermove", video, { clientX: clientX + moveX, clientY: 100 + moveY }));
    }
    advance(holdMs);
    const up = pointerEvent("pointerup", video, { clientX: clientX + moveX, clientY: 100 + moveY });
    video.dispatchEvent(up);
    document.dispatchEvent(up);
    if (phantomMouseMove) {
      player.dispatchEvent(pointerEvent("pointermove", video, { pointerType: "mouse", clientX, clientY: 100 }));
    }
    if (clickPointerType !== null) {
      const click = new Event("click", { cancelable: true });
      Object.defineProperty(click, "target", { value: video });
      Object.assign(click, { pointerType: clickPointerType, detail: 1 });
      video.dispatchEvent(click);
    }
  }

  function clickVideo(pointerType = "mouse") {
    const down = pointerEvent("pointerdown", video, { pointerType });
    document.dispatchEvent(down);
    video.dispatchEvent(down);
    const up = pointerEvent("pointerup", video, { pointerType });
    video.dispatchEvent(up);
    document.dispatchEvent(up);
    const click = new Event("click", { cancelable: true });
    Object.defineProperty(click, "target", { value: video });
    Object.assign(click, { pointerType, detail: 1 });
    video.dispatchEvent(click);
  }

  return {
    video, player, controls, seek, volume, mute, seekFeedback, volumeFeedback, volumePercent, document, Element,
    advance, tapVideo, clickVideo,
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

test("touch tap while paused resumes immediately without re-pausing on synthetic mouse clicks", () => {
  const { video, player, tapVideo, advance } = browser();
  assert.equal(video.paused, true);
  assert.equal(player.dataset.controls, "shown");

  // Reproduces WebKit mobile behavior where a touch tap synthesizes a click with pointerType: "mouse".
  tapVideo(320, { clickPointerType: "mouse", phantomMouseMove: true });
  assert.equal(video.paused, false);

  advance(1000);
  assert.equal(video.paused, false);
});

test("accidental rapid second touch tap right after resuming from pause does not re-pause", () => {
  const { video, tapVideo, advance } = browser();
  tapVideo(320, { clickPointerType: "touch" });
  assert.equal(video.paused, false);

  advance(120);
  tapVideo(320, { clickPointerType: "touch" });
  advance(1000);
  assert.equal(video.paused, false);
});

test("multi-tap touch seeking chains skips and switches direction without pausing", () => {
  const { video, player, seekFeedback, tapVideo, advance } = browser();
  video.duration = 120;
  video.currentTime = 20;
  video.play();
  advance(2600);
  assert.equal(player.dataset.controls, "hidden");

  // 3 rapid taps on the right: +10 s on tap 2, +20 s on tap 3, never pausing on the odd tap.
  tapVideo(320, { clickPointerType: "mouse" });
  advance(150);
  tapVideo(320, { clickPointerType: "mouse" });
  assert.equal(video.currentTime, 30);
  assert.equal(seekFeedback.textContent, "+10 s");
  assert.equal(video.paused, false);

  advance(250);
  tapVideo(320, { clickPointerType: "mouse" });
  assert.equal(video.currentTime, 40);
  assert.equal(seekFeedback.textContent, "+20 s");
  assert.equal(video.paused, false);

  // Switching to the left side while the seek combo is active never pauses.
  advance(250);
  tapVideo(80, { clickPointerType: "mouse" });
  assert.equal(video.paused, false);
  advance(150);
  tapVideo(80, { clickPointerType: "mouse" });
  assert.equal(video.currentTime, 30);
  assert.equal(seekFeedback.textContent, "−10 s");
  assert.equal(video.paused, false);

  advance(1000);
  assert.equal(video.paused, false);
});

test("single touch tap shows hidden controls, pauses when shown, and mouse click still toggles immediately", () => {
  const { video, player, tapVideo, clickVideo, advance } = browser();
  video.play();
  advance(2600);
  assert.equal(player.dataset.controls, "hidden");

  tapVideo(300, { clickPointerType: "touch" });
  assert.equal(player.dataset.controls, "shown");
  advance(1000);
  assert.equal(video.paused, false);

  tapVideo(300, { clickPointerType: "touch" });
  assert.equal(video.paused, false);
  advance(350);
  assert.equal(video.paused, true);

  advance(800);
  clickVideo("mouse");
  assert.equal(video.paused, false);
  clickVideo("mouse");
  assert.equal(video.paused, true);
});

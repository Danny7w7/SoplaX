// Run with: node --test app/tests/test_video_previews_frontend.cjs
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../../static/js/app.js"), "utf8");

class Element {
  constructor(tag = "div", parent = null) {
    this.tag = tag;
    this.parent = parent;
    this.listeners = new Map();
    this.children = [];
    this.dataset = {};
    this.attributes = new Map();
    const classes = new Set();
    this.classList = { add: (name) => classes.add(name), remove: (name) => classes.delete(name), contains: (name) => classes.has(name) };
    this.style = { setProperty() {} };
    this.rect = { top: 100, bottom: 300, left: 10, right: 370 };
  }
  addEventListener(type, handler, options) {
    const handlers = this.listeners.get(type) || [];
    handlers.push({ handler, options });
    this.listeners.set(type, handlers);
  }
  emit(type, properties = {}) {
    const event = { target: this, detail: 1, defaultPrevented: false, ...properties };
    for (const { handler, options } of this.listeners.get(type) || []) {
      event.preventDefault = () => {
        assert.notEqual(options?.passive, true, "Native touch scrolling must not be canceled");
        event.defaultPrevented = true;
      };
      handler(event);
    }
    return event;
  }
  closest(selector) {
    if (selector === "[data-preview-src]" && this.dataset.previewSrc) return this;
    if (selector === "a[href]" && this.tag === "a") return this;
    return this.parent?.closest(selector) || null;
  }
  contains(element) { return element === this || Boolean(element && this.contains(element.parent)); }
  setAttribute(name, value) { this.attributes.set(name, value); }
  removeAttribute(name) { this.attributes.delete(name); if (name === "src") this.src = ""; }
  append(...elements) { elements.forEach((element) => { element.parent = this; this.children.push(element); }); }
  remove() { this.removed = true; this.parent.children = this.parent.children.filter((child) => child !== this); }
  getBoundingClientRect() { return this.rect; }
}

function browser(options = {}) {
  const document = new Element();
  document.documentElement = { dataset: { ...(options.blocked ? { accessBlocked: "true" } : {}), ...(options.sfw ? { sfw: "true" } : {}) } };
  document.querySelector = document.getElementById = () => null;
  document.querySelectorAll = () => [];
  const videos = [];
  document.createElement = (tag) => {
    const element = new Element(tag);
    if (tag === "video") {
      element.pause = () => { element.paused = true; };
      element.load = () => { element.unloaded = true; };
      element.play = () => {
        if (options.rejectPlay) return Promise.reject(new Error("Playback unavailable"));
        element.emit("playing");
        return Promise.resolve();
      };
      videos.push(element);
    }
    return element;
  };
  const window = new Element();
  window.innerWidth = 390;
  window.innerHeight = 844;
  const timers = new Map();
  const frames = new Map();
  let serial = 0;
  let now = 0;
  window.setTimeout = (handler, delay) => { const id = ++serial; timers.set(id, { handler, at: now + delay }); return id; };
  window.clearTimeout = (id) => timers.delete(id);
  window.requestAnimationFrame = (handler) => { const id = ++serial; frames.set(id, handler); return id; };
  window.cancelAnimationFrame = (id) => frames.delete(id);
  const reducedMotion = new Element();
  reducedMotion.matches = Boolean(options.reducedMotion);
  window.matchMedia = (query) => query.includes("reduced-motion") ? reducedMotion : { matches: options.mouse !== false };
  const observers = [];
  class Observer {
    constructor(callback) { this.callback = callback; this.hosts = new Set(); observers.push(this); }
    observe(host) { this.hosts.add(host); }
    unobserve(host) { this.hosts.delete(host); }
  }
  const navigator = { connection: { saveData: Boolean(options.saveData) } };
  const context = { document, window, navigator, Date: { now: () => now } };
  if (!options.noObserver) context.IntersectionObserver = Observer;
  runInNewContext(source, context);
  const card = (name = "one") => {
    const link = new Element("a");
    const host = new Element("div", link);
    host.dataset.previewSrc = `/media/previews/${name}.mp4`;
    return { link, host, image: new Element("img", host) };
  };
  const touch = (card, x = 100, y = 200, identifier = 1) => ({ identifier, clientX: x, clientY: y, target: card.image });
  const start = (card, x = 100, y = 200) => document.emit("touchstart", { target: card.image, touches: [touch(card, x, y)] });
  const move = (card, x = 140, y = 200) => document.emit("touchmove", { target: card.image, touches: [touch(card, x, y)] });
  const end = (card) => document.emit("touchend", { target: card.image, touches: [], changedTouches: [touch(card)] });
  return {
    document, window, videos, frames, observers, reducedMotion, navigator, card, touch, start, move, end,
    click: (card, properties = {}) => document.emit("click", { target: card.image, pointerType: "touch", ...properties }),
    advance(milliseconds) {
      now += milliseconds;
      for (const [id, timer] of [...timers]) if (timer.at <= now) { timers.delete(id); timer.handler(); }
    },
    leave(host) { observers.forEach((observer) => observer.callback([{ target: host, isIntersecting: false }])); },
  };
}

test("a tap and small finger movements keep normal navigation without loading a preview", () => {
  const ui = browser(); const card = ui.card();
  ui.start(card); ui.move(card, 106, 205); ui.end(card);
  assert.equal(ui.videos.length, 0);
  assert.equal(ui.click(card).defaultPrevented, false);
});

test("thumbnails without a preview remain ordinary links", () => {
  const ui = browser(); const card = ui.card();
  delete card.host.dataset.previewSrc;
  ui.start(card); ui.move(card); ui.end(card);
  assert.equal(ui.videos.length, 0);
  assert.equal(ui.click(card).defaultPrevented, false);
});

for (const [direction, x, y] of [["horizontal", 140, 200], ["vertical", 100, 160]]) {
  test(`${direction} dragging immediately starts a silent inline preview without canceling scroll`, () => {
    const ui = browser({ mouse: false }); const card = ui.card();
    assert.equal(ui.start(card).defaultPrevented, false);
    assert.equal(ui.move(card, x, y).defaultPrevented, false);
    assert.equal(ui.videos.length, 1);
    const video = ui.videos[0];
    assert.equal(video.src, card.host.dataset.previewSrc);
    assert.equal(video.muted && video.defaultMuted && video.loop && video.playsInline, true);
    assert.equal(card.host.classList.contains("is-previewing"), true);
    for (const type of ["touchstart", "touchmove", "touchend", "touchcancel"]) {
      assert.ok(ui.document.listeners.get(type).every(({ options }) => options.passive));
    }
  });
}

test("lifting the finger and pointer cancellation for native scrolling keep the preview playing", () => {
  const ui = browser(); const card = ui.card();
  ui.start(card); ui.move(card);
  ui.document.emit("pointercancel", { pointerType: "touch", target: card.image });
  ui.document.emit("pointerout", { pointerType: "touch", target: card.image, relatedTarget: null });
  ui.end(card);
  assert.equal(ui.videos[0].paused, undefined);
  assert.equal(card.host.classList.contains("is-previewing"), true);
});

test("only the accidental click following a drag is suppressed; the next deliberate tap opens normally", () => {
  const ui = browser(); const card = ui.card();
  ui.start(card); ui.move(card); ui.advance(2000); ui.end(card);
  assert.equal(ui.click(card).defaultPrevented, true);
  ui.start(card); ui.end(card);
  assert.equal(ui.click(card).defaultPrevented, false);
});

test("keyboard, mouse, unrelated links and expired synthetic clicks retain navigation", () => {
  for (const properties of [{ detail: 0 }, { pointerType: "mouse" }, { expired: true }, { other: true }]) {
    const ui = browser(); const card = ui.card();
    ui.start(card); ui.move(card); ui.end(card);
    if (properties.expired) ui.advance(1000);
    assert.equal(ui.click(properties.other ? ui.card("other") : card, properties).defaultPrevented, false);
  }
});

test("another drag replaces the active preview once and releases its media and animation resources", () => {
  const ui = browser(); const first = ui.card(); const second = ui.card("two");
  ui.start(first); ui.move(first); ui.end(first);
  ui.start(second); ui.move(second); ui.move(second, 170, 200);
  assert.equal(ui.videos.length, 2);
  assert.equal(ui.videos[0].paused && ui.videos[0].unloaded && ui.videos[0].removed, true);
  assert.equal(ui.videos[0].src, "");
  assert.equal(first.host.children.length, 0);
  assert.equal(ui.frames.size, 1);
});

test("another gesture on the same thumbnail does not download or restart its preview", () => {
  const ui = browser(); const card = ui.card();
  ui.start(card); ui.move(card); ui.end(card);
  ui.start(card); ui.move(card); ui.end(card);
  assert.equal(ui.videos.length, 1);
  assert.equal(ui.videos[0].removed, undefined);
});

test("leaving the viewport stops playback and the same ongoing gesture cannot restart it", () => {
  const ui = browser(); const card = ui.card();
  ui.start(card); ui.move(card); ui.leave(card.host); ui.move(card, 180, 200);
  assert.equal(ui.videos.length, 1);
  assert.equal(ui.videos[0].removed, true);
  assert.equal(ui.frames.size, 0);
  assert.equal(card.host.children.length, 0);
});

test("offscreen thumbnails are not loaded, including the scroll fallback without IntersectionObserver", () => {
  const ui = browser({ noObserver: true }); const card = ui.card();
  ui.start(card); ui.move(card);
  card.host.rect = { top: -300, bottom: -100, left: 10, right: 370 };
  ui.window.emit("scroll");
  assert.equal(ui.videos[0].removed, true);
  ui.start(card); ui.move(card);
  assert.equal(ui.videos.length, 1);
});

test("canceled and multitouch gestures do not trigger a preview", () => {
  const ui = browser(); const card = ui.card();
  ui.start(card);
  ui.document.emit("touchcancel", { touches: [], changedTouches: [ui.touch(card)] });
  ui.move(card);
  ui.document.emit("touchstart", { target: card.image, touches: [ui.touch(card), ui.touch(card, 180, 200, 2)] });
  ui.move(card);
  assert.equal(ui.videos.length, 0);
});

for (const option of ["sfw", "blocked", "reducedMotion", "saveData"]) {
  test(`${option} prevents loading previews and preserves the link`, () => {
    const ui = browser({ [option]: true }); const card = ui.card();
    ui.start(card); ui.move(card); ui.end(card);
    assert.equal(ui.videos.length, 0);
    assert.equal(ui.click(card).defaultPrevented, false);
  });
}

for (const type of ["visibilitychange", "pagehide", "soplax:access-blocked"]) {
  test(`${type} releases playback and clears a pending touch gesture`, () => {
    const ui = browser(); const card = ui.card();
    ui.start(card); ui.move(card);
    ui.start(card);
    ui.document.hidden = true;
    (type === "pagehide" ? ui.window : ui.document).emit(type);
    ui.document.hidden = false;
    ui.move(card);
    assert.equal(ui.videos.length, 1);
    assert.equal(ui.videos[0].removed, true);
  });
}

test("a failed play request gracefully restores the thumbnail", async () => {
  const ui = browser({ rejectPlay: true }); const card = ui.card();
  ui.start(card); ui.move(card);
  assert.equal(ui.videos.length, 1);
  await Promise.resolve();
  assert.equal(card.host.classList.contains("is-previewing"), false);
  assert.equal(card.host.children.length, 0);
});

test("a media error restores the thumbnail and releases the failed file", () => {
  const ui = browser(); const card = ui.card();
  ui.start(card); ui.move(card); ui.videos[0].emit("error");
  assert.equal(card.host.children.length, 0);
  assert.equal(ui.videos[0].unloaded, true);
  assert.equal(ui.frames.size, 0);
});

test("enabling reduced motion immediately stops an active preview", () => {
  const ui = browser(); const card = ui.card();
  ui.start(card); ui.move(card);
  ui.reducedMotion.matches = true;
  ui.reducedMotion.emit("change");
  assert.equal(card.host.children.length, 0);
  ui.start(card); ui.move(card);
  assert.equal(ui.videos.length, 1);
});

test("desktop hover keeps its one-second delay and stops when the mouse leaves", () => {
  const ui = browser(); const card = ui.card();
  ui.document.emit("pointerover", { target: card.image, pointerType: "mouse" });
  ui.advance(999); assert.equal(ui.videos.length, 0);
  ui.advance(1); assert.equal(ui.videos.length, 1);
  ui.document.emit("pointerout", { target: card.image, pointerType: "mouse", relatedTarget: null });
  assert.equal(ui.videos[0].removed, true);
});

test("a touch drag supersedes a pending mouse hover without starting a second preview later", () => {
  const ui = browser(); const card = ui.card();
  ui.document.emit("pointerover", { target: card.image, pointerType: "mouse" });
  ui.start(card); ui.move(card); ui.advance(1000);
  assert.equal(ui.videos.length, 1);
  ui.document.emit("pointerout", { target: card.image, pointerType: "mouse", relatedTarget: null });
  assert.equal(ui.videos[0].removed, undefined);
});

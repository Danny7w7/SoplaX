const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");
const test = require("node:test");
const adapter = readFileSync(join(__dirname, "../../static/js/vendor/exoclick-popunder-21/popunder.js"), "utf8").replace("export function", "function");
const loader = readFileSync(join(__dirname, "../../static/js/popunder.js"), "utf8").replace(/^import[^\n]+\n/, "");

function browser({ age = false, mobile = false, coarsePointer = false, blocked = false, popupBlocked = false, lastPop = 0, lastPre = 0, cookieCap = false, storageDenied = false, localHttp = false } = {}) {
  let now = 2_000_000;
  const listeners = new Map();
  class Element {
    constructor(parent = null) {
      this.parentNode = parent; this.listeners = new Map(); this.attrs = new Map(); this.dataset = {};
      this.nodeType = 1; this.nodeName = "DIV"; this.hidden = true; this.classes = new Set();
      this.classList = { toggle: (name, force) => force ? this.classes.add(name) : this.classes.delete(name), remove: (name) => this.classes.delete(name) };
    }
    addEventListener(type, callback) { const list = this.listeners.get(type) || []; list.push(callback); this.listeners.set(type, list); }
    emit(type, fields = {}) {
      const event = { type, target: this, button: 0, detail: 1, isTrusted: true, screenX: 100, screenY: 100, clientX: 100, clientY: 100, ...fields, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, stopImmediatePropagation() {} };
      for (const callback of this.listeners.get(type) || []) callback(event);
      return event;
    }
    dispatchEvent(event) { for (const callback of this.listeners.get(event.type) || []) callback(event); return true; }
    getAttribute(name) { return this.attrs.get(name) || null; }
    closest(selector) {
      if (selector === "[data-popunder-trigger]" && [thumbnail, heroPoster, heroButton].includes(this)) return this;
      if (selector.startsWith(".") && this.classes.has(selector.slice(1))) return this;
      return this.parentNode?.closest(selector) || null;
    }
    contains(element) { return element === this || Boolean(element?.parentNode && this.contains(element.parentNode)); }
  }
  const catalog = new Element();
  catalog.dataset = { popunderZone: "6116456", popunderPeriod: "30", popunderClass: "soplax-popunder-trigger" };
  const link = new Element(catalog); link.nodeName = "A"; link.attrs.set("href", "https://site.example/videos/qa-1/");
  const thumbnail = new Element(link); const image = new Element(thumbnail); image.nodeName = "IMG";
  const hero = new Element();
  const heroPoster = new Element(hero); heroPoster.nodeName = "A"; heroPoster.attrs.set("href", "https://site.example/videos/featured/");
  const heroImage = new Element(heroPoster); heroImage.nodeName = "IMG";
  const heroButton = new Element(hero); heroButton.nodeName = "A"; heroButton.attrs.set("href", "https://site.example/videos/featured/");
  const heroButtonIcon = new Element(heroButton);
  const heroNotice = new Element();
  const ageGate = new Element(); ageGate.isConnected = age;
  const window = new Element(); window.navigator = { userAgent: mobile ? "iPhone Safari" : "Mozilla/5.0 Chrome/142.0 Safari/537.36", vendor: "Google Inc." };
  const media = new Element(); media.matches = !coarsePointer;
  window.matchMedia = () => media;
  const opens = []; const redirects = []; const requests = [];
  window.open = (url, target) => { opens.push({ url, target }); return popupBlocked ? null : { opener: window }; };
  window.location = { protocol: localHttp ? "http:" : "https:", href: `${localHttp ? "http" : "https"}://site.example/`, assign: (url) => redirects.push(url) };
  const timers = new Map(); let timerId = 0;
  window.setTimeout = (callback, delay) => { const id = ++timerId; timers.set(id, { callback, at: now + delay }); return id; };
  window.clearTimeout = (id) => timers.delete(id);
  const document = new Element(); document.documentElement = new Element();
  document.documentElement.dataset = { accessBlocked: String(blocked) };
  document.documentElement.clientWidth = 1440; document.documentElement.clientHeight = 900;
  document.querySelectorAll = (selector) => selector === "[data-popunder-trigger]" ? [thumbnail, heroPoster, heroButton] : selector === "[data-popunder-notice]" ? [heroNotice] : [];
  document.querySelector = () => catalog;
  document.getElementById = () => ageGate.isConnected ? ageGate : null;
  document.location = window.location; document.URL = window.location.href; document.compatMode = "CSS1Compat";
  const jar = new Map(cookieCap ? [["zone-cap-6116456", { value: "1%3B2000", expires: now + 30 * 60_000 }]] : []);
  Object.defineProperty(document, "cookie", {
    get() { for (const [key, entry] of jar) if (entry.expires <= now) jar.delete(key); return [...jar].map(([key, entry]) => `${key}=${entry.value}`).join("; "); },
    set(text) { const [pair, ...attrs] = text.split(";"); const index = pair.indexOf("="); const expiry = attrs.find((attr) => attr.trim().startsWith("expires=")); jar.set(pair.slice(0, index), { value: pair.slice(index + 1), expires: expiry ? Date.parse(expiry.trim().slice(8)) : Infinity }); },
  });
  const stored = new Map();
  if (lastPop) stored.set("soplax:popunder:last-open", String(lastPop));
  if (lastPre) stored.set("soplax:preroll:last-start", String(lastPre));
  const storage = { getItem(key) { if (storageDenied) throw new Error("denied"); return stored.get(key) || null; }, setItem(key, value) { if (storageDenied) throw new Error("denied"); stored.set(key, value); } };
  class Clock extends Date { constructor(...args) { super(...(args.length ? args : [now])); } static now() { return now; } }
  const observers = [];
  class XHR {
    static DONE = 4;
    open(method, url) { this.url = url; }
    send() { requests.push(this.url); this.readyState = 4; this.status = 200; this.responseText = "0"; this.onreadystatechange(); }
    getResponseHeader() { return null; }
  }
  runInNewContext(adapter + "\n" + loader, { window, self: window, top: window, document, navigator: window.navigator, localStorage: storage, Date: Clock, XMLHttpRequest: XHR, Promise, CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } }, MutationObserver: class { constructor(callback) { observers.push(callback); } observe() {} disconnect() {} }, setTimeout: window.setTimeout, atob, btoa, console });
  return {
    opens, redirects, requests, stored, heroNotice, window, document, thumbnail,
    click(properties = {}) { return window.emit("click", { target: image, ...properties }); },
    clickHeroPoster(properties = {}) { return window.emit("click", { target: heroImage, ...properties }); },
    clickHeroButton(properties = {}) { return window.emit("click", { target: heroButtonIcon, ...properties }); },
    mouseDown() { return window.emit("mousedown", { target: image }); },
    acceptAge() { ageGate.isConnected = false; observers.forEach((callback) => callback()); },
    advance(milliseconds) { now += milliseconds; for (const [id, timer] of [...timers]) if (timer.at <= now) { timers.delete(id); timer.callback(); } },
  };
}

test("desktop initializes after age acceptance and only a real thumbnail click opens one video and one ad", () => {
  const ui = browser({ age: true });
  assert.equal(ui.requests.length, 0); assert.equal(ui.heroNotice.hidden, true);
  ui.acceptAge(); assert.equal(ui.requests.length, 1);
  assert.equal(ui.heroNotice.hidden, false);
  ui.mouseDown(); assert.equal(ui.opens.length, 0); ui.advance(0);
  const click = ui.click(); ui.advance(0);
  assert.equal(click.defaultPrevented, true);
  assert.deepEqual(ui.opens, [{ url: "https://site.example/videos/qa-1/", target: "_blank" }]);
  assert.equal(ui.redirects.length, 1);
  const adURL = new URL(ui.redirects[0]);
  assert.equal(adURL.origin, "https://s.pemsrv.com"); assert.equal(adURL.searchParams.get("idzone"), "6116456");
  assert.equal(adURL.searchParams.get("cookieconsent"), "false");
  assert.equal(ui.document.cookie, "", "ad delivery must not manufacture cookie consent");
  assert.equal(ui.stored.has("soplax:popunder:last-open"), true);
  assert.equal(ui.stored.has("soplax:preroll:last-start"), false);
  assert.equal(ui.heroNotice.hidden, true);
});

test("blocked new tabs preserve normal link navigation without recording a display or redirecting", () => {
  const ui = browser({ popupBlocked: true }); const event = ui.click(); ui.advance(0);
  assert.equal(event.defaultPrevented, undefined); assert.equal(ui.redirects.length, 0);
  assert.equal(ui.stored.size, 0); assert.equal(ui.document.cookie, "");
});

test("the featured image and Play button open the featured video and share the catalog cap", () => {
  for (const action of ["clickHeroPoster", "clickHeroButton"]) {
    const ui = browser();
    assert.equal(ui.heroNotice.hidden, false);
    const click = ui[action](); ui.advance(0);
    assert.equal(click.defaultPrevented, true);
    assert.deepEqual(ui.opens, [{ url: "https://site.example/videos/featured/", target: "_blank" }]);
    assert.equal(ui.redirects.length, 1);
    assert.equal(new URL(ui.redirects[0]).searchParams.get("idzone"), "6116456");
    assert.equal(ui.heroNotice.hidden, true);
    ui.advance(1001); ui.click(); ui[action](); ui.advance(0);
    assert.equal(ui.opens.length, 1); assert.equal(ui.redirects.length, 1);
  }
});

test("HTTP development pages still request and open the advertiser over HTTPS", () => {
  const ui = browser({ localHttp: true }); ui.click(); ui.advance(0);
  assert.ok(ui.requests[0].startsWith("https://s.pemsrv.com/"));
  assert.ok(ui.redirects[0].startsWith("https://s.pemsrv.com/"));
});

test("mobile, coarse pointer devices, blocked access and capped popunders never initialize the provider", () => {
  for (const options of [{ mobile: true }, { coarsePointer: true }, { blocked: true }, { lastPop: 1_999_000 }, { cookieCap: true }]) {
    const ui = browser(options); ui.click(); ui.clickHeroPoster(); ui.clickHeroButton(); ui.advance(0);
    assert.equal(ui.requests.length, 0); assert.equal(ui.opens.length, 0);
  }
});

test("popunder delivery does not read or change the pre-roll frequency", () => {
  const ui = browser({ lastPre: 1_999_000 }); ui.click(); ui.advance(0);
  assert.equal(ui.opens.length, 1);
  assert.equal(ui.stored.get("soplax:preroll:last-start"), "1999000");
});

test("modified, keyboard and synthetic clicks retain normal navigation without popunders", () => {
  for (const fields of [{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { altKey: true }, { detail: 0 }, { isTrusted: false }, { button: 1 }]) {
    for (const action of ["click", "clickHeroPoster", "clickHeroButton"]) {
      const ui = browser(); const event = ui[action](fields); ui.advance(0);
      assert.equal(event.defaultPrevented, undefined); assert.equal(ui.opens.length, 0);
    }
  }
  const ui = browser(); ui.window.emit("click", { target: new (class { closest() { return null; } })() });
  assert.equal(ui.opens.length, 0);
});

test("the 30-minute cap survives page changes and the in-page cap works without storage", () => {
  const ui = browser(); ui.click(); ui.advance(0); ui.advance(1001); ui.click();
  assert.equal(ui.opens.length, 1);
  ui.advance(30 * 60_000); ui.click(); ui.advance(0);
  assert.equal(ui.opens.length, 2);
  const denied = browser({ storageDenied: true }); denied.click(); denied.advance(1001); denied.click();
  assert.equal(denied.opens.length, 1);
  assert.equal(denied.document.cookie, "");
  denied.advance(30 * 60_000); denied.click(); denied.advance(0);
  assert.equal(denied.opens.length, 2);
});

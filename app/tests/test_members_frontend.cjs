const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../../static/js/members.js"), "utf8");

function makeEl(tag, { attrs = {}, dataset = {}, text = "", value = "" } = {}) {
  const target = new EventTarget();
  const classes = new Set();
  const attributes = new Map(Object.entries(attrs));
  let hidden = Boolean(attrs.hidden);
  return Object.assign(target, {
    tagName: tag.toUpperCase(),
    dataset: { ...dataset },
    textContent: text,
    value,
    href: attrs.href || "",
    isConnected: true,
    focused: false,
    open: false,
    children: [],
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      toggle: (c, force) => (force === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (force ? classes.add(c) : classes.delete(c))),
      contains: (c) => classes.has(c),
    },
    get hidden() { return hidden; },
    set hidden(v) { hidden = Boolean(v); },
    getAttribute: (name) => attributes.get(name) ?? null,
    setAttribute: (name, val) => { attributes.set(name, String(val)); },
    removeAttribute: (name) => { attributes.delete(name); },
    hasAttribute: (name) => attributes.has(name),
    toggleAttribute: (name, force) => {
      const next = force === undefined ? !attributes.has(name) : Boolean(force);
      if (next) attributes.set(name, "");
      else attributes.delete(name);
      return next;
    },
    focus() { this.focused = true; },
    closest: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
  });
}

test("guest contextual modal populates dynamic title, lead and next URLs", () => {
  const document = new EventTarget();
  const window = new EventTarget();
  const titleEl = makeEl("h2", { text: "Default title" });
  const leadEl = makeEl("p", { text: "Default lead" });
  const registerLink = makeEl("a", { attrs: { href: "/register/" } });
  const loginLink = makeEl("a", { attrs: { href: "/login/" } });
  const closeBtn = makeEl("button");
  const modal = makeEl("dialog");
  modal.showModal = () => { modal.open = true; };
  modal.close = () => { modal.open = false; modal.dispatchEvent(new Event("close")); };
  modal.querySelector = (sel) => ({
    "[data-member-modal-title]": titleEl,
    "[data-member-modal-lead]": leadEl,
    "[data-member-modal-register]": registerLink,
    "[data-member-modal-login]": loginLink,
    "[data-member-modal-close]": closeBtn,
  }[sel] || null);

  Object.assign(document, {
    getElementById: (id) => (id === "member-modal" ? modal : null),
    querySelector: () => null,
    querySelectorAll: () => [],
    documentElement: { dataset: {} },
  });

  runInNewContext(source, { document, window, URLSearchParams, FormData: class {}, performance: { now: () => 0 } });

  const trigger = makeEl("a", {
    dataset: {
      promptTitle: "Save this video for later",
      promptLead: "Keep your private list.",
      registerUrl: "/en/register/?next=%2Fen%2Fwatch%2Fclip-1%2F",
      loginUrl: "/en/accounts/login/?next=%2Fen%2Fwatch%2Fclip-1%2F",
    },
  });
  trigger.closest = (sel) => (sel === "[data-member-prompt]" ? trigger : null);

  let prevented = false;
  const clickEvent = new Event("click");
  Object.defineProperty(clickEvent, "target", { value: trigger });
  clickEvent.preventDefault = () => { prevented = true; };
  document.dispatchEvent(clickEvent);

  assert.equal(prevented, true);
  assert.equal(modal.open, true);
  assert.equal(titleEl.textContent, "Save this video for later");
  assert.equal(leadEl.textContent, "Keep your private list.");
  assert.equal(registerLink.href, "/en/register/?next=%2Fen%2Fwatch%2Fclip-1%2F");
  assert.equal(loginLink.href, "/en/accounts/login/?next=%2Fen%2Fwatch%2Fclip-1%2F");

  closeBtn.dispatchEvent(new Event("click"));
  assert.equal(modal.open, false);
  assert.equal(trigger.focused, true);
});

test("video resume and throttled progress sync respect preroll, pause and restart", () => {
  const document = new EventTarget();
  const window = new EventTarget();
  let clock = 0;
  let prerollActive = true;
  const requests = [];

  const video = new EventTarget();
  Object.assign(video, {
    currentTime: 0,
    duration: 300,
    playbackRate: 1,
    readyState: 0,
    paused: false,
    seeking: false,
    error: null,
  });

  const player = makeEl("div", {
    dataset: { progressUrl: "/videos/7/progreso/", resumeSeconds: "120" },
  });
  player.hasAttribute = (attr) => attr === "data-preroll-active" && prerollActive;
  video.closest = (sel) => (sel === ".player" ? player : null);

  const resumeBanner = makeEl("div", { attrs: { hidden: true } });
  const restartButton = makeEl("button");
  const csrfInput = { value: "csrf-token-123" };

  Object.assign(document, {
    getElementById: (id) => (id === "my-video" ? video : null),
    querySelector: (sel) => {
      if (sel === "[data-resume-banner]") return resumeBanner;
      if (sel === "[data-resume-restart]") return restartButton;
      if (sel.includes("csrfmiddlewaretoken")) return csrfInput;
      return null;
    },
    querySelectorAll: () => [],
    documentElement: { dataset: {} },
  });

  runInNewContext(source, {
    document,
    window,
    URLSearchParams,
    FormData: class {},
    performance: { now: () => clock },
    fetch: async (url, options) => {
      requests.push([url, options.body.get("posicion_segundos"), options.body.get("duracion_segundos")]);
      return { ok: true, status: 204 };
    },
  });

  // Metadata load resumes to 120s and shows banner
  video.dispatchEvent(new Event("loadedmetadata"));
  assert.equal(video.currentTime, 120);
  assert.equal(resumeBanner.hidden, false);

  // Preroll active -> no progress recorded
  video.dispatchEvent(new Event("playing"));
  clock += 6000;
  video.currentTime = 126;
  video.dispatchEvent(new Event("timeupdate"));
  assert.equal(requests.length, 0);

  // Preroll finishes -> after 5s of playback, first progress save fires
  prerollActive = false;
  video.dispatchEvent(new Event("playing"));
  clock += 3000;
  video.currentTime = 129;
  video.dispatchEvent(new Event("timeupdate"));
  assert.equal(requests.length, 0);

  clock += 3000;
  video.currentTime = 132;
  video.dispatchEvent(new Event("timeupdate"));
  assert.deepEqual(requests, [["/videos/7/progreso/", "132", "300"]]);

  // 5s later (under 15s throttle) -> no redundant request
  clock += 5000;
  video.currentTime = 137;
  video.dispatchEvent(new Event("timeupdate"));
  assert.equal(requests.length, 1);

  // Pausing flushes immediately
  video.paused = true;
  video.dispatchEvent(new Event("pause"));
  assert.deepEqual(requests[1], ["/videos/7/progreso/", "137", "300"]);

  // Restart button resets video to 0 and hides banner
  restartButton.dispatchEvent(new Event("click"));
  assert.equal(video.currentTime, 0);
  assert.equal(resumeBanner.hidden, true);
  assert.deepEqual(requests[2], ["/videos/7/progreso/", "0", "300"]);
});

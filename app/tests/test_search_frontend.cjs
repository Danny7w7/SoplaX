const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../../static/js/search.js"), "utf8");

function load() {
  const module = { exports: {} };
  runInNewContext(source, { module });
  return module.exports;
}

class FakeNode {
  constructor() {
    this.parent = null;
    this.children = [];
  }

  get textContent() {
    return this.children.map((child) => child.textContent).join("");
  }
}

class FakeText extends FakeNode {
  constructor(text) {
    super();
    this.text = text;
  }

  get textContent() {
    return this.text;
  }
}

class FakeElement extends FakeNode {
  constructor(tagName) {
    super();
    this.tagName = tagName.toUpperCase();
    this.attributes = new Map();
    this.listeners = new Map();
    this.dataset = {};
    this.hidden = false;
    this.clicks = 0;
  }

  set textContent(value) {
    this.children = [new FakeText(String(value))];
  }

  get textContent() {
    return super.textContent;
  }

  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
  removeAttribute(name) { this.attributes.delete(name); }
  append(...nodes) { for (const node of nodes) { node.parent = this; this.children.push(node); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  addEventListener(type, handler) { this.listeners.set(type, [...(this.listeners.get(type) || []), handler]); }
  dispatch(type, event = {}) {
    let prevented = false;
    const full = { target: this, preventDefault: () => { prevented = true; }, stopPropagation() {}, ...event };
    for (const handler of this.listeners.get(type) || []) handler(full);
    return prevented;
  }
  scrollIntoView() {}
  click() { this.clicks += 1; }
  focus() {}
  select() {}
  blur() {}
  closest() { return null; }
  contains(node) {
    for (let current = node; current; current = current.parent) if (current === this) return true;
    return false;
  }
  find(predicate) {
    const found = [];
    const walk = (node) => {
      for (const child of node.children) {
        if (child instanceof FakeElement) {
          if (predicate(child)) found.push(child);
          walk(child);
        }
      }
    };
    walk(this);
    return found;
  }
}

function page() {
  const elements = new Map();
  const docListeners = new Map();
  const doc = {
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (text) => new FakeText(text),
    getElementById: (id) => elements.get(id) || null,
    querySelectorAll: () => [],
    addEventListener: (type, handler) => docListeners.set(type, handler),
  };
  const form = new FakeElement("form");
  form.action = "/en/";
  const input = new FakeElement("input");
  input.value = "";
  input.form = form;
  const panel = new FakeElement("div");
  panel.hidden = true;
  Object.assign(panel.dataset, {
    endpoint: "/en/search/suggest/",
    headingVideos: "Videos", headingPerformers: "Performers", headingStudios: "Studios", headingCategories: "Categories",
    countOne: "%s video", countOther: "%s videos", allLabel: "See all results for “%s”",
    correctionLabel: "Showing results for “%s”", statusLabel: "%s suggestions", emptyLabel: "No quick matches",
  });
  const status = new FakeElement("p");
  form.append(input, panel, status);
  elements.set("search-input", input).set("search-suggest", panel).set("search-status", status);

  const requests = [];
  const timers = [];
  const win = {
    Element: FakeElement, Node: FakeNode, HTMLElement: FakeElement,
    AbortController: class { constructor() { this.signal = { aborted: false }; } abort() { this.signal.aborted = true; } },
    setTimeout: (callback) => { timers.push(callback); return timers.length; },
    clearTimeout: () => {},
    addEventListener: () => {},
    fetch: (url, options) => new Promise((resolve, reject) => requests.push({ url, options, resolve, reject })),
  };
  const suggest = load().init(doc, win);
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  const type = (value) => { input.value = value; input.dispatch("input", { isComposing: false }); };
  const runTimers = () => { while (timers.length) timers.shift()(); };
  const respond = async (data, index = requests.length - 1) => {
    requests[index].resolve({ ok: true, json: async () => data });
    await settle();
  };
  const key = (name) => input.dispatch("keydown", { key: name, isComposing: false });
  const options = () => panel.find((element) => element.getAttribute("role") === "option");
  return { suggest, input, panel, status, requests, type, runTimers, respond, key, options, docListeners };
}

const RESPONSE = {
  query: "abig",
  searchUrl: "/en/?search=abig",
  videos: [{ title: "Abigaiil Rides <b>Again</b>", url: "/en/watch/abigaiil-1/", thumbnail: "", duration: "26:15" }],
  performers: [{ name: "Abigaiil Morris", url: "/en/actors/abigaiil-morris-2/", count: 1, image: "" }],
  studios: [],
  categories: [],
  correction: "",
};

test("folding and highlighting match word prefixes without accents", () => {
  const { foldText, queryWords, highlightRanges } = load();
  assert.equal(foldText("Río ÁZUL"), "rio azul");
  assert.deepEqual(Array.from(queryWords("  abig-Morr ")), ["abig", "morr"]);
  assert.deepEqual(JSON.parse(JSON.stringify(highlightRanges("Abigaiil Morris", ["abig", "morr"]).ranges)), [[0, 4], [9, 13]]);
  assert.deepEqual(Array.from(highlightRanges("Cabig", ["abig"]).ranges), []);
});

test("typing fetches suggestions and renders an accessible listbox safely", async () => {
  const ui = page();
  ui.type("a");
  ui.runTimers();
  assert.equal(ui.requests.length, 0);
  ui.type("abig");
  ui.runTimers();
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.requests[0].url, "/en/search/suggest/?q=abig");
  await ui.respond(RESPONSE);

  assert.equal(ui.panel.hidden, false);
  assert.equal(ui.input.getAttribute("aria-expanded"), "true");
  const options = ui.options();
  assert.deepEqual(options.map((option) => option.href), ["/en/watch/abigaiil-1/", "/en/actors/abigaiil-morris-2/", "/en/?search=abig"]);
  assert.equal(options[2].textContent, "See all results for “abig”");
  // Markup from the server stays text: no element is built from it.
  assert.match(options[0].textContent, /Abigaiil Rides <b>Again<\/b>/);
  assert.equal(options[0].find((element) => element.tagName === "B").length, 0);
  assert.equal(options[0].find((element) => element.tagName === "MARK")[0].textContent, "Abig");
  assert.equal(ui.status.textContent, "2 suggestions");
  assert.doesNotMatch(source, /innerHTML|insertAdjacentHTML/);
});

test("arrow keys move the active option, Enter follows it and Escape closes", async () => {
  const ui = page();
  ui.type("abig");
  ui.runTimers();
  await ui.respond(RESPONSE);
  const options = ui.options();

  assert.equal(ui.key("ArrowDown"), true);
  assert.equal(ui.input.getAttribute("aria-activedescendant"), options[0].id);
  assert.equal(options[0].getAttribute("aria-selected"), "true");
  ui.key("ArrowUp");
  assert.equal(ui.input.getAttribute("aria-activedescendant"), options[2].id);
  ui.key("ArrowDown");
  ui.key("ArrowDown");
  assert.equal(ui.input.getAttribute("aria-activedescendant"), options[1].id);
  assert.equal(ui.key("Enter"), true);
  assert.equal(options[1].clicks, 1);
  assert.equal(ui.panel.hidden, true);
  assert.equal(ui.input.getAttribute("aria-expanded"), "false");
  assert.equal(ui.input.getAttribute("aria-activedescendant"), null);

  ui.key("ArrowDown");
  assert.equal(ui.panel.hidden, false);
  assert.equal(ui.key("Escape"), true);
  assert.equal(ui.panel.hidden, true);
  // Without an active option, Enter submits the form normally.
  assert.equal(ui.key("Enter"), false);
});

test("stale responses are ignored and short queries close the list", async () => {
  const ui = page();
  ui.type("abig");
  ui.runTimers();
  ui.type("morr");
  ui.runTimers();
  assert.equal(ui.requests.length, 2);
  await ui.respond(RESPONSE, 0);
  assert.equal(ui.panel.hidden, true);
  await ui.respond({ ...RESPONSE, videos: [], performers: [], correction: "morris" }, 1);
  assert.equal(ui.panel.hidden, false);
  assert.equal(ui.options().length, 1);
  assert.match(ui.panel.textContent, /Showing results for “morris”/);
  assert.equal(ui.status.textContent, "No quick matches");

  ui.type("m");
  assert.equal(ui.panel.hidden, true);
  // Cached answers render again without another request.
  ui.type("abig");
  ui.runTimers();
  assert.equal(ui.requests.length, 2);
  assert.equal(ui.panel.hidden, false);
});

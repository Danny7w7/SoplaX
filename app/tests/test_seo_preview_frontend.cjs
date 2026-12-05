const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../../static/js/seo-preview.js"), "utf8");

function browser() {
  class File {}
  class Node {
    constructor() { this.textContent = "initial"; this.hidden = false; }
    set innerHTML(_) { throw new Error("Preview must never insert HTML"); }
    remove() {}
    replaceChildren(...items) { this.children = items; }
  }
  const nodes = new Map();
  const node = selector => { if (!nodes.has(selector)) nodes.set(selector, new Node()); return nodes.get(selector); };
  const panel = { querySelector: node, querySelectorAll: selector => selector.includes('[data-seo-value="title"]') ? [node("title")] : [] };
  const listeners = new Map(), timers = new Map(), requests = [];
  const form = {
    valid: true, checkValidity() { return this.valid; },
    querySelector(selector) { return selector.includes("csrfmiddlewaretoken") ? { value: "qa-csrf-token" } : {}; },
    addEventListener(name, callback) { listeners.set(name, callback); },
  };
  const editor = { closest: () => form, querySelector: () => panel,
    dataset: { seoMode: "override", seoEntity: "video", seoKey: "1", seoPrefix: "seo", seoPreviewUrl: "/admin/seo/vista-previa/" } };
  class FormData {
    constructor() { this.items = new Map([["seo-title", "Texto"], ["video", new File()]]); }
    set(key, value) { this.items.set(key, value); }
    entries() { return this.items.entries(); }
    delete(key) { this.items.delete(key); }
  }
  vm.runInNewContext(source, {
    document: { querySelectorAll: () => [editor], createElement: () => new Node() },
    FormData, File, AbortController,
    setTimeout(callback) { const id = timers.size + 1; timers.set(id, callback); return id; },
    clearTimeout(id) { timers.delete(id); },
    fetch(url, options) { return new Promise(resolve => { requests.push({ url, options, resolve }); }); },
  });
  return { form, requests, nodes,
    change() { listeners.get("input")(); const callback = [...timers.values()].at(-1); timers.clear(); callback(); },
    respond(index, title) { requests[index].resolve({ ok: true, json: async () => ({
      values: { title, social_image: "https://soplax.example/static/images/soplax-logo.webp" },
      fields: [], origins: { title: "Personalizado" }, counts: { title: title.length }, url: "https://soplax.example/", warnings: [],
    }) }); },
  };
}

test("preview posts same-origin with CSRF and removes video files", async () => {
  const ui = browser();
  assert.equal(ui.requests.length, 1);
  const request = ui.requests[0];
  assert.equal(request.url, "/admin/seo/vista-previa/");
  assert.equal(request.options.credentials, "same-origin");
  assert.equal(request.options.headers["X-CSRFToken"], "qa-csrf-token");
  assert.equal(request.options.body.items.has("video"), false);
  assert.equal(request.options.body.items.get("prefix"), "seo");
});

test("invalidating a form cancels pending previews and late responses cannot replace current text", async () => {
  const ui = browser();
  ui.form.valid = false;
  ui.change();
  assert.equal(ui.requests[0].options.signal.aborted, true);
  ui.respond(0, "Respuesta obsoleta");
  await new Promise(setImmediate);
  assert.equal(ui.nodes.get("title")?.textContent, undefined);
  assert.match(ui.nodes.get("[data-seo-preview-status]").textContent, /campos obligatorios/);
  ui.form.valid = true;
  ui.change();
  const text = '<img src=x onerror="alert(1)">';
  ui.respond(1, text);
  await new Promise(setImmediate);
  assert.equal(ui.nodes.get("title").textContent, text);
});

// Run with: node --test app/tests/test_video_upload_frontend.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");
const source = readFileSync(join(__dirname, "../../static/js/video-upload.js"), "utf8");

class Element {
  constructor() {
    this.listeners = new Map();
    this.attributes = new Map();
    this.dataset = {};
    this.children = [];
    this.textContent = "";
    this.disabled = false;
    this.hidden = true;
  }
  addEventListener(type, handler) {
    const handlers = this.listeners.get(type) || [];
    handlers.push(handler);
    this.listeners.set(type, handlers);
  }
  emit(type, properties = {}) {
    const event = { preventDefault() { this.prevented = true; }, ...properties };
    (this.listeners.get(type) || []).forEach((handler) => handler(event));
    return event;
  }
  setAttribute(name, value) { this.attributes.set(name, value); }
  removeAttribute(name) { this.attributes.delete(name); }
  hasAttribute(name) { return this.attributes.has(name); }
  replaceChildren() { this.children = []; }
  append(node) { this.children.push(node); }
  focus() { this.focused = true; }
  setCustomValidity(message) { this.validationMessage = message; }
  reportValidity() { return !this.validationMessage; }
}

function setup(options = {}) {
  const names = ["status", "bar", "percent", "errors", "error-title", "error-list", "library", "files", "total", "remaining", "sent", "speed", "elapsed", "eta", "toggle", "details", "headline", "summary", "toggle-label"];
  const fields = Object.fromEntries(names.map((name) => [name, new Element()]));
  const panel = new Element();
  panel.querySelector = (selector) => fields[selector.match(/data-upload-(.+)\]/)[1]];
  const fileInput = new Element();
  fileInput.files = options.files || [{ name: "example.mp4", size: 4000000 }];
  fileInput.labels = [{ textContent: "Archivo de video" }];
  const submitter = new Element();
  submitter.name = "_publish";
  submitter.value = "1";
  const form = new Element();
  form.action = "http://localhost/admin/videos/nuevo/";
  form.elements = { namedItem: (name) => name === "video" ? fileInput : null };
  form.querySelector = (selector) => selector === "[data-upload-panel]" ? panel : null;
  form.querySelectorAll = (selector) => {
    if (selector === 'input[type="file"]') return [fileInput];
    if (selector === "[data-upload-invalid]") return fileInput.hasAttribute("data-upload-invalid") ? [fileInput] : [];
    return [fileInput, submitter, fields.toggle];
  };
  const requests = [];
  class XHR extends Element {
    constructor() { super(); this.upload = new Element(); this.headers = {}; requests.push(this); }
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader(name, value) { this.headers[name] = value; }
    send(payload) { this.payload = payload; }
  }
  class Payload {
    constructor() { this.values = {}; }
    append(name, value) { this.values[name] = value; }
  }
  const window = new Element();
  let now = 0;
  let tick = null;
  let destination = null;
  window.location = { href: form.action, origin: "http://localhost", assign: (url) => { destination = url; } };
  window.XMLHttpRequest = XHR;
  window.FormData = Payload;
  window.setInterval = (callback) => { tick = callback; return 1; };
  window.clearInterval = () => { tick = null; };
  runInNewContext(source, {
    window, XMLHttpRequest: XHR, FormData: Payload, Intl, URL, navigator: { onLine: true },
    document: { querySelectorAll: () => [form], createElement: () => new Element() },
    performance: { now: () => now },
  });
  return {
    fields, panel, form, submitter, fileInput, requests, window,
    submit: () => form.emit("submit", { submitter }),
    at: (time) => { now = time; },
    tick: () => tick?.(),
    destination: () => destination,
  };
}

test("selecting files shows their names and size without starting a request", () => {
  const ui = setup();
  assert.equal(ui.fields.files.children[0].textContent, "example.mp4 · 4 MB");
  assert.equal(ui.fields.total.textContent, "4 MB");
  assert.equal(ui.requests.length, 0);
  assert.equal(ui.panel.hidden, false);
});

test("a second submit cannot start another upload and the publish action is retained", () => {
  const ui = setup();
  assert.equal(ui.submit().prevented, true);
  ui.submit();
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.requests[0].payload.values._publish, "1");
  assert.equal(ui.fileInput.disabled, true);
  assert.equal(ui.requests[0].headers.Accept, "application/json");
});

test("the notification opens and minimizes without disabling its controls during transfer", () => {
  const ui = setup();
  assert.equal(ui.fields.details.hidden, true);
  ui.fields.toggle.emit("click");
  assert.equal(ui.fields.details.hidden, false);
  assert.equal(ui.fields.toggle.attributes.get("aria-expanded"), "true");
  ui.submit();
  assert.equal(ui.fields.details.hidden, true);
  assert.equal(ui.fields.toggle.disabled, false);
  ui.fields.toggle.emit("click");
  assert.equal(ui.fields.details.hidden, false);
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.fileInput.disabled, true);
  ui.panel.emit("keydown", { key: "Escape" });
  assert.equal(ui.fields.details.hidden, true);
  assert.equal(ui.fields.toggle.focused, true);
  assert.equal(ui.requests.length, 1);
});

test("an empty selection stays out of the way while metadata-only submissions still show progress", () => {
  const ui = setup({ files: [] });
  assert.equal(ui.panel.hidden, true);
  ui.submit();
  assert.equal(ui.panel.hidden, false);
  assert.equal(ui.requests.length, 1);
});

test("measured transfer speed and ETA remain separate from server processing", () => {
  const ui = setup();
  ui.submit();
  const xhr = ui.requests[0];
  ui.at(2000);
  xhr.upload.emit("progress", { lengthComputable: true, loaded: 1000000, total: 4000000 });
  assert.equal(ui.fields.percent.textContent, "25 %");
  assert.equal(ui.fields.speed.textContent, "500 KB/s");
  assert.equal(ui.fields.eta.textContent, "0:06");
  assert.equal(ui.fields.remaining.textContent, "3 MB");
  ui.at(8000);
  xhr.upload.emit("load");
  assert.equal(ui.panel.dataset.state, "processing");
  assert.equal(ui.fields.percent.textContent, "Envío 100 %");
  assert.equal(ui.fileInput.disabled, true);
  assert.equal(ui.destination(), null);
  ui.at(25000);
  ui.tick();
  assert.equal(ui.fields.elapsed.textContent, "0:25");
  assert.equal(ui.fields.eta.textContent, "Envío finalizado");
  assert.equal(ui.window.emit("beforeunload").prevented, true);
});

test("only the server success response marks the video saved and navigates", () => {
  const ui = setup();
  ui.submit();
  const xhr = ui.requests[0];
  xhr.status = 200;
  xhr.response = { ok: true, redirect_url: "/admin/videos/" };
  xhr.emit("load");
  assert.equal(ui.panel.dataset.state, "success");
  assert.equal(ui.destination(), "http://localhost/admin/videos/");
  assert.equal(ui.fileInput.disabled, false);
  assert.equal(ui.window.emit("beforeunload").prevented, undefined);
});

test("validation errors retain selected files and allow correcting the field", () => {
  const ui = setup();
  const originalFiles = ui.fileInput.files;
  ui.submit();
  const xhr = ui.requests[0];
  xhr.status = 422;
  xhr.response = { ok: false, errors: { video: [{ message: "MP4 inválido" }] } };
  xhr.emit("load");
  assert.equal(ui.fileInput.files, originalFiles);
  assert.equal(ui.fileInput.disabled, false);
  assert.equal(ui.fileInput.validationMessage, "MP4 inválido");
  assert.equal(ui.fields.errors.focused, true);
  assert.equal(ui.fields.details.hidden, false);
  assert.equal(ui.fields.toggle.attributes.get("aria-expanded"), "true");
  assert.equal(ui.destination(), null);
  ui.form.emit("input", { target: ui.fileInput });
  assert.equal(ui.fileInput.validationMessage, "");
  ui.fileInput.emit("change");
  assert.equal(ui.fields.errors.hidden, true);
  assert.equal(ui.panel.dataset.state, "ready");
});

test("connection loss shows the ambiguous outcome and never retries automatically", () => {
  const ui = setup();
  ui.submit();
  ui.requests[0].emit("error");
  assert.equal(ui.panel.dataset.state, "error");
  assert.equal(ui.fields.library.hidden, false);
  assert.match(ui.fields["error-title"].textContent, /no se reintentará automáticamente/);
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.fileInput.disabled, false);
});

test("unknown transfer length keeps the progress bar indeterminate", () => {
  const ui = setup();
  ui.submit();
  ui.at(2000);
  ui.requests[0].upload.emit("progress", { lengthComputable: false, loaded: 2000 });
  assert.equal(ui.fields.bar.hasAttribute("value"), false);
  assert.equal(ui.fields.total.textContent, "Calculando…");
  assert.equal(ui.fields.eta.textContent, "Calculando…");
  assert.equal(ui.fields.sent.textContent, "2 KB");
});

test("an unexpected external success destination does not navigate or leave the form locked", () => {
  const ui = setup();
  ui.submit();
  const xhr = ui.requests[0];
  xhr.status = 200;
  xhr.response = { ok: true, redirect_url: "https://unexpected.example/" };
  xhr.emit("load");
  assert.equal(ui.destination(), null);
  assert.equal(ui.panel.dataset.state, "error");
  assert.equal(ui.fileInput.disabled, false);
});

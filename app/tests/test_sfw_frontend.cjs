const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../../static/js/sfw.js"), "utf8");

function browser(confirm = false) {
  const handlers = { document: new Map(), window: new Map() };
  const prompts = [];
  let reloads = 0;
  const surface = (name) => ({ addEventListener: (type, handler) => handlers[name].set(type, handler) });
  const document = surface("document");
  const window = { ...surface("window"), confirm: (text) => { prompts.push(text); return confirm; }, location: { reload: () => { reloads++; } } };
  runInNewContext(source, { document, window });
  const form = (method, sfw = false) => ({
    method,
    hasAttribute: (name) => name === "data-sfw-toggle" && sfw,
    getAttribute: (name) => name === "data-sfw-confirm" && sfw ? "¿Cambiar SFW?" : null,
  });
  const field = (form) => ({ closest: () => form });
  const emit = (type, target, other = {}) => {
    let prevented = false;
    handlers.document.get(type)({ target, preventDefault: () => { prevented = true; }, ...other });
    return prevented;
  };
  return { form, field, emit, prompts, get reloads() { return reloads; }, pageshow: (persisted) => handlers.window.get("pageshow")({ persisted }) };
}

test("clean pages and GET search forms can toggle without confirmation", () => {
  const ui = browser();
  assert.equal(ui.emit("submit", ui.form("post", true)), false);
  ui.emit("input", ui.field(ui.form("get")));
  assert.equal(ui.emit("submit", ui.form("post", true)), false);
  assert.equal(ui.prompts.length, 0);
});

test("canceling a toggle preserves unsaved form changes", () => {
  const ui = browser();
  ui.emit("input", ui.field(ui.form("post")));
  assert.equal(ui.emit("submit", ui.form("post", true)), true);
  assert.deepEqual(ui.prompts, ["¿Cambiar SFW?"]);
});

test("accepting a toggle submits; ordinary saves never prompt", () => {
  const ui = browser(true);
  const editor = ui.form("post");
  ui.emit("change", ui.field(editor));
  assert.equal(ui.emit("submit", editor), false);
  assert.equal(ui.prompts.length, 0);
  assert.equal(ui.emit("submit", ui.form("post", true)), false);
  assert.equal(ui.prompts.length, 1);
});

test("resetting one form preserves warnings for other edited forms", () => {
  const ui = browser();
  const first = ui.form("post"), second = ui.form("post");
  ui.emit("change", ui.field(first));
  ui.emit("input", ui.field(second));
  ui.emit("reset", first);
  assert.equal(ui.emit("submit", ui.form("post", true)), true);
  ui.emit("reset", second);
  assert.equal(ui.emit("submit", ui.form("post", true)), false);
});

test("restored history rechecks the server-side cookie, fresh navigation does not reload", () => {
  const ui = browser();
  ui.pageshow(false);
  assert.equal(ui.reloads, 0);
  ui.pageshow(true);
  assert.equal(ui.reloads, 1);
});

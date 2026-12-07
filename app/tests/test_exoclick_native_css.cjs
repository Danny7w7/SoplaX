// Run with: node --test app/tests/test_exoclick_native_css.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");

const css = readFileSync(join(__dirname, "../../static/css/providers/exoclick-native.css"), "utf8");
const ROOT = "#widget.msg-native-widget";

// Same steps as generateWidgetCustomCss() in ExoClick's ad-provider.js.
function exoclickCustomCss(source) {
  return source
    .replace(/ *(:|;|{|}) */g, "$1")
    .replace(/\/\*([^*]|[\r\n]|(\*+([^*/]|[\r\n])))*\*\/+/g, "")
    .split("}")
    .filter((rule) => rule.trim().length > 0)
    .map((rule) => `${ROOT} ${rule}`)
    .join("} ") + "}";
}

const rules = exoclickCustomCss(css)
  .split("}")
  .filter((rule) => rule.includes("{"))
  .map((rule) => {
    const [selectors, body] = rule.split("{");
    return { selectors: selectors.split(",").map((s) => s.replace(/\s+/g, " ").trim()), body };
  });

test("no rule is lost behind ExoClick's widget prefix", () => {
  for (const { selectors } of rules) {
    assert.doesNotMatch(selectors[0], /^#widget\.msg-native-widget\s+\.msg-native-widget(?![-\w])/,
      `"${selectors[0]}" targets a .msg-native-widget inside the widget and never matches`);
    assert.doesNotMatch(selectors[0], /@/, "At-rules break after ExoClick adds the prefix");
  }
});

test("the widget root, frame body and card containers match the obsidian background", () => {
  const root = rules.find(({ selectors }) => selectors.includes(".msg-native-widget"));
  assert.ok(root, "A rule must reach the widget root through a secondary selector");
  assert.ok(root.selectors.includes("body"));
  assert.match(root.body, /background:#0D0B13 !important/i);
  for (const suffix of [
    " .msg-native-widget-item-container",
    " .msg-native-widget-item",
    " .msg-native-widget-item-content",
  ]) {
    const rule = rules.find(({ selectors }) => selectors[0].endsWith(suffix));
    assert.ok(rule, `Missing rule for ${suffix}`);
    assert.match(rule.body, /background:#0D0B13 !important/i);
  }
});

test("the text area matches the height reserved by ad-slots.js", () => {
  const content = rules.find(({ selectors }) => selectors[0].endsWith(" .msg-native-widget-item-content"));
  assert.match(content.body, /height:76px !important/);
  assert.match(readFileSync(join(__dirname, "../../static/js/ad-slots.js"), "utf8"), /\* 9 \/ 16 \+ 76/);
});

test("the advertiser line carries the AD badge", () => {
  const badge = rules.find(({ selectors }) => selectors[0].endsWith(".msg-native-widget-item-brand::before"));
  assert.match(badge.body, /content:"AD"/);
});

const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {test} = require("node:test");
const vm = require("node:vm");

const web = join(__dirname, "../usage_dashboard/web");

function ui() {
  const context = {window: {}};
  vm.runInNewContext(readFileSync(join(web, "app.js"), "utf8"), context);
  return context.window.UsageUI;
}

test("redacts complete emails, including aliases, in any case", () => {
  const {redact} = ui();
  assert.equal(redact("Jane.Doe+work@EXAMPLE.co.uk; other@example.com"), "•••; •••");
  assert.equal(redact(null), "");
});

test("redacts usernames in home paths and labelled errors", () => {
  const {redact} = ui();
  assert.equal(redact("Cannot read /home/jane/.codex/auth.json"), "Cannot read /home/•••/.codex/auth.json");
  assert.equal(redact("/Users/jane/.grok"), "/Users/•••/.grok");
  assert.equal(redact("C:\\Users\\jane\\.codex"), "C:\\Users\\•••\\.codex");
  assert.equal(redact("C:\\Users\\Jane Doe\\.codex"), "C:\\Users\\•••\\.codex");
  assert.equal(redact('username: jane; user_name="Jane Doe", login=janed'), "username: •••; user_name=•••, login=•••");
});

test("redacts known account names and email usernames in free text", () => {
  const {redact, rememberIdentities} = ui();
  rememberIdentities({providers: [{account: "Jane Doe <jane.doe@example.com>"}]});
  assert.equal(redact("Signed in as JANE DOE (jane.doe); jane.doe@example.com"), "Signed in as ••• (•••); •••");
});

test("collects structured account identities without hiding product names", () => {
  const {redact, rememberIdentities} = ui();
  rememberIdentities({
    client_device: {username: "janed"},
    providers: [{name: "Codex", account: {name: "Jane Doe", email: "jane@example.com"}}],
    models: [{display_name: "Gemini Pro"}],
  });
  assert.equal(redact("Codex and Gemini Pro for Jane Doe / janed / jane"), "Codex and Gemini Pro for ••• / ••• / •••");
});

test("matches literal identities at word boundaries and remembers both devices", () => {
  const {redact, rememberIdentities} = ui();
  rememberIdentities({providers: [{account: "a.b+team@example.com"}]});
  rememberIdentities({providers: [{account: "other@example.com"}]});
  assert.equal(redact("a.b+team other otherwise xa.b+team"), "••• ••• otherwise xa.b+team");
  rememberIdentities({user: {name: "李明"}});
  assert.equal(redact("Account 李明 is available"), "Account ••• is available");
});

test("quota formatting preserves unknown, zero and threshold values", () => {
  const {pct, tone, duration} = ui();
  assert.equal(pct(null), "—");
  assert.equal(pct(0), "0%");
  assert.equal(pct(19.875), "19.88%");
  assert.equal(tone(0), "bad");
  assert.equal(tone(20), "warn");
  assert.equal(tone(50), "");
  assert.equal(duration(null), null);
});

test("inline page scripts parse", () => {
  for (const filename of ["index.html", "chat.html"]) {
    const html = readFileSync(join(web, filename), "utf8");
    for (const [, script] of html.matchAll(/<script>([\s\S]*?)<\/script>/g)) {
      new vm.Script(script, {filename});
    }
  }
});

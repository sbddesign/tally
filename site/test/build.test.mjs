import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { render, check, readConfig, PRIVATE_LEAKS } from "../lib.mjs";

const index = readFileSync(new URL("../src/index.html", import.meta.url), "utf8");
const config = JSON.parse(readFileSync(new URL("../site.config.json", import.meta.url), "utf8"));

test("the committed config is the public build, with a licence, and it passes the build checks", () => {
  assert.equal(config.public, true);
  const { isPublic, licence } = readConfig(config);
  assert.equal(licence, "MIT");
  const html = render(index, isPublic, licence);
  assert.deepEqual(check(html, isPublic), []);
  assert.match(html, /href="https:\/\/github.com\/sbddesign\/tally\/releases">Get it<\/a>/);
  assert.match(html, /open source under the\s+MIT licence/);
  assert.doesNotMatch(html, /coming soon|invited technical testers/);
});

test("a private build of the real page has no repository link or open-source wording", () => {
  const html = render(index, false);
  assert.deepEqual(check(html, false), []);
  for (const pattern of PRIVATE_LEAKS) assert.doesNotMatch(html, pattern);
  assert.match(html, /invited technical testers/);
  assert.match(html, /Get it · coming soon/);
});

test("the source really does carry gated content, so the private check is not vacuous", () => {
  assert.match(index, /github\.com/);
  assert.match(index, /open source/i);
  assert.notDeepEqual(check(index.replace(/<!--\s*\/?if:\w+\s*-->/g, ""), false), []);
});

test("a public build keeps the links, fills the licence and drops the invite-only text", () => {
  const html = render(index, true, "Example-1.0");
  assert.deepEqual(check(html, true), []);
  assert.match(html, /github\.com\/sbddesign\/tally\/releases/);
  assert.match(html, /open source under the\s+Example-1\.0 licence/);
  assert.doesNotMatch(html, /invited technical testers|coming soon/);
  assert.match(html, /href="https:\/\/github.com\/sbddesign\/tally\/releases">Get it<\/a>/);
});

test("public needs a licence; the flag must be a boolean", () => {
  assert.throws(() => readConfig({ public: true, licence: " " }), /licence/);
  assert.throws(() => readConfig({ public: "false" }), /true or false/);
  assert.deepEqual(readConfig({ public: false }), { isPublic: false, licence: "" });
});

test("an ungated mention fails a private build", () => {
  assert.notDeepEqual(check("<p>tally is open-source</p>", false), []);
  assert.notDeepEqual(check('<a href="https://github.com/x">x</a>', false), []);
  assert.notDeepEqual(check("<!-- if:public -->", false), []);
});

test("the alpha warnings are on the page", () => {
  const html = render(index, false);
  for (const words of [/Alpha software\./, /Keep backups\./, /Not financial, tax or legal advice\./, /You own its security\./, /lose data/]) {
    assert.match(html, words);
  }
});

test("no claim that syncing can never duplicate (alpha.6 notes say rows can double)", () => {
  assert.doesNotMatch(render(index, false), /never duplicat|never silently adjusted|Every number tally shows/i);
});

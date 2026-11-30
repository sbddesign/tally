// Builds site/dist from site/src with no dependencies.
//
// One flag, `public` in site.config.json, controls everything that would announce the repository: the GitHub
// links and the "open source" wording (see lib.mjs for the markers). While it is false the build fails if any
// built HTML still mentions the repository or the words "open source", so a forgotten block cannot reach a
// deploy. Turning it on requires a licence name.
import { cpSync, readFileSync, writeFileSync, rmSync, readdirSync, statSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { render, check, readConfig } from "./lib.mjs";

const root = dirname(fileURLToPath(import.meta.url));
const src = join(root, "src");
const out = join(root, "dist");
const { isPublic, licence } = readConfig(JSON.parse(readFileSync(join(root, "site.config.json"), "utf8")));

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path) : [path];
  });
}

rmSync(out, { recursive: true, force: true });
cpSync(src, out, { recursive: true });

const problems = [];
for (const file of walk(out).filter((f) => f.endsWith(".html"))) {
  const html = render(readFileSync(file, "utf8"), isPublic, licence);
  problems.push(...check(html, isPublic).map((p) => `${file}: ${p}`));
  writeFileSync(file, html);
}
if (problems.length) {
  console.error(problems.join("\n"));
  process.exit(1);
}
console.log(`built ${out} (public: ${isPublic})`);

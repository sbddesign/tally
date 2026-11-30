// Pure helpers for build.mjs, kept separate so tests can import them without running a build.
//   <!-- if:public --> … <!-- /if:public -->   kept only when public is true
//   <!-- if:private --> … <!-- /if:private --> kept only when public is false

const block = (name) => new RegExp(`<!--\\s*if:${name}\\s*-->[\\s\\S]*?<!--\\s*/if:${name}\\s*-->`, "g");
const marker = (name) => new RegExp(`<!--\\s*/?if:${name}\\s*-->`, "g");

// Patterns that must not appear in a non-public build.
export const PRIVATE_LEAKS = [/github\.com/i, /sbddesign\/tally/i, /accounting-engine/i, /open[\s-]source/i];

export function render(html, isPublic, licence = "") {
  const drop = isPublic ? "private" : "public";
  const keep = isPublic ? "public" : "private";
  let result = html.replace(block(drop), "").replace(marker(keep), "");
  if (isPublic) result = result.replaceAll("{{licence}}", licence);
  return result;
}

// Returns a list of problems with one rendered HTML file.
export function check(html, isPublic) {
  const problems = [];
  if (/<!--\s*\/?if:/.test(html)) problems.push("unbalanced if: marker");
  if (html.includes("{{")) problems.push("unfilled placeholder");
  if (!isPublic) {
    for (const pattern of PRIVATE_LEAKS) if (pattern.test(html)) problems.push(`${pattern} in a non-public build`);
  }
  return problems;
}

export function readConfig(config) {
  if (typeof config.public !== "boolean") throw new Error("site.config.json: public must be true or false");
  const licence = String(config.licence ?? "").trim();
  if (config.public && !licence) throw new Error("site.config.json: set licence before turning public on");
  return { isPublic: config.public, licence };
}

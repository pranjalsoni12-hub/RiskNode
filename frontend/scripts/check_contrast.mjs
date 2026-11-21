// WCAG contrast check of the theme tokens in src/app/globals.css.
//   node scripts/check_contrast.mjs
// Text needs 4.5:1 on every surface it sits on; UI boundaries (input borders, focus ring) 3:1.
import { readFileSync } from "node:fs";

const css = readFileSync(new URL("../src/app/globals.css", import.meta.url), "utf8");
const parse = (text) => Object.fromEntries([...text.matchAll(/--color-([a-z0-9-]+):\s*(#[0-9a-f]{6})/gi)].map((m) => [m[1], m[2]]));
// The screen palette is everything before the print block; print overrides it for Cmd+P.
const [screenCss, printCss = ""] = css.split(/@media print\s*{/);
const screen = parse(screenCss);
const palettes = { screen, print: { ...screen, ...parse(printCss) } };

function luminance(hex) {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function ratio(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const surfaces = ["canvas", "surface", "raised"];
const checks = [
  ...["ink", "muted", "accent", "red", "amber", "green"].flatMap((fg) => surfaces.map((bg) => [fg, bg, 4.5])),
  ["red", "red-bg", 4.5], ["amber", "amber-bg", 4.5], ["green", "green-bg", 4.5], ["ink", "amber-bg", 4.5],
  ["on-accent", "accent", 4.5], ["on-accent", "accent-strong", 4.5],
  ...["line-strong", "line-hover", "accent"].flatMap((fg) => surfaces.map((bg) => [fg, bg, 3])),
  ["line-strong", "raised-hover", 3], ["ink", "raised-hover", 4.5],
  // Chart marks are graphics: 3:1 on every surface, and on the bar track (raised).
  ...["series-1", "series-2", "series-3"].flatMap((fg) => surfaces.map((bg) => [fg, bg, 3])),
];

let failed = 0;
for (const [name, tokens] of Object.entries(palettes)) {
  for (const [fg, bg, min] of checks) {
    const r = ratio(tokens[fg], tokens[bg]);
    const ok = r >= min;
    if (!ok) failed += 1;
    console.log(`${ok ? "ok  " : "FAIL"} [${name}] ${fg} on ${bg}: ${r.toFixed(2)} (min ${min})`);
  }
}
process.exit(failed ? 1 : 0);

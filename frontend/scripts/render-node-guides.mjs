// Renders one explanatory PNG per workflow node from lib/node-guide.json
// into public/node-guides/<type>.png. The editor's node drawer shows them.
//
// Re-run after editing node-guide.json:
//   node scripts/render-node-guides.mjs
// Needs Playwright with Chromium (npx playwright install chromium); it is
// not a dependency of the app itself.
import { readFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const guide = JSON.parse(readFileSync(join(root, "lib", "node-guide.json"), "utf8"));
const outDir = join(root, "public", "node-guides");
mkdirSync(outDir, { recursive: true });

// Same hues as the editor's palette groups.
const GROUP = {
  documents: { name: "Documents", ink: "#075985", bg: "#e0f2fe", line: "#7dd3fc" },
  ai: { name: "AI", ink: "#5b21b6", bg: "#ede9fe", line: "#c4b5fd" },
  rules: { name: "Rules", ink: "#92400e", bg: "#fef3c7", line: "#fcd34d" },
  logic: { name: "Logic", ink: "#9f1239", bg: "#ffe4e6", line: "#fda4af" },
  output: { name: "Output", ink: "#166534", bg: "#dcfce7", line: "#86efac" },
};

const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function page(type, g) {
  const c = GROUP[g.group];
  const settings = g.settings.length
    ? g.settings
        .map(
          (s, i) => `<div class="set">
            <div class="num">${i + 1}</div>
            <div><h3>${esc(s.name)}</h3><p>${esc(s.explain)}</p>
            <p class="ex">Example: <code>${esc(s.example)}</code></p></div></div>`,
        )
        .join("")
    : `<p class="none">This node has no settings. You only place it and connect it.</p>`;
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><style>
  *{box-sizing:border-box}
  body{margin:0;width:1200px;font:19px/1.5 "Segoe UI",system-ui,sans-serif;color:#18181b;background:#fff}
  .top{background:${c.bg};border-bottom:3px solid ${c.line};padding:36px 48px 28px}
  .tag{display:inline-block;font-size:14px;font-weight:700;color:${c.ink};border:2px solid ${c.line};border-radius:20px;padding:2px 12px;background:#fff}
  h1{margin:12px 0 6px;font-size:44px;line-height:1.05;color:${c.ink}}
  .sum{font-size:23px;margin:0}
  main{padding:28px 48px 40px}
  h2{font-size:15px;letter-spacing:.06em;text-transform:uppercase;color:#71717a;margin:26px 0 10px}
  .what{font-size:20px;margin:0;max-width:1080px}
  .flow{display:grid;grid-template-columns:1fr 60px 260px 60px 1fr;align-items:center}
  .box{border:2px solid #e4e4e7;border-radius:10px;padding:14px 16px;font-size:17px;min-height:96px}
  .box b{display:block;font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:#71717a;margin-bottom:4px}
  .node{background:${c.bg};border:3px solid ${c.ink};border-radius:12px;padding:20px;text-align:center;font-weight:700;font-size:22px;color:${c.ink}}
  .arrow{text-align:center;font-size:34px;color:#a1a1aa}
  .set{display:grid;grid-template-columns:44px 1fr;gap:14px;border:2px solid #e4e4e7;border-radius:10px;padding:14px 18px;margin-bottom:10px}
  .num{width:36px;height:36px;border-radius:50%;background:${c.ink};color:#fff;font-weight:700;display:grid;place-items:center}
  .set h3{margin:2px 0 2px;font-size:20px}
  .set p{margin:0}
  .ex{color:#52525b;font-size:17px;margin-top:4px!important}
  code{background:#f4f4f5;border-radius:4px;padding:1px 6px;font-size:16px}
  .none{color:#52525b;margin:0}
  .care{margin-top:22px;border-left:6px solid #dc2626;background:#fef2f2;padding:14px 18px;border-radius:6px}
  .care b{color:#b91c1c}
  </style></head><body>
  <div class="top"><span class="tag">${esc(c.name)} node · ${esc(type)}</span>
  <h1>${esc(g.title)}</h1><p class="sum">${esc(g.summary)}</p></div>
  <main>
  <h2>What it does</h2><p class="what">${esc(g.what)}</p>
  <h2>Data in and out</h2>
  <div class="flow"><div class="box"><b>Reads</b>${esc(g.reads)}</div><div class="arrow">→</div>
  <div class="node">${esc(g.title)}</div><div class="arrow">→</div>
  <div class="box"><b>Writes</b>${esc(g.writes)}</div></div>
  <h2>Settings</h2>${settings}
  <div class="care"><b>Be careful:</b> ${esc(g.careful)}</div>
  </main></body></html>`;
}

const browser = await chromium.launch();
const tab = await browser.newPage({ viewport: { width: 1200, height: 800 }, deviceScaleFactor: 1 });
for (const [type, g] of Object.entries(guide)) {
  await tab.setContent(page(type, g), { waitUntil: "load" });
  const path = join(outDir, `${type}.png`);
  await tab.screenshot({ path, fullPage: true });
  console.log(path);
}
await browser.close();

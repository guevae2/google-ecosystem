#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SRC_DIR = path.join(__dirname, "src");
const OUT_HTML = path.resolve(__dirname, "..", "src", "ecosystem_plugin_mcp", "static", "dashboard.html");
const MAX_BUNDLE_BYTES = 409_600; // <= 400 KiB cap (tight around @modelcontextprotocol/ext-apps + SDK; Antigravity limit is 10 MiB)

const FORBIDDEN_PATTERNS = [
  { name: "innerHTML", re: /\binnerHTML\b/ },
  { name: "outerHTML", re: /\bouterHTML\b/ },
  { name: "insertAdjacentHTML", re: /\binsertAdjacentHTML\b/ },
  { name: "document.write", re: /\bdocument\.write\b/ },
  { name: "localStorage", re: /\blocalStorage\b/ },
  { name: "sessionStorage", re: /\bsessionStorage\b/ },
  { name: "indexedDB", re: /\bindexedDB\b/ },
  { name: "eval()", re: /\beval\s*\(/ },
  { name: "new Function", re: /\bnew\s+Function\b/ },
];

function auditSources() {
  const files = fs.readdirSync(SRC_DIR).filter((f) => f.endsWith(".ts") || f.endsWith(".css"));
  for (const file of files) {
    const content = fs.readFileSync(path.join(SRC_DIR, file), "utf8");
    for (const rule of FORBIDDEN_PATTERNS) {
      if (rule.re.test(content)) {
        throw new Error(`Security audit failed: forbidden '${rule.name}' in src/${file}`);
      }
    }
  }
}

async function compileHtml() {
  auditSources();

  const jsResult = await esbuild.build({
    entryPoints: [path.join(SRC_DIR, "app.ts")],
    bundle: true,
    write: false,
    format: "iife",
    platform: "browser",
    target: ["es2022"],
    minify: true,
    legalComments: "none",
  });
  const jsCode = jsResult.outputFiles[0].text.replace(/<\/script/gi, "<\\/script");

  const cssRaw = fs.readFileSync(path.join(SRC_DIR, "styles.css"), "utf8");
  const cssResult = await esbuild.transform(cssRaw, {
    loader: "css",
    minify: true,
  });
  const cssCode = cssResult.code.replace(/<\/style/gi, "<\\/style");

  const html =
    "<!doctype html>\n" +
    '<html lang="en">\n' +
    "<head>\n" +
    '  <meta charset="utf-8">\n' +
    '  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n' +
    "  <title>Google Ecosystem Dashboard</title>\n" +
    `  <style>${cssCode}</style>\n` +
    "</head>\n" +
    "<body>\n" +
    '  <div id="app-root"></div>\n' +
    `  <script>${jsCode}</script>\n` +
    "</body>\n" +
    "</html>\n";

  const bytes = Buffer.byteLength(html, "utf8");
  if (bytes > MAX_BUNDLE_BYTES) {
    throw new Error(`Bundle too large: ${bytes} B > ${MAX_BUNDLE_BYTES} B limit.`);
  }
  return { html, bytes };
}

const checkOnly = process.argv.includes("--check");
const { html, bytes } = await compileHtml();

if (checkOnly) {
  if (!fs.existsSync(OUT_HTML)) {
    console.error(`Missing built bundle: ${OUT_HTML}`);
    process.exit(1);
  }
  const onDisk = fs.readFileSync(OUT_HTML, "utf8");
  if (onDisk !== html) {
    console.error(`Built bundle out of date: run 'npm --prefix ecosystem-plugin-mcp/ui run build'`);
    process.exit(1);
  }
  console.log(`UI bundle check OK (${bytes} B <= ${MAX_BUNDLE_BYTES} B, deterministic, 0 unsafe DOM/storage APIs)`);
} else {
  fs.mkdirSync(path.dirname(OUT_HTML), { recursive: true });
  fs.writeFileSync(OUT_HTML, html, "utf8");
  console.log(`Built ${OUT_HTML} (${bytes} B <= ${MAX_BUNDLE_BYTES} B)`);
}

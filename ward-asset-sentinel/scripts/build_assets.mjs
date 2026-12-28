import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, extname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __dirname = dirname(fileURLToPath(import.meta.url));
const rootDir = resolve(__dirname, "..");
const staticDir = resolve(rootDir, "static");
const distDir = resolve(staticDir, "dist");

await esbuild.build({
  entryPoints: [resolve(rootDir, "frontend/src/main.jsx")],
  bundle: true,
  minify: true,
  jsx: "automatic",
  loader: { ".png": "dataurl" },
  define: { "process.env.NODE_ENV": '"production"' },
  legalComments: "linked",
  outfile: resolve(staticDir, "app.js"),
});

if (existsSync(distDir)) {
  for (const entry of readdirSync(distDir)) {
    rmSync(resolve(distDir, entry), { force: true, recursive: true });
  }
} else {
  mkdirSync(distDir, { recursive: true });
}

function hashBuffer(buf) {
  return createHash("sha256").update(buf).digest("hex").slice(0, 12);
}

function emitHashedBuffer(logicalName, buf) {
  const ext = extname(logicalName);
  const stem = logicalName.slice(0, logicalName.length - ext.length);
  const hash = hashBuffer(buf);
  const outName = `${stem}.${hash}${ext}`;
  writeFileSync(resolve(distDir, outName), buf);
  return `/static/dist/${outName}`;
}

const manifest = {};

const heroPath = resolve(staticDir, "hero-bg.jpg");
if (existsSync(heroPath)) {
  manifest["hero-bg.jpg"] = emitHashedBuffer("hero-bg.jpg", readFileSync(heroPath));
}

const stylePath = resolve(staticDir, "style.css");
if (existsSync(stylePath)) {
  let styleText = readFileSync(stylePath, "utf8");
  if (manifest["hero-bg.jpg"]) {
    styleText = styleText.replaceAll('url("/static/hero-bg.jpg")', `url("${manifest["hero-bg.jpg"]}")`);
  }
  manifest["style.css"] = emitHashedBuffer("style.css", Buffer.from(styleText, "utf8"));
}

for (const bundleName of ["app.css", "app.js"]) {
  const filePath = resolve(staticDir, bundleName);
  if (existsSync(filePath)) {
    manifest[bundleName] = emitHashedBuffer(bundleName, readFileSync(filePath));
  }
}

writeFileSync(resolve(staticDir, "manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`, "utf8");

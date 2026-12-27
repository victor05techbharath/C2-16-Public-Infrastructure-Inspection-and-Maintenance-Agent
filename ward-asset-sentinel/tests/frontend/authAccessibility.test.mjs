import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const readSrc = (rel) => readFileSync(resolve(__dirname, "../../frontend/src", rel), "utf8");
const readCss = () => readFileSync(resolve(__dirname, "../../static/style.css"), "utf8");

test("PasswordInput component provides accessible show/hide toggle and is applied across all 6 password flows", () => {
  const commonJsx = readSrc("common.jsx");
  const mainJsx = readSrc("main.jsx");
  const adminJsx = readSrc("admin.jsx");
  const publicJsx = readSrc("public.jsx");

  assert.match(commonJsx, /export function PasswordInput\(/);
  assert.match(commonJsx, /aria-label=\{visible \? "Hide password" : "Show password"\}/);
  assert.match(commonJsx, /aria-pressed=\{visible\}/);

  assert.doesNotMatch(mainJsx, /type="password"/);
  assert.doesNotMatch(adminJsx, /type="password"/);
  assert.doesNotMatch(publicJsx, /type="password"/);

  assert.ok((mainJsx.match(/<PasswordInput/g) || []).length >= 6);
  assert.ok((adminJsx.match(/<PasswordInput/g) || []).length >= 4);
  assert.ok((publicJsx.match(/<PasswordInput/g) || []).length >= 3);
});

test("Landing, Auth A11y, alert live regions, and Citizen Dashboard copy meet Phase C contracts", () => {
  const mainJsx = readSrc("main.jsx");
  const publicJsx = readSrc("public.jsx");
  const css = readCss();

  assert.match(mainJsx, /aria-label=\{register \? "Citizen registration panel" : "Sign in panel"\}/);
  assert.match(mainJsx, /autoComplete="name"/);
  assert.match(mainJsx, /autoComplete="email"/);
  assert.match(mainJsx, /autoComplete="tel"/);
  assert.match(mainJsx, /type="submit" className="primary login-submit"/);
  assert.match(mainJsx, /role=\{toastState\.tone === "error" \? "alert" : "status"\}/);
  assert.match(mainJsx, /aria-live=\{toastState\.tone === "error" \? "assertive" : "polite"\}/);
  assert.match(mainJsx, /hero-sub-pair/);

  assert.match(publicJsx, /guided AI Assistant or the direct Report Issue form/i);
  assert.match(css, /\.pw-toggle[\s\S]*min-width:\s*44px/);
  assert.match(css, /\.landing-nav[\s\S]*grid-template-columns:\s*repeat\(4,\s*minmax\(0,\s*1fr\)\)/);
  assert.match(css, /\.landing-main:not\(\.is-info-active\)\s+\.login-card\s*\{\s*order:\s*-1;/);
});

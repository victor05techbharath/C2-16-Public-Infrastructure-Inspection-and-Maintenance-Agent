import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const readSrc = (rel) => readFileSync(resolve(__dirname, "../../frontend/src", rel), "utf8");
const readCss = () => readFileSync(resolve(__dirname, "../../static/style.css"), "utf8");

test("Assistant defaults collapsed on initial load and preserves ward-chat-prompt delivery", () => {
  const mainJsx = readSrc("main.jsx");
  const commonJsx = readSrc("common.jsx");

  assert.match(mainJsx, /const\s*\[\s*chatOpen\s*,\s*setChatOpen\s*\]\s*=\s*useState\(false\)/);
  assert.match(mainJsx, /setChatOpen\(false\)/);
  assert.match(mainJsx, /isOverlay=\{isOverlayChat\}/);
  assert.match(mainJsx, /onOpen=\{\(\) => setChatOpen\(true\)\}/);

  assert.match(commonJsx, /pendingPromptRef/);
  assert.match(commonJsx, /window\.addEventListener\("ward-chat-prompt"/);
  assert.match(commonJsx, /onOpen\?\.\(\)/);
  assert.match(commonJsx, /wizardActiveRef/);
  assert.match(commonJsx, /e\.key === "Escape"/);
  assert.match(commonJsx, /assistant-backdrop/);
});

test("Mobile navigation drawer enforces inert, Escape/backdrop dismissal, focus trap, scroll lock, and 44px touch targets", () => {
  const mainJsx = readSrc("main.jsx");
  const css = readCss();

  assert.match(mainJsx, /useMediaQuery\("\(max-width: 1023px\)"\)/);
  assert.match(mainJsx, /el\.inert\s*=\s*Boolean\(isMobileNav\s*&&\s*!navOpen\)/);
  assert.match(mainJsx, /aria-controls="ward-sidebar"/);
  assert.match(mainJsx, /aria-expanded=\{navOpen\}/);
  assert.match(mainJsx, /document\.body\.style\.overflow\s*=\s*"hidden"/);
  assert.match(mainJsx, /document\.body\.style\.position\s*=\s*"fixed"/);
  assert.match(mainJsx, /if\s*\(isMobileNav\)\s*setNavOpen\(false\)/);
  assert.match(mainJsx, /menuBtnRef\.current\?\.\s*focus\(\)/);
  assert.match(mainJsx, /drawer-backdrop/);

  assert.match(css, /@media\s*\(max-width:\s*1023px\)/);
  assert.match(css, /min-height:\s*44px/);
  assert.doesNotMatch(css, /\.sidebar\s*\{[^}]*position:\s*static/);
});

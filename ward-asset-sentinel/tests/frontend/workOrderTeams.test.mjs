import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));

test("Admin Orders page uses dedicated work-order-teams endpoint instead of overview", () => {
  const adminJsx = readFileSync(resolve(__dirname, "../../frontend/src/admin.jsx"), "utf8");
  const start = adminJsx.indexOf("export function Orders(");
  const end = adminJsx.indexOf("export function Users(");
  assert.ok(start !== -1 && end > start);
  const ordersSrc = adminJsx.slice(start, end);

  assert.match(ordersSrc, /useData\(\s*"work-order-teams"\s*\)/);
  assert.match(ordersSrc, /teamsState\.reload\(\)/);
  assert.doesNotMatch(ordersSrc, /useData\(\s*"overview"\s*\)/);
  assert.doesNotMatch(ordersSrc, /overview\.reload\(\)/);
});

test("Guided assignment wizard uses dedicated work-order-teams endpoint instead of overview", () => {
  const commonJsx = readFileSync(resolve(__dirname, "../../frontend/src/common.jsx"), "utf8");
  const start = commonJsx.indexOf("const startAssignWizard = async () =>");
  const end = commonJsx.indexOf("const handleOption = async (opt) =>");
  assert.ok(start !== -1 && end > start);
  const wizardSrc = commonJsx.slice(start, end);

  assert.match(wizardSrc, /Promise\.all\(\[\s*api\(\s*"orders"\s*\)\s*,\s*api\(\s*"work-order-teams"\s*\)\s*\]\)/);
  assert.doesNotMatch(wizardSrc, /api\(\s*"overview"\s*\)/);
});

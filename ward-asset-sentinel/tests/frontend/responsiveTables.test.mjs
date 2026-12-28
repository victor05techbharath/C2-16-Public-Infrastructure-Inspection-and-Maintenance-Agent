import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const readSrc = (rel) => readFileSync(resolve(__dirname, "../../frontend/src", rel), "utf8");
const readCss = () => readFileSync(resolve(__dirname, "../../static/style.css"), "utf8");

test("Responsive data tables preserve ARIA table roles, data-labels, and all fields/actions", () => {
  const adminJsx = readSrc("admin.jsx");
  const staffJsx = readSrc("staff.jsx");

  // Orders, Users, Settings Teams, RiskPolicy Audit, Schedule, and Jobs use resp-table + role="table"
  assert.ok((adminJsx.match(/className="resp-table /g) || []).length >= 4);
  assert.ok((adminJsx.match(/role="table"/g) || []).length >= 4);
  assert.ok((staffJsx.match(/className="resp-table /g) || []).length >= 2);
  assert.ok((staffJsx.match(/role="table"/g) || []).length >= 2);

  // Critical interactive fields preserved inside responsive cells
  assert.match(adminJsx, /data-label="Order"[\s\S]*formatOrderId\(o\.id\)/);
  assert.match(adminJsx, /data-label="Team"[\s\S]*aria-label=\{`Team for \$\{formatOrderId\(o\.id\)\}`\}/);
  assert.match(adminJsx, /data-label="Actions"[\s\S]*Deactivate[\s\S]*Reset PW/);
  assert.match(staffJsx, /data-label="Order"[\s\S]*formatOrderId\(o\.id\)/);
  assert.match(staffJsx, /data-label="Action"[\s\S]*Update[\s\S]*View/);
});

test("Settings mobile layout, asset detail jump helper, and map bounds stay structurally sound without overflow masking", () => {
  const adminJsx = readSrc("admin.jsx");
  const staffJsx = readSrc("staff.jsx");
  const commonJsx = readSrc("common.jsx");
  const css = readCss();

  // Phase E Settings headings & backend-accurate labels + responsive Audit table
  assert.match(adminJsx, /<h2>2\. Map &amp; Ward Configuration<\/h2>/);
  assert.match(adminJsx, /<h2>3\. Maintenance Team Capacity &amp; Dispatch Rules<\/h2>/);
  assert.match(adminJsx, /<span>Auto-triage new complaints with AI<\/span>/);
  assert.match(adminJsx, /Recent Settings &amp; Security Audit/);

  // Asset detail mobile jump helper
  assert.match(staffJsx, /id="assets-list-panel"/);
  assert.match(staffJsx, /id="asset-detail-panel"/);
  assert.match(staffJsx, /View Detail/);

  // Map canvas allows responsive height override on small screens & complaint scroll list stacks without overlap
  assert.doesNotMatch(commonJsx, /style=\{\{\s*width:\s*"100%",\s*height:\s*"100%",\s*minHeight:/);
  assert.match(css, /\.gmap-box\.tall:not\(\.leaflet-expanded\)/);
  assert.match(css, /\.complaint-scroll\s*\{[^}]*flex-direction:\s*column/);
  assert.match(css, /\.complaint-list-item\s*\{[^}]*flex:\s*0 0 auto;[^}]*height:\s*auto/);
  assert.match(css, /\.add-crew-form/);

  // Never rely on html/body overflow-x: hidden or clip to mask broken layout
  assert.doesNotMatch(css, /html,\s*body\s*\{[^}]*overflow-x:\s*(hidden|clip)/);
});

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { filterAssets, filterOrders, filterUsers, formatChatTime, parseChatTimestamp } from "../../frontend/src/phaseEUtils.js";

const __dirname = dirname(fileURLToPath(import.meta.url));
const readSrc = (rel) => readFileSync(resolve(__dirname, "../../frontend/src", rel), "utf8");
const readCss = () => readFileSync(resolve(__dirname, "../../static/style.css"), "utf8");

test("filterUsers filters by search text, role, and active/disabled status", () => {
  const sample = [
    { id: 1, name: "Administrator", username: "admin", email: "admin@ward.test", phone: "111", role: "admin", is_active: true },
    { id: 2, name: "Disabled Officer", username: "old_off", email: "old@ward.test", phone: "9876543210", role: "employee", is_active: false },
    { id: 3, name: "Legacy Disabled", username: "legacy", email: "", phone: "", role: "public", status: "disabled" },
    { id: 4, name: "Ravi Spark", username: "electric", email: "elec@ward.test", phone: "555-0199", role: "technician", is_active: true },
  ];

  assert.equal(filterUsers(sample).length, 4);
  assert.deepEqual(filterUsers(sample, { query: "RAVI" }).map((u) => u.id), [4]);
  assert.deepEqual(filterUsers(sample, { query: "old@ward" }).map((u) => u.id), [2]);
  assert.deepEqual(filterUsers(sample, { query: "98765" }).map((u) => u.id), [2]);
  assert.deepEqual(filterUsers(sample, { role: "technician" }).map((u) => u.id), [4]);
  assert.deepEqual(filterUsers(sample, { status: "active" }).map((u) => u.id), [1, 4]);
  assert.deepEqual(filterUsers(sample, { status: "disabled" }).map((u) => u.id), [2, 3]);
  assert.deepEqual(filterUsers(sample, { query: "officer", role: "employee", status: "disabled" }).map((u) => u.id), [2]);
});

test("filterAssets filters by ID, name, location, type, and risk band", () => {
  const sample = [
    { id: "SL-014", name: "Streetlight, pole 14", place: "School Road", type: "Streetlight", risk: { band: "Critical", score: 80 } },
    { id: "DR-007", name: "Storm drain 7", place: "Market junction", type: "Drain", risk: { band: "High", score: 70 } },
    { id: "RD-011", name: "Hospital Road", place: "Ward 4 North", type: "Road segment", risk: { band: "Low", score: 15 } },
  ];

  assert.deepEqual(filterAssets(sample, { query: "sl-014" }).map((a) => a.id), ["SL-014"]);
  assert.deepEqual(filterAssets(sample, { query: "Market" }).map((a) => a.id), ["DR-007"]);
  assert.deepEqual(filterAssets(sample, { type: "Drain" }).map((a) => a.id), ["DR-007"]);
  assert.deepEqual(filterAssets(sample, { riskBand: "Critical" }).map((a) => a.id), ["SL-014"]);
  assert.deepEqual(filterAssets(sample, { riskBand: "Low", type: "Road segment" }).map((a) => a.id), ["RD-011"]);
});

test("filterOrders filters by query, status, team, and excludes completed unless selected", () => {
  const sample = [
    { id: 1, asset_name: "Streetlight, pole 14", kind: "Detailed inspection", reason: "3 failures", status: "assigned", team: "Electrical crew" },
    { id: 2, asset_name: "Storm drain 7", kind: "Corrective repair", reason: "Flooding", status: "queued", team: "" },
    { id: 3, asset_name: "Booster pump 2", kind: "Replacement", reason: "Motor burned", status: "closed", team: "Pump mechanics" },
  ];

  // Completed excluded by default
  assert.deepEqual(filterOrders(sample).map((o) => o.id), [1, 2]);
  // Included when explicitly toggled
  assert.deepEqual(filterOrders(sample, { includeClosed: true }).map((o) => o.id), [1, 2, 3]);
  // Or when status === "closed"
  assert.deepEqual(filterOrders(sample, { status: "closed" }).map((o) => o.id), [3]);
  assert.deepEqual(filterOrders(sample, { team: "unassigned" }).map((o) => o.id), [2]);
  assert.deepEqual(filterOrders(sample, { query: "wo-2" }).map((o) => o.id), [2]);
  assert.deepEqual(filterOrders(sample, { query: "failures", team: "Electrical crew" }).map((o) => o.id), [1]);
});

test("formatChatTime normalizes UTC SQLite, MongoDB, and ISO timestamps consistently and handles invalid input", () => {
  const nowRef = new Date("2026-12-28T10:00:00Z");
  const sqliteUtc = "2026-12-28 04:05";
  const mongoUtc = "2026-12-28 04:05:00";
  const isoUtc = "2026-12-28T04:05:00Z";
  const isoOffset = "2026-12-28T09:35:00+05:30";
  const liveDate = new Date("2026-12-28T04:05:00Z");

  const expected = formatChatTime(liveDate, { now: nowRef, locale: "en-US", timeZone: "Asia/Kolkata" });
  assert.match(expected, /09:35\s*AM/i);
  assert.equal(formatChatTime(sqliteUtc, { now: nowRef, locale: "en-US", timeZone: "Asia/Kolkata" }), expected);
  assert.equal(formatChatTime(mongoUtc, { now: nowRef, locale: "en-US", timeZone: "Asia/Kolkata" }), expected);
  assert.equal(formatChatTime(isoUtc, { now: nowRef, locale: "en-US", timeZone: "Asia/Kolkata" }), expected);
  assert.equal(formatChatTime(isoOffset, { now: nowRef, locale: "en-US", timeZone: "Asia/Kolkata" }), expected);

  // Previous calendar day renders date + localized time
  const prevDay = formatChatTime("2026-12-27 18:30:00", { now: nowRef, locale: "en-US", timeZone: "UTC" });
  assert.match(prevDay, /Dec 27, 06:30\s*PM/i);

  // Missing or invalid inputs never throw or produce "Invalid Date"
  for (const bad of [null, undefined, "", "   ", "not-a-date", "2026-02-30 12:00", "2026-13-01 00:00"]) {
    assert.equal(parseChatTimestamp(bad), null);
    assert.equal(formatChatTime(bad, { now: nowRef, locale: "en-US", timeZone: "UTC" }), "");
  }
});

test("Settings QA-06, Filter QA-09, Assistant QA-12, and Phase D follow-up contracts are wired", () => {
  const adminJsx = readSrc("admin.jsx");
  const staffJsx = readSrc("staff.jsx");
  const commonJsx = readSrc("common.jsx");
  const css = readCss();

  // Settings headings ordered 1 -> 2 -> 3 -> 4 -> 5
  const h1 = adminJsx.indexOf("<h2>1. AI Agent & Demo Controls</h2>");
  const h2 = adminJsx.indexOf("<h2>2. Map &amp; Ward Configuration</h2>");
  const h3 = adminJsx.indexOf("<h2>3. Maintenance Team Capacity &amp; Dispatch Rules</h2>");
  const h4 = adminJsx.indexOf("<h2>4. Database, MongoDB Health & Exports</h2>");
  const h5 = adminJsx.indexOf("<h2>5. Account & Security</h2>");
  assert.ok(h1 !== -1 && h1 < h2 && h2 < h3 && h3 < h4 && h4 < h5);

  // Photo check disabled on MongoDB & accessible team capacity input labels
  assert.match(adminJsx, /disabled=\{!isSqlite\}/);
  assert.match(adminJsx, /unavailable on MongoDB/);
  assert.match(adminJsx, /aria-label=\{`Max capacity for \$\{t\.name\}`\}/);

  // No type="text" anywhere in admin.jsx; Uses Orders include_closed=1
  assert.doesNotMatch(adminJsx, /type="text"/);
  assert.match(adminJsx, /orders\?include_closed=1/);
  assert.match(staffJsx, /Filter assets by risk band/);

  // Assistant composer accessibility, normalized timestamps & toast clearance CSS
  assert.match(commonJsx, /aria-label="Message AI Assistant"/);
  assert.match(commonJsx, /aria-label="Select photo attachment"/);
  assert.match(commonJsx, /formatChatTime\(h\.time\)/);
  assert.match(css, /\.shell\.with-assistant ~ #toast/);
  assert.match(css, /env\(safe-area-inset-bottom\)/);
  assert.match(css, /\.assistant-input input\s*\{\s*flex:\s*1 1 0%;\s*width:\s*0;\s*min-width:\s*0;/);
  assert.match(css, /\.setting-toggle\s*\{[^}]*flex-wrap:\s*nowrap/);
  assert.match(css, /@media \(min-width: 901px\) and \(max-width: 1120px\)/);
});

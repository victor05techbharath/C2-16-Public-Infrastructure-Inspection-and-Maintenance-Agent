import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { requestApi } from "../../frontend/src/http.js";
import {
  buildRiskPolicyPatchPayload,
  getComplaintCriticalityMeta,
  getCriticalComplaintCount,
  isPhotoCheckSupported,
} from "../../frontend/src/policyContract.js";

const __dirname = dirname(fileURLToPath(import.meta.url));
const readSrc = (rel) => readFileSync(resolve(__dirname, "../../frontend/src", rel), "utf8");

test("requestApi supports GET, POST, PATCH, PUT, DELETE with X-Ward CSRF header and non-2xx handling", async () => {
  const calls = [];
  const mockFetch = async (url, options) => {
    calls.push({ url, options });
    return {
      ok: true,
      json: async () => ({ ok: true, method: options.method || "GET" }),
    };
  };

  await requestApi(mockFetch, "admin/risk-policy");
  assert.equal(calls[0].url, "/api/admin/risk-policy");
  assert.equal(calls[0].options.method, undefined);
  assert.equal(calls[0].options.headers["X-Ward"], "1");

  await requestApi(mockFetch, "login", { username: "admin", password: "pw" });
  assert.equal(calls[1].options.method, "POST");
  assert.equal(calls[1].options.headers["X-Ward"], "1");
  assert.equal(calls[1].options.headers["Content-Type"], "application/json");

  await requestApi(
    mockFetch,
    "admin/risk-policy",
    { complaint_criticality_threshold: 45, reason: "School zone tuning" },
    "PATCH",
  );
  assert.equal(calls[2].url, "/api/admin/risk-policy");
  assert.equal(calls[2].options.method, "PATCH");
  assert.equal(calls[2].options.headers["X-Ward"], "1");
  assert.equal(calls[2].options.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(calls[2].options.body), {
    complaint_criticality_threshold: 45,
    reason: "School zone tuning",
  });

  await requestApi(mockFetch, "items/1", { name: "x" }, "PUT");
  assert.equal(calls[3].options.method, "PUT");
  assert.equal(calls[3].options.headers["X-Ward"], "1");

  await requestApi(mockFetch, "items/1", undefined, "DELETE");
  assert.equal(calls[4].options.method, "DELETE");
  assert.equal(calls[4].options.headers["X-Ward"], "1");

  const errFetch = async () => ({
    ok: false,
    json: async () => ({ error: "Only super_admin may update risk policies." }),
  });
  await assert.rejects(
    () => requestApi(errFetch, "admin/risk-policy", { complaint_criticality_threshold: 45 }, "PATCH"),
    /Only super_admin may update risk policies\./,
  );
});

test("buildRiskPolicyPatchPayload validates strict integers 1..100 and DTO helpers distinguish missing vs zero", () => {
  assert.deepEqual(buildRiskPolicyPatchPayload("45", "  School zone  "), {
    complaint_criticality_threshold: 45,
    reason: "School zone",
  });
  assert.deepEqual(buildRiskPolicyPatchPayload(1, ""), { complaint_criticality_threshold: 1 });
  assert.deepEqual(buildRiskPolicyPatchPayload(100), { complaint_criticality_threshold: 100 });

  for (const bad of [0, 101, -5, 45.5, "45.5", "", "abc", null, undefined, true]) {
    assert.throws(() => buildRiskPolicyPatchPayload(bad));
  }

  assert.equal(getCriticalComplaintCount({ risk: { critical_complaints: 0 } }), 0);
  assert.equal(getCriticalComplaintCount({ risk: { critical_complaints: 3 } }), 3);
  assert.equal(getCriticalComplaintCount({ risk: {} }), null);
  assert.equal(getCriticalComplaintCount({}), null);

  assert.deepEqual(
    getComplaintCriticalityMeta({
      complaint_criticality: { score: 65, threshold: 60, is_critical: true, components: { urgency_high: 35 } },
    }),
    { score: 65, threshold: 60, isCritical: true, components: { urgency_high: 35 } },
  );
  assert.equal(getComplaintCriticalityMeta({ text: "Missing criticality" }), null);
});

test("Super Admin routing, contract endpoints, and deferred SQLite-only UI guards stay compliant", () => {
  const mainJsx = readSrc("main.jsx");
  const navJs = readSrc("navigation.js");
  const adminJsx = readSrc("admin.jsx");
  const staffJsx = readSrc("staff.jsx");
  const publicJsx = readSrc("public.jsx");
  const commonJsx = readSrc("common.jsx");

  // NAV: super_admin has policy tab; ordinary admin does NOT; registration has no role dropdown
  const navAdminStart = navJs.indexOf("admin: [");
  const navSuperStart = navJs.indexOf("super_admin: [");
  assert.ok(navAdminStart !== -1 && navSuperStart > navAdminStart);
  const adminNavBlock = navJs.slice(navAdminStart, navSuperStart);
  assert.doesNotMatch(adminNavBlock, /"policy"/);
  const superNavBlock = navJs.slice(navSuperStart, navJs.indexOf("};", navSuperStart));
  assert.match(superNavBlock, /\["policy",\s*"Risk Policy",\s*"shield"\]/);
  assert.match(commonJsx, /ROLE_CHAT_META\.super_admin\s*=\s*\{[\s\S]*Manage Risk Policy/);
  assert.match(commonJsx, /api\("agent\/history"\)/);
  assert.match(commonJsx, /api\("agent\/history",\s*null,\s*"DELETE"\)/);
  assert.doesNotMatch(adminJsx, /Chat with AI Assistant|type="text"/);
  assert.match(mainJsx, /agent:\s*<AgentLog\s+ai=\{me\.ai\}\s+go=\{(?:setTab|navigate)\}\s+openChat=\{\(\) => setChatOpen\(true\)\}\s*\/>/);
  assert.match(commonJsx, /Create Work Order/);
  const woDetailsJsx = readSrc("WorkOrderDetails.jsx");
  assert.match(woDetailsJsx, /WorkOrderDetailsModal/);
  assert.match(woDetailsJsx, /computeStageStates/);
  assert.match(woDetailsJsx, /Rework Loop Active/);
  assert.match(readSrc("api.js"), /if\s*\(\s*!path\s*\)/);

  // RiskPolicy contract alignment (no legacy /api/policy or 1-10 or {threshold, note})
  assert.match(adminJsx, /useData\("admin\/risk-policy"\)/);
  assert.match(adminJsx, /useData\("admin\/risk-policy\/audit"\)/);
  assert.match(adminJsx, /"PATCH"/);
  assert.doesNotMatch(adminJsx, /useData\("policy"\)/);
  assert.doesNotMatch(adminJsx, /run\(\s*"policy"/);
  assert.doesNotMatch(adminJsx, /max="10"/);

  // Unsupported legacy analysis / draft UI controls remain absent across all views
  for (const src of [adminJsx, staffJsx, publicJsx]) {
    assert.doesNotMatch(src, /approve-draft/);
    assert.doesNotMatch(src, /\/analyse/);
  }
  // Editable 5-panel Settings & Profile password controls exist for both backends
  assert.match(adminJsx, /api\("settings"/);
  assert.match(adminJsx, /api\("settings\/teams"/);
  assert.match(adminJsx, /api\("settings\/test-mongo"/);
  assert.match(adminJsx, /\/api\/settings\/export\/complaints/);
  assert.match(adminJsx, /api\("settings\/reset-demo"/);
  assert.match(adminJsx, /api\("account\/password"/);
  assert.match(publicJsx, /api\("account\/password"/);
  assert.doesNotMatch(staffJsx, /\ba\.policy\b|\ba\.complaints_list\b|\ba\.failures\b|\bc\.severity\b/);
});

test("Verify AI photo-check UI is gated by authoritative storage backend while other AI controls remain", () => {
  assert.equal(isPhotoCheckSupported({ ai: true, storage_backend: "sqlite", photo_check_supported: true }), true);
  assert.equal(isPhotoCheckSupported({ ai: true, storage_backend: "sqlite" }), true);
  assert.equal(isPhotoCheckSupported({ ai: true, storage_backend: "mongodb", photo_check_supported: false }), false);
  assert.equal(isPhotoCheckSupported({ ai: true, storage_backend: "mongodb" }), false);
  assert.equal(isPhotoCheckSupported({ ai: true, storage_backend: "sqlite", photo_check_supported: false }), false);
  assert.equal(isPhotoCheckSupported({ ai: false, storage_backend: "sqlite", photo_check_supported: true }), false);
  assert.equal(isPhotoCheckSupported({ ai: true }), false);
  assert.equal(isPhotoCheckSupported(null), false);

  const mainJsx = readSrc("main.jsx");
  const staffJsx = readSrc("staff.jsx");
  assert.match(mainJsx, /verify:\s*<Verify\s+ai=\{me\.ai\}\s+storageBackend=\{me\.storage_backend\}\s+photoCheckSupported=\{isPhotoCheckSupported\(me\)\}/);
  assert.match(mainJsx, /agent:\s*<AgentLog\s+ai=\{me\.ai\}/);
  assert.match(mainJsx, /settings:\s*<Settings\s+ai=\{me\.ai\}\s+user=\{user\}/);
  assert.match(staffJsx, /\{canCheckPhoto\s*&&\s*o\.photo\s*&&/);
  assert.doesNotMatch(staffJsx, /\{ai\s*&&\s*o\.photo\s*&&/);
});

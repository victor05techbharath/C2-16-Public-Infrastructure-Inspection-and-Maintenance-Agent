import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { buildComplaintFormData } from "../../frontend/src/complaintPayload.js";
import {
  clearLocationResolveCache,
  formatDistanceMeters,
  resolveLocationContext,
} from "../../frontend/src/locationService.js";
import {
  NAV,
  OPS_TABS,
  getNavForRole,
  getOpsTabsForRole,
  nextTabIndex,
  resolveRouteForRole,
} from "../../frontend/src/navigation.js";
import {
  DEFAULT_THEME,
  THEME_STORAGE_KEY,
  applyTheme,
  getThemePreference,
  normalizeThemePreference,
  resolveEffectiveTheme,
  setThemePreference,
} from "../../frontend/src/theme.js";

const __dirname = dirname(fileURLToPath(import.meta.url));
const readSrc = (rel) => readFileSync(resolve(__dirname, "../../frontend/src", rel), "utf8");
const readCss = () => readFileSync(resolve(__dirname, "../../static/style.css"), "utf8");

test("Operations navigation consolidation preserves role separation, RBAC, and keyboard cycling", () => {
  for (const role of ["public", "employee", "technician", "admin", "super_admin"]) {
    const navKeys = getNavForRole(role).map(([k]) => k);
    const opsKeys = getOpsTabsForRole(role).map(([k]) => k);
    assert.ok(navKeys.includes("ops"), `Expected ops entry for ${role}`);
    assert.ok(opsKeys.length >= 1, `Expected Operations subtabs for ${role}`);
  }

  // Super Admin exclusively retains Risk Policy; non-super-admins never get policy or users/settings unless permitted
  assert.ok(NAV.super_admin.some(([k]) => k === "policy"));
  assert.ok(!NAV.admin.some(([k]) => k === "policy"));
  assert.ok(!NAV.public.some(([k]) => k === "users" || k === "settings"));
  assert.ok(!NAV.employee.some(([k]) => k === "users" || k === "settings"));
  assert.ok(!NAV.technician.some(([k]) => k === "users" || k === "settings"));

  // Direct subtab targets automatically resolve into Operations + active subtab
  assert.deepEqual(resolveRouteForRole("public", "track"), { tab: "ops", opsTab: "track" });
  assert.deepEqual(resolveRouteForRole("public", "report"), { tab: "ops", opsTab: "report" });
  assert.deepEqual(resolveRouteForRole("admin", "verify"), { tab: "ops", opsTab: "verify" });
  assert.deepEqual(resolveRouteForRole("admin", "agent"), { tab: "ops", opsTab: "agent" });
  assert.deepEqual(resolveRouteForRole("employee", "schedule"), { tab: "ops", opsTab: "schedule" });
  assert.deepEqual(resolveRouteForRole("technician", "jobs"), { tab: "ops", opsTab: "jobs" });

  // Disallowed routes fall back safely to role default
  assert.deepEqual(resolveRouteForRole("public", "policy"), { tab: "dashboard", opsTab: "track" });
  assert.deepEqual(resolveRouteForRole("admin", "policy"), { tab: "dashboard", opsTab: "orders" });

  // Keyboard tab navigation (ArrowRight, ArrowLeft, Home, End)
  assert.equal(nextTabIndex(0, 4, "ArrowRight"), 1);
  assert.equal(nextTabIndex(3, 4, "ArrowRight"), 0);
  assert.equal(nextTabIndex(0, 4, "ArrowLeft"), 3);
  assert.equal(nextTabIndex(2, 4, "Home"), 0);
  assert.equal(nextTabIndex(1, 4, "End"), 3);
  assert.equal(nextTabIndex(1, 4, "Enter"), -1);

  assert.equal(OPS_TABS.admin.length, 4);
});

test("Light theme is default and Dark/System preferences resolve and persist cleanly", () => {
  assert.equal(DEFAULT_THEME, "light");
  assert.equal(normalizeThemePreference(null), "light");
  assert.equal(normalizeThemePreference(""), "light");
  assert.equal(normalizeThemePreference("invalid"), "light");
  assert.equal(normalizeThemePreference("DARK"), "dark");
  assert.equal(normalizeThemePreference("system"), "system");

  assert.equal(resolveEffectiveTheme("light"), "light");
  assert.equal(resolveEffectiveTheme("dark"), "dark");

  const storage = new Map();
  const prevWindow = globalThis.window;
  const prevDoc = globalThis.document;
  try {
    const fakeDoc = { documentElement: { dataset: {} } };
    let darkMatch = true;
    globalThis.document = fakeDoc;
    globalThis.window = {
      localStorage: {
        getItem: (k) => (storage.has(k) ? storage.get(k) : null),
        setItem: (k, v) => storage.set(k, String(v)),
      },
      matchMedia: () => ({ matches: darkMatch }),
      dispatchEvent: () => {},
    };

    // Initial unset storage defaults to Light
    assert.equal(getThemePreference(), "light");
    assert.equal(applyTheme(getThemePreference()), "light");
    assert.equal(fakeDoc.documentElement.dataset.theme, "light");

    // Switching to Dark persists and updates dataset
    const dOut = setThemePreference("dark");
    assert.equal(dOut.effective, "dark");
    assert.equal(storage.get(THEME_STORAGE_KEY), "dark");
    assert.equal(fakeDoc.documentElement.dataset.theme, "dark");

    // Switching to System reflects system prefers-color-scheme
    const sDark = setThemePreference("system");
    assert.equal(sDark.effective, "dark");
    darkMatch = false;
    assert.equal(applyTheme("system"), "light");
  } finally {
    globalThis.window = prevWindow;
    globalThis.document = prevDoc;
  }

  const mainJsx = readSrc("main.jsx");
  const publicJsx = readSrc("public.jsx");
  const adminJsx = readSrc("admin.jsx");
  const css = readCss();
  assert.match(css, /:root\s*\{[\s\S]*color-scheme:\s*light;/);
  assert.match(css, /:root\[data-theme="dark"\]\s*\{[\s\S]*color-scheme:\s*dark;/);

  // Theme control must NEVER appear on public Landing page or global sidebar footer; ONLY in Profile & Settings
  assert.doesNotMatch(mainJsx, /ThemeControl/);
  assert.match(publicJsx, /<ThemeControl\s*\/>/);
  assert.match(adminJsx, /<ThemeControl\s*\/>/);
  for (const roleWithProfile of ["public", "employee", "technician"]) {
    assert.ok(NAV[roleWithProfile].some(([k]) => k === "profile"), `Expected Profile route for ${roleWithProfile}`);
  }
  for (const roleWithSettings of ["admin", "super_admin"]) {
    assert.ok(NAV[roleWithSettings].some(([k]) => k === "settings"), `Expected Settings route for ${roleWithSettings}`);
  }
});

test("Location resolution caches coordinates, formats distances, and buildComplaintFormData handles unmatched issues", async () => {
  clearLocationResolveCache();
  let fetchCalls = 0;
  const fakeFetch = async (url) => {
    fetchCalls += 1;
    return {
      ok: true,
      async json() {
        return {
          address_available: true,
          formatted_address: url.includes("17.7143")
            ? "Beach Road, Pandurangapuram, Visakhapatnam"
            : "MVP Main Road, MVP Colony, Visakhapatnam",
          nearby_assets: [],
        };
      },
    };
  };

  const r1 = await resolveLocationContext(17.7143, 83.3237, { fetcher: fakeFetch });
  const r2 = await resolveLocationContext(17.7143, 83.3237, { fetcher: fakeFetch });
  const r3 = await resolveLocationContext(17.7385, 83.3340, { fetcher: fakeFetch });

  assert.equal(fetchCalls, 2);
  assert.equal(r1.formatted_address, "Beach Road, Pandurangapuram, Visakhapatnam");
  assert.equal(r2.clientCached, true);
  assert.equal(r3.formatted_address, "MVP Main Road, MVP Colony, Visakhapatnam");

  assert.equal(formatDistanceMeters(145), "145 m away");
  assert.equal(formatDistanceMeters(1250), "1.25 km away");

  // Unmatched location complaint payload strips __UNMATCHED__ sentinel and includes resolved address/category
  const src = new FormData();
  src.set("asset_id", "__UNMATCHED__");
  src.set("text", "Streetlight pole sparking near beach promenade");
  src.set("reported_address", "Beach Road, Pandurangapuram, Visakhapatnam");
  src.set("issue_category", "Streetlight");
  const built = buildComplaintFormData(src, { lat: 17.7143, lng: 83.3237 });
  assert.equal(built.get("asset_id"), "");
  assert.equal(built.get("reported_address"), "Beach Road, Pandurangapuram, Visakhapatnam");
  assert.equal(built.get("issue_category"), "Streetlight");
  assert.equal(built.get("lat"), "17.7143");
  assert.equal(built.get("lng"), "83.3237");

  const publicJsx = readSrc("public.jsx");
  assert.match(publicJsx, /No registered asset found near this location/);
  assert.match(publicJsx, /resolveLocationContext/);
});

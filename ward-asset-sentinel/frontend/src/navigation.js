/** Role-based top-level navigation and Operations subtab definitions. */

export const NAV = {
  public: [
    ["dashboard", "Dashboard", "dashboard"],
    ["ops", "Operations", "complaints"],
    ["complaint_map", "Complaint Map", "pin"],
    ["profile", "Profile", "profile"],
  ],
  employee: [
    ["dashboard", "Dashboard", "dashboard"],
    ["ops", "Operations", "orders"],
    ["assets", "Assets", "assets"],
    ["complaint_map", "Complaint Map", "pin"],
    ["map", "Risk Map", "map"],
    ["profile", "Profile", "profile"],
  ],
  technician: [
    ["ops", "Operations", "orders"],
    ["map", "Assets Map", "map"],
    ["profile", "Profile", "profile"],
  ],
  admin: [
    ["dashboard", "Dashboard", "dashboard"],
    ["ops", "Operations", "orders"],
    ["assets", "Assets", "assets"],
    ["complaint_map", "Complaint Map", "pin"],
    ["map", "Risk Map", "map"],
    ["users", "Users", "users"],
    ["settings", "Settings", "settings"],
  ],
  super_admin: [
    ["dashboard", "Dashboard", "dashboard"],
    ["ops", "Operations", "orders"],
    ["assets", "Assets", "assets"],
    ["complaint_map", "Complaint Map", "pin"],
    ["map", "Risk Map", "map"],
    ["policy", "Risk Policy", "shield"],
    ["users", "Users", "users"],
    ["settings", "Settings", "settings"],
  ],
};

export const OPS_TABS = {
  public: [
    ["track", "My Complaints", "complaints"],
    ["report", "Report Issue", "report"],
  ],
  employee: [
    ["track", "Complaints", "complaints"],
    ["verify", "Verify Work", "check"],
    ["schedule", "Schedule & Reports", "analytics"],
    ["report", "Log Complaint", "report"],
  ],
  technician: [
    ["jobs", "My Work Orders", "orders"],
  ],
  admin: [
    ["orders", "Work Orders", "orders"],
    ["verify", "Verify Work", "check"],
    ["schedule", "Schedule", "clock"],
    ["agent", "AI Agent Log", "ai"],
  ],
  super_admin: [
    ["orders", "Work Orders", "orders"],
    ["verify", "Verify Work", "check"],
    ["schedule", "Schedule", "clock"],
    ["agent", "AI Agent Log", "ai"],
  ],
};

export function getNavForRole(role) {
  return NAV[role] || NAV.public;
}

export function getOpsTabsForRole(role) {
  return OPS_TABS[role] || [];
}

/**
 * Resolves a route key (either top-level like "assets" or an Operations subtab like "verify")
 * into `{ tab, opsTab }` strictly allowed for `role`.
 */
export function resolveRouteForRole(role, targetKey, currentOpsTab = null) {
  const nav = getNavForRole(role);
  const ops = getOpsTabsForRole(role);
  const defaultTab = nav[0]?.[0] || "dashboard";
  const defaultOps = ops[0]?.[0] || null;
  const fallbackOps = ops.some(([k]) => k === currentOpsTab) ? currentOpsTab : defaultOps;

  if (targetKey === "ops") {
    return { tab: "ops", opsTab: fallbackOps };
  }
  if (ops.some(([k]) => k === targetKey)) {
    return { tab: "ops", opsTab: targetKey };
  }
  if (nav.some(([k]) => k === targetKey)) {
    return { tab: targetKey, opsTab: fallbackOps };
  }
  return { tab: defaultTab, opsTab: defaultOps };
}

export function nextTabIndex(currentIndex, total, key) {
  if (!total || total <= 0) return -1;
  if (key === "ArrowRight") return (currentIndex + 1) % total;
  if (key === "ArrowLeft") return (currentIndex - 1 + total) % total;
  if (key === "Home") return 0;
  if (key === "End") return total - 1;
  return -1;
}

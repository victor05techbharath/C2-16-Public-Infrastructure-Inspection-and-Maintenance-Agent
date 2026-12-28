/** Pure filtering and timestamp helpers for WardSense Phase E (QA-09, QA-12). */

function normStr(val) {
  return String(val ?? "").trim().toLowerCase();
}

export function isUserActive(u) {
  return Boolean(u) && u.is_active !== false && u.status !== "disabled";
}

/** Filters Admin Users across name, username, email, phone, role, and active/disabled status. */
export function filterUsers(list = [], { query = "", role = "all", status = "all" } = {}) {
  const q = normStr(query);
  const roleFilter = String(role || "all");
  const statusFilter = String(status || "all");
  return (Array.isArray(list) ? list : []).filter((u) => {
    if (!u) return false;
    if (roleFilter !== "all" && u.role !== roleFilter) return false;
    const active = isUserActive(u);
    if (statusFilter === "active" && !active) return false;
    if (statusFilter === "disabled" && active) return false;
    if (q) {
      const hay = `${u.name || ""} ${u.username || ""} ${u.email || ""} ${u.phone || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

/** Filters Assets across id, name, location, type, and deterministic risk band. */
export function filterAssets(list = [], { query = "", type = "all", riskBand = "all" } = {}) {
  const q = normStr(query);
  const typeFilter = String(type || "all");
  const bandFilter = String(riskBand || "all").toLowerCase();
  return (Array.isArray(list) ? list : []).filter((a) => {
    if (!a) return false;
    if (typeFilter !== "all" && a.type !== typeFilter) return false;
    const band = String(a.risk?.band || "").toLowerCase();
    if (bandFilter !== "all" && band !== bandFilter) return false;
    if (q) {
      const hay = `${a.id || ""} ${a.name || ""} ${a.place || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

/** Filters Work Orders across order ID, asset, task, reason, status, assigned team, and completed toggle. */
export function filterOrders(list = [], { query = "", status = "all", team = "all", includeClosed = false } = {}) {
  const q = normStr(query);
  const statusFilter = String(status || "all");
  const teamFilter = String(team || "all");
  const showClosed = Boolean(includeClosed) || statusFilter === "closed";
  return (Array.isArray(list) ? list : []).filter((o) => {
    if (!o) return false;
    if (!showClosed && o.status === "closed") return false;
    if (statusFilter !== "all" && o.status !== statusFilter) return false;
    if (teamFilter === "unassigned") {
      if (o.team) return false;
    } else if (teamFilter !== "all" && o.team !== teamFilter) {
      return false;
    }
    if (q) {
      const rawId = String(o.id ?? "").trim();
      const formattedId = /^wo-/i.test(rawId) ? rawId : `WO-${rawId}`;
      const hay = `${formattedId} ${rawId} ${o.asset_name || ""} ${o.kind || ""} ${o.reason || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

/** Parses UTC SQLite/MongoDB or ISO-8601 timestamps into a Date without timezone ambiguity. */
export function parseChatTimestamp(raw) {
  if (raw == null || raw === "") return null;
  if (raw instanceof Date) {
    return Number.isNaN(raw.getTime()) ? null : raw;
  }
  if (typeof raw === "number") {
    const d = new Date(raw);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  const s = String(raw).trim();
  if (!s) return null;

  // SQLite ("YYYY-MM-DD HH:MM") or MongoDB ("YYYY-MM-DD HH:MM:SS") UTC strings
  const ymdHms = s.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?(Z|[+-]\d{2}:?\d{2})?$/i);
  if (ymdHms) {
    const [, yStr, mStr, dStr, hhStr, mmStr, ssStr = "00", msStr = "0", tz] = ymdHms;
    const year = Number(yStr);
    const month = Number(mStr);
    const day = Number(dStr);
    const hour = Number(hhStr);
    const min = Number(mmStr);
    const sec = Number(ssStr);
    if (month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || min > 59 || sec > 59) {
      return null;
    }
    if (!tz) {
      const ms = Number(msStr.slice(0, 3).padEnd(3, "0"));
      const utcMs = Date.UTC(year, month - 1, day, hour, min, sec, ms);
      const dt = new Date(utcMs);
      if (dt.getUTCFullYear() !== year || dt.getUTCMonth() !== month - 1 || dt.getUTCDate() !== day) {
        return null;
      }
      return dt;
    }
    // Offset or Z explicitly present — verify calendar day wasn't silently rolled by V8 (e.g. Feb 30)
    const normalizedIso = `${yStr}-${mStr}-${dStr}T${hhStr}:${mmStr}:${ssStr}${msStr ? "." + msStr.slice(0, 3) : ""}${tz.length === 5 && !tz.includes(":") ? tz.slice(0, 3) + ":" + tz.slice(3) : tz}`;
    const dt = new Date(normalizedIso);
    if (Number.isNaN(dt.getTime())) return null;
    const checkUtc = new Date(Date.UTC(year, month - 1, day));
    if (checkUtc.getUTCMonth() !== month - 1 || checkUtc.getUTCDate() !== day) {
      return null;
    }
    return dt;
  }

  return null;
}

/** Formats historical UTC strings and live Date instances into one consistent localized chat label. */
export function formatChatTime(raw, opts = {}) {
  const dt = parseChatTimestamp(raw);
  if (!dt) return "";
  const now = parseChatTimestamp(opts.now ?? new Date()) || new Date();
  const locale = opts.locale;
  const tzOpt = opts.timeZone ? { timeZone: opts.timeZone } : {};

  const dayKey = (d) =>
    new Intl.DateTimeFormat("en-CA", { ...tzOpt, year: "numeric", month: "2-digit", day: "2-digit" }).format(d);

  const timeStr = dt.toLocaleTimeString(locale, { ...tzOpt, hour: "2-digit", minute: "2-digit" });
  if (dayKey(dt) === dayKey(now)) {
    return timeStr;
  }
  const dateStr = dt.toLocaleDateString(locale, { ...tzOpt, month: "short", day: "numeric" });
  return `${dateStr}, ${timeStr}`;
}

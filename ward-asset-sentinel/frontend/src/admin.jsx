import React, { useContext, useEffect, useState } from "react";
import { api, useData } from "./api";
import { Field, Form, Icon, KpiCard, LeafletMapWidget, Loading, PasswordInput, Photo, Pill, ThemeControl, Toast, formatOrderId, useAction, values } from "./common";
import { WorkOrderDetailsModal } from "./WorkOrderDetails";
import { OSM_TILE_POLICY_NOTE } from "./geo";
import { buildRiskPolicyPatchPayload } from "./policyContract";
import { filterOrders, filterUsers } from "./phaseEUtils";

function TrendChart({ trend = [] }) {
  const w = 460;
  const h = 190;
  const pad = 28;
  const maxY = Math.max(4, ...trend.flatMap((d) => [d.inspections, d.complaints]));
  const pts = (key) =>
    trend
      .map((d, i) => {
        const x = pad + (i * (w - pad * 2)) / Math.max(1, trend.length - 1);
        const y = h - pad - (d[key] / maxY) * (h - pad * 2);
        return `${x},${y}`;
      })
      .join(" ");

  return (
    <svg viewBox={`0 0 ${w} ${h}`} style={{ width: "100%", height: "auto" }}>
      {[0, 0.25, 0.5, 0.75, 1].map((t) => {
        const y = h - pad - t * (h - pad * 2);
        return (
          <g key={t}>
            <line x1={pad} y1={y} x2={w - pad} y2={y} stroke="var(--chart-grid)" />
            <text x={4} y={y + 4} fill="var(--muted)" fontSize="10">{Math.round(t * maxY)}</text>
          </g>
        );
      })}
      {trend.length > 1 && (
        <>
          <polyline fill="none" stroke="#3b82f6" strokeWidth="2.5" points={pts("inspections")} />
          <polyline fill="none" stroke="#8b5cf6" strokeWidth="2.5" points={pts("complaints")} />
        </>
      )}
      {trend.map((d, i) => {
        const x = pad + (i * (w - pad * 2)) / Math.max(1, trend.length - 1);
        const yi = h - pad - (d.inspections / maxY) * (h - pad * 2);
        const yc = h - pad - (d.complaints / maxY) * (h - pad * 2);
        return (
          <g key={d.label + i}>
            <circle cx={x} cy={yi} r="3.5" fill="#3b82f6" />
            <circle cx={x} cy={yc} r="3.5" fill="#8b5cf6" />
            <text x={x} y={h - 8} fill="var(--muted)" fontSize="11" textAnchor="middle">{d.label}</text>
          </g>
        );
      })}
    </svg>
  );
}

export function AdminAnalytics({ openAsset }) {
  const analytics = useData("analytics");
  const assets = useData("assets");
  return (
    <Loading state={analytics}>{(d) => (
      <div className="stack">
        <div className="row between">
          <div>
            <h1>Admin Analytics</h1>
            <p className="muted">City insights, risk hotspots, and inspection trends.</p>
          </div>
        </div>

        <section className="stats">
          <KpiCard tone="blue" icon="assets" label="Total Assets" value={d.assets_total} />
          <KpiCard tone="green" icon="complaints" label="Total Complaints" value={d.complaints.total} />
          <KpiCard tone="amber" icon="clock" label="Avg Resolution Time" value={`${d.avg_resolution_days} days`} />
          <KpiCard tone="purple" icon="report" label="High-Risk Assets" value={d.high_risk} />
        </section>

        <div className="grid-2">
          <div className="panel">
            <div className="row between" style={{ marginBottom: 10 }}>
              <h2>Ward Risk Map</h2>
              <div className="row muted" style={{ fontSize: 12 }}>
                <span><span className="dot" style={{ background: "#ef4444" }} />High ({d.high_risk})</span>
                <span><span className="dot" style={{ background: "#f59e0b" }} />Medium ({d.medium_risk})</span>
                <span><span className="dot" style={{ background: "#22c55e" }} />Low ({d.low_risk})</span>
              </div>
            </div>
            <LeafletMapWidget
              mode="assets"
              points={(assets.data || []).map((a) => ({ ...a, provenance: "synthetic_asset" }))}
              height={290}
              provenanceNotice="Synthetic demo positions projected from ward grid"
              onSelect={(p) => openAsset?.(p.id)}
            />
          </div>

          <div className="panel">
            <div className="row between" style={{ marginBottom: 10 }}>
              <h2>Inspection Trend</h2>
              <div className="row muted" style={{ fontSize: 12 }}>
                <span><span className="dot" style={{ background: "#3b82f6" }} />Inspections</span>
                <span><span className="dot" style={{ background: "#8b5cf6" }} />Complaints</span>
              </div>
            </div>
            <TrendChart trend={d.trend} />
          </div>
        </div>
      </div>
    )}</Loading>
  );
}

export function Orders({ user }) {
  const [includeClosed, setIncludeClosed] = useState(false);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [teamFilter, setTeamFilter] = useState("all");
  const state = useData(includeClosed ? "orders?include_closed=1" : "orders");
  const teamsState = useData("work-order-teams");
  const [activeOrderId, setActiveOrderId] = useState(null);
  const [busy, run] = useAction();
  const teams = teamsState.data ?? [];
  const hasFilters = Boolean(query.trim() || statusFilter !== "all" || teamFilter !== "all" || includeClosed);
  const clearFilters = () => {
    setQuery("");
    setStatusFilter("all");
    setTeamFilter("all");
    setIncludeClosed(false);
  };
  return (
    <div className="stack">
      <Loading state={state} empty={includeClosed ? "No work orders found." : "No active work orders right now."}>{(list) => {
        const filtered = filterOrders(list, {
          query,
          status: statusFilter,
          team: teamFilter,
          includeClosed,
        });
        const teamOptions = Array.from(new Set([
          ...teams.map((t) => t.name),
          ...list.map((o) => o.team).filter(Boolean),
        ]));
        return (
        <div className="panel resp-table-panel">
          <div className="row between" style={{ gap: 10 }}>
            <h2>Work Orders</h2>
            <span className="muted filter-count" style={{ fontSize: 12 }}>
              Showing {filtered.length} of {list.length} work orders
            </span>
          </div>
          <div className="filter-bar" role="search" aria-label="Filter work orders">
            <input
              type="search"
              aria-label="Search work orders"
              placeholder="Search order ID, asset, task, or reason…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <select
              aria-label="Filter work orders by status"
              value={statusFilter}
              onChange={(e) => {
                const next = e.target.value;
                setStatusFilter(next);
                if (next === "closed") setIncludeClosed(true);
              }}
            >
              <option value="all">All Statuses</option>
              <option value="queued">queued</option>
              <option value="assigned">assigned</option>
              <option value="in_progress">in_progress</option>
              <option value="review">review</option>
              <option value="closed">closed</option>
            </select>
            <select
              aria-label="Filter work orders by team"
              value={teamFilter}
              onChange={(e) => setTeamFilter(e.target.value)}
            >
              <option value="all">All Teams</option>
              <option value="unassigned">Unassigned</option>
              {teamOptions.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
            <label className="row filter-check">
              <input
                type="checkbox"
                checked={includeClosed}
                onChange={(e) => {
                  const next = e.target.checked;
                  setIncludeClosed(next);
                  if (!next && statusFilter === "closed") setStatusFilter("all");
                }}
              />
              <span>Show completed</span>
            </label>
            <button type="button" className="btn-sm" disabled={!hasFilters} onClick={clearFilters}>
              Clear Filters
            </button>
          </div>
          {filtered.length === 0 ? (
            <div className="empty-filter-state">
              <p className="muted">No work orders match the active filters.</p>
              <button type="button" className="btn-sm" onClick={clearFilters}>Clear Filters</button>
            </div>
          ) : (
          <table className="resp-table resp-table-wide" role="table" style={{ marginTop: 10 }}>
            <thead role="rowgroup"><tr role="row"><th role="columnheader">Order</th><th role="columnheader">Asset</th><th role="columnheader">Task and reason</th><th role="columnheader">Due</th><th role="columnheader">Status</th><th role="columnheader">Team</th><th role="columnheader">Lifecycle</th></tr></thead>
            <tbody role="rowgroup">{filtered.map((o) => (
              <tr key={o.id} role="row">
                <td role="cell" data-label="Order" className="wo-id-cell"><b>{formatOrderId(o.id)}</b>{o.escalated ? " ⚠" : ""}</td>
                <td role="cell" data-label="Asset">{o.asset_name}</td>
                <td role="cell" data-label="Task & reason" className="wide"><b>{o.kind}</b><br /><span className="muted">{o.reason}</span></td>
                <td role="cell" data-label="Due">{o.due_on}</td>
                <td role="cell" data-label="Status"><Pill tone={o.status === "closed" ? "Resolved" : o.status === "review" || o.status === "in_progress" ? "InProgress" : "Pending"}>{o.status}</Pill><Photo name={o.photo} label="Proof" /></td>
                <td role="cell" data-label="Team" className="wo-team-cell">{o.status === "queued" || o.status === "assigned" || o.status === "in_progress" ? (
                  <select aria-label={`Team for ${formatOrderId(o.id)}`} value={o.team ?? ""} disabled={busy}
                    onChange={(e) => run(`orders/${o.id}/assign`, { team: e.target.value }, "Assigned.", () => { state.reload(); teamsState.reload(); })}>
                    <option value="" disabled>Choose team</option>
                    {teams.map((t) => <option key={t.name} value={t.name}>{t.name}</option>)}
                  </select>
                ) : o.team}</td>
                <td role="cell" data-label="Lifecycle"><button type="button" className="btn-sm" onClick={() => setActiveOrderId(o.id)}>Details</button></td>
              </tr>
            ))}</tbody>
          </table>
          )}
        </div>
        );
      }}</Loading>
      <div className="panel">
        <h2>Team workload</h2>
        {teams.map((t) => (
          <div className="factor" key={t.name}>
            <span>{t.name} ({t.skill})</span>
            <meter max={t.capacity} value={t.load} />
            <span className="muted">{t.load}/{t.capacity}</span>
          </div>
        ))}
      </div>
      {activeOrderId && (
        <WorkOrderDetailsModal
          orderId={activeOrderId}
          user={user || { role: "admin" }}
          onClose={() => setActiveOrderId(null)}
          onUpdated={() => { state.reload(); teamsState.reload(); }}
        />
      )}
    </div>
  );
}

export function Users({ currentUser }) {
  const state = useData("users");
  const teamsState = useData("work-order-teams");
  const [role, setRole] = useState("employee");
  const [query, setQuery] = useState("");
  const [roleFilter, setRoleFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");
  const [issuedTemp, setIssuedTemp] = useState(null);
  const [busy, run, addUserErr, clearAddUserErr, setAddUserErr] = useAction();
  const roles = currentUser?.role === "super_admin"
    ? ["employee", "technician", "admin", "super_admin", "public"]
    : ["employee", "technician", "admin", "public"];
  const hasFilters = Boolean(query.trim() || roleFilter !== "all" || statusFilter !== "all");
  const clearFilters = () => {
    setQuery("");
    setRoleFilter("all");
    setStatusFilter("all");
  };
  return (
    <div className="split split-table-first">
      <Loading state={state}>{(list) => {
        const filtered = filterUsers(list, { query, role: roleFilter, status: statusFilter });
        const roleOptions = Array.from(new Set(["super_admin", "admin", "employee", "technician", "public", ...list.map((u) => u.role).filter(Boolean)]));
        return (
        <div className="panel resp-table-panel">
          <div className="row between" style={{ gap: 10 }}>
            <h2>Registered Users</h2>
            <span className="muted filter-count" style={{ fontSize: 12 }}>
              Showing {filtered.length} of {list.length} users
            </span>
          </div>
          <div className="filter-bar" role="search" aria-label="Filter users">
            <input
              type="search"
              aria-label="Search users"
              placeholder="Search name, username, email, phone…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <select
              aria-label="Filter users by role"
              value={roleFilter}
              onChange={(e) => setRoleFilter(e.target.value)}
            >
              <option value="all">All Roles</option>
              {roleOptions.map((r) => <option key={r} value={r}>{r}</option>)}
            </select>
            <select
              aria-label="Filter users by status"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
            >
              <option value="all">All Statuses</option>
              <option value="active">Active</option>
              <option value="disabled">Disabled</option>
            </select>
            <button type="button" className="btn-sm" disabled={!hasFilters} onClick={clearFilters}>
              Clear Filters
            </button>
          </div>
          {issuedTemp && (
            <div className="advice" style={{ marginTop: 10 }}>
              <b>Temporary Password for {issuedTemp.username}:</b> <code>{issuedTemp.password}</code>
              <span className="muted" style={{ marginLeft: 8 }}>(Copy now; it will not be shown again.)</span>
            </div>
          )}
          {filtered.length === 0 ? (
            <div className="empty-filter-state">
              <p className="muted">No users match the active search or filter criteria.</p>
              <button type="button" className="btn-sm" onClick={clearFilters}>Clear Filters</button>
            </div>
          ) : (
          <table className="resp-table resp-table-users" role="table" style={{ marginTop: 10 }}>
            <thead role="rowgroup"><tr role="row"><th role="columnheader">User</th><th role="columnheader">Contact</th><th role="columnheader">Role / Team</th><th role="columnheader">Status</th><th role="columnheader">Actions</th></tr></thead>
            <tbody role="rowgroup">{filtered.map((u) => {
              const active = u.is_active !== false && u.status !== "disabled";
              const isSelf = currentUser && (u.username === currentUser.username);
              return (
                <tr key={u.id} role="row">
                  <td role="cell" data-label="User" className="user-identity-cell">
                    <b>{u.username}</b><br />
                    <span className="muted">{u.name}</span>
                  </td>
                  <td role="cell" data-label="Contact" className="wrap-cell">
                    <span className="muted">{u.email || "—"}</span>
                    {u.phone && <><br /><span className="muted">{u.phone}</span></>}
                  </td>
                  <td role="cell" data-label="Role / Team" className="user-identity-cell">
                    <Pill tone="Info">{u.role}</Pill>
                    {u.team && <><br /><span className="muted">{u.team}</span></>}
                  </td>
                  <td role="cell" data-label="Status">
                    <Pill tone={active ? "Low" : "Critical"}>{active ? "Active" : "Disabled"}</Pill>
                    {u.must_change_password && <><br /><span className="muted">Temp PW</span></>}
                  </td>
                  <td role="cell" data-label="Actions" className="wo-actions-cell">
                    <div className="row" style={{ gap: 6 }}>
                      {!isSelf && u.role !== "super_admin" && (
                        <button
                          type="button"
                          className="btn-sm"
                          disabled={busy}
                          onClick={() =>
                            run(
                              `users/${u.id}`,
                              { is_active: !active },
                              active ? "User deactivated." : "User reactivated.",
                              state.reload,
                              "PATCH",
                            )
                          }
                        >
                          {active ? "Deactivate" : "Activate"}
                        </button>
                      )}
                      {!isSelf && (u.role !== "super_admin" || currentUser?.role === "super_admin") && (
                        <button
                          type="button"
                          className="btn-sm"
                          disabled={busy}
                          onClick={() =>
                            run(
                              `users/${u.id}/reset-password`,
                              {},
                              "Temporary password issued.",
                              (res) => {
                                if (res?.temporary_password) {
                                  setIssuedTemp({ username: u.username, password: res.temporary_password });
                                }
                                state.reload();
                              },
                            )
                          }
                        >
                          Reset PW
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}</tbody>
          </table>
          )}
        </div>
        );
      }}</Loading>
      <div className="panel">
        <h2>Add a user</h2>
        {addUserErr && <div role="alert" className="form-error">{addUserErr}</div>}
        <Form
          onValidationError={(msg) => setAddUserErr(msg)}
          onSubmit={(d, form) =>
            run("users", values(d), "User added.", (res) => {
              if (res?.temporary_password) {
                setIssuedTemp({ username: res?.user?.username || d.get("username"), password: res.temporary_password });
              }
              form.reset();
              setRole("employee");
              state.reload();
            })
          }
        >
          <Field label="Name"><input name="name" autoComplete="name" required onChange={clearAddUserErr} /></Field>
          <Field label="Username (optional if email supplied)"><input name="username" autoComplete="username" onChange={clearAddUserErr} /></Field>
          <Field label="Email (optional)"><input name="email" type="email" autoComplete="email" onChange={clearAddUserErr} /></Field>
          <Field label="Phone (optional)"><input name="phone" type="tel" autoComplete="tel" onChange={clearAddUserErr} /></Field>
          <Field label="Password (leave blank for temporary password)">
            <PasswordInput name="password" autoComplete="new-password" minLength={8} onChange={clearAddUserErr} />
          </Field>
          <Field label="Role">
            <select name="role" value={role} onChange={(e) => setRole(e.target.value)}>
              {roles.map((r) => <option key={r}>{r}</option>)}
            </select>
          </Field>
          {role === "technician" && (
            <Field label="Team">
              <select name="team">{teamsState.data?.map((t) => <option key={t.name}>{t.name}</option>)}</select>
            </Field>
          )}
          <button type="submit" className="primary" disabled={busy}>Add user</button>
        </Form>
      </div>
    </div>
  );
}

export function AgentLog({ ai, go, openChat }) {
  const state = useData("log");
  const [busy, run] = useAction();
  const [lastSummary, setLastSummary] = useState("");

  return (
    <div className="stack">
      <div className="row between">
        <div className="row">
          <h1>AI Activity &amp; Batch Planning</h1>
          <Pill tone={ai ? "Low" : "Pending"}>{ai ? "⚡ Powered by Gemini" : "Rule Engine Active"}</Pill>
        </div>
        <div className="row">
          {openChat && (
            <button type="button" className="btn-sm" onClick={openChat}>
              <Icon name="ai" size={15} /> Open Unified Assistant
            </button>
          )}
          <button
            className="primary"
            disabled={busy}
            onClick={() =>
              run("agent/run", {}, "Planning run finished.", (r) => {
                setLastSummary(r?.summary || "Planning cycle completed.");
                state.reload();
              })
            }
          >
            {busy ? "Running…" : ai ? "Run AI planning cycle" : "Run rule check"}
          </button>
        </div>
      </div>

      {lastSummary && (
        <div className="advice">
          <b>Latest Planning Cycle Summary:</b>
          <div style={{ whiteSpace: "pre-wrap", marginTop: 4 }}>{lastSummary}</div>
        </div>
      )}

      <div className="panel">
        <div className="row between" style={{ marginBottom: 10 }}>
          <h2>System Activity Log</h2>
          {go && <button type="button" className="btn-sm" onClick={() => go("orders")}>Open Work Orders →</button>}
        </div>
        <Loading state={state} empty="No activity yet.">{(rows) => (
          <ul className="clean">{rows.slice(0, 30).map((r, i) => (
            <li key={i}><span className="muted" style={{ fontSize: 11 }}>{r.at.replace("T", " ")}</span><br />{r.message}</li>
          ))}</ul>
        )}</Loading>
      </div>
    </div>
  );
}

export function Settings({ ai, user, onSettingsSaved }) {
  const toast = useContext(Toast);
  const state = useData("settings");
  const [busy, setBusy] = useState(false);
  const [actErr, setActErr] = useState("");

  async function act(fn) {
    setBusy(true);
    setActErr("");
    try {
      return await fn();
    } catch (e) {
      setActErr(e?.message || "Action failed.");
      return null;
    } finally {
      setBusy(false);
    }
  }

  const [aiForm, setAiForm] = useState({
    ai_model: "gemini-3.5-flash-lite",
    ai_sim_mode: "ok",
    ai_auto_triage: true,
    ai_photo_check: true,
  });
  const [mapForm, setMapForm] = useState({
    ward_label: "WardSense",
    map_lat: "12.9716",
    map_lng: "77.5946",
    map_zoom: "14",
    map_theme: "dark",
  });
  const [teamCaps, setTeamCaps] = useState({});
  const [newTeam, setNewTeam] = useState({ name: "", skill: "Electrical", capacity: "3" });
  const [mongoRes, setMongoRes] = useState(null);
  const [confirmReset, setConfirmReset] = useState(false);
  const [pwForm, setPwForm] = useState({ current_password: "", new_password: "", confirm_password: "" });

  useEffect(() => {
    const s = state.data?.settings;
    if (s) {
      setAiForm({
        ai_model: s.ai_model || "gemini-3.5-flash-lite",
        ai_sim_mode: s.ai_sim_mode || "ok",
        ai_auto_triage: s.ai_auto_triage !== "0",
        ai_photo_check: s.ai_photo_check !== "0",
      });
      setMapForm({
        ward_label: s.ward_label || "WardSense",
        map_lat: String(s.map_lat ?? "12.9716"),
        map_lng: String(s.map_lng ?? "77.5946"),
        map_zoom: String(s.map_zoom ?? "14"),
        map_theme: s.map_theme || "dark",
      });
    }
    const teams = state.data?.teams;
    if (Array.isArray(teams)) {
      const caps = {};
      for (const t of teams) caps[t.name] = String(t.capacity ?? 3);
      setTeamCaps(caps);
    }
    const skills = state.data?.valid_skills;
    if (Array.isArray(skills) && skills.length && !skills.includes(newTeam.skill)) {
      setNewTeam((p) => ({ ...p, skill: skills[0] }));
    }
  }, [state.data]);

  async function saveAi(e) {
    e.preventDefault();
    const res = await act(() =>
      api("settings", {
        ai_model: aiForm.ai_model,
        ai_sim_mode: aiForm.ai_sim_mode,
        ai_auto_triage: aiForm.ai_auto_triage ? "1" : "0",
        ai_photo_check: aiForm.ai_photo_check ? "1" : "0",
      })
    );
    if (res?.settings) {
      onSettingsSaved?.(res.settings);
      toast("AI & Demo settings saved.");
      state.reload();
    }
  }

  async function saveMap(e) {
    e.preventDefault();
    const res = await act(() => api("settings", mapForm));
    if (res?.settings) {
      onSettingsSaved?.(res.settings);
      toast("Ward & Map settings saved.");
      state.reload();
    }
  }

  async function saveTeamCapacity(name) {
    const res = await act(() =>
      api("settings/teams", {
        action: "update",
        name,
        capacity: Number(teamCaps[name]),
      })
    );
    if (res?.teams) {
      toast(`Updated capacity for ${name}.`);
      state.reload();
    }
  }

  async function addCrew(e) {
    e.preventDefault();
    const res = await act(() =>
      api("settings/teams", {
        action: "create",
        name: newTeam.name,
        skill: newTeam.skill,
        capacity: Number(newTeam.capacity),
      })
    );
    if (res?.teams) {
      setNewTeam({ name: "", skill: state.data?.valid_skills?.[0] || "Electrical", capacity: "3" });
      toast("Maintenance crew added.");
      state.reload();
    }
  }

  async function runMongoTest() {
    setMongoRes(null);
    const res = await act(() => api("settings/test-mongo", {}));
    if (res) {
      setMongoRes(res);
      toast(res.ok ? "MongoDB connection healthy." : "MongoDB check reported not connected.");
    }
  }

  async function doResetDemo() {
    const res = await act(() => api("settings/reset-demo", {}));
    setConfirmReset(false);
    if (res?.ok) {
      toast(res.message || "Demo ward data restored.");
      state.reload();
    }
  }

  async function updatePassword(e) {
    e.preventDefault();
    if (pwForm.new_password !== pwForm.confirm_password) {
      toast("New passwords do not match.");
      return;
    }
    const res = await act(() =>
      api("account/password", {
        current_password: pwForm.current_password,
        new_password: pwForm.new_password,
      })
    );
    if (res?.ok) {
      setPwForm({ current_password: "", new_password: "", confirm_password: "" });
      toast("Password updated.");
      state.reload();
    }
  }

  if (state.loading && !state.data) return <Loading />;
  const data = state.data || {};
  const storage = data.storage || {};
  const isSqlite = (storage.backend || "sqlite") === "sqlite";
  const counts = storage.counts || {};
  const security = data.security || {};
  const teams = data.teams || [];
  const audit = data.audit || [];

  return (
    <div className="stack" style={{ gap: 18 }}>
      {actErr && <div className="panel form-error">{actErr}</div>}

      <div className="panel">
        <div className="row between" style={{ marginBottom: 10 }}>
          <div>
            <h2>Appearance &amp; Display Theme</h2>
            <p className="muted">Choose Light (default), Dark, or System appearance across dashboards, maps, tables, and charts.</p>
          </div>
        </div>
        <ThemeControl />
      </div>

      <div className="grid-2">
        <div className="panel">
          <h2>1. AI Agent & Demo Controls</h2>
          <div className="stack" style={{ marginTop: 12 }}>
            <div className="row between">
              <span>Interactive GIS Map</span>
              <Pill tone="Low">Leaflet + OpenStreetMap</Pill>
            </div>
            <div className="row between">
              <span>Gemini AI Agent</span>
              <Pill tone={ai ? "Low" : "Pending"}>{ai ? "Connected (Gemini AI)" : "Disabled"}</Pill>
            </div>
            <div className="row between">
              <span>Active Storage Backend</span>
              <Pill tone="Info">{storage.backend || "sqlite"}</Pill>
            </div>
          </div>
          <form className="stack" style={{ marginTop: 14 }} onSubmit={saveAi}>
            <Field label="Gemini Model">
              <select value={aiForm.ai_model} onChange={(e) => setAiForm({ ...aiForm, ai_model: e.target.value })}>
                {(data.available_models || ["gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3-flash-preview"]).map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </Field>
            <Field label="AI Simulation Mode (Demo / Resilience Testing)">
              <select value={aiForm.ai_sim_mode} onChange={(e) => setAiForm({ ...aiForm, ai_sim_mode: e.target.value })}>
                <option value="ok">Live AI (Normal Operation)</option>
                <option value="429">Simulate 429 Quota Exceeded Fallback</option>
                <option value="503">Simulate 503 Unavailable Fallback</option>
              </select>
            </Field>
            <label className="row setting-toggle" style={{ gap: 8, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={aiForm.ai_auto_triage}
                onChange={(e) => setAiForm({ ...aiForm, ai_auto_triage: e.target.checked })}
              />
              <span>Auto-triage new complaints with AI</span>
            </label>
            <label
              className={`row setting-toggle ${isSqlite ? "" : "is-unsupported"}`}
              style={{ gap: 8, cursor: isSqlite ? "pointer" : "not-allowed" }}
            >
              <input
                type="checkbox"
                checked={aiForm.ai_photo_check}
                disabled={!isSqlite}
                onChange={(e) => setAiForm({ ...aiForm, ai_photo_check: e.target.checked })}
              />
              <span>
                {isSqlite
                  ? "Enable AI proof-of-work photo verification (SQLite only)"
                  : "Enable AI proof-of-work photo verification (SQLite only — unavailable on MongoDB)"}
              </span>
              {!isSqlite && <Pill tone="Pending">SQLite Only</Pill>}
            </label>
            {!ai && (
              <p className="muted" style={{ fontSize: 12 }}>
                Gemini API key is not active; deterministic rules and simulation fallbacks remain enabled.
              </p>
            )}
            <div className="row">
              <button className="btn primary" type="submit">Save AI Controls</button>
            </div>
          </form>
        </div>

        <div className="panel">
          <h2>2. Map &amp; Ward Configuration</h2>
          <form className="stack" style={{ marginTop: 12 }} onSubmit={saveMap}>
            <Field label="Ward Display Label (Topbar)">
              <input
                value={mapForm.ward_label}
                maxLength={60}
                onChange={(e) => setMapForm({ ...mapForm, ward_label: e.target.value })}
              />
            </Field>
            <div className="grid-2">
              <Field label="Center Latitude">
                <input
                  type="number"
                  step="0.0001"
                  value={mapForm.map_lat}
                  onChange={(e) => setMapForm({ ...mapForm, map_lat: e.target.value })}
                />
              </Field>
              <Field label="Center Longitude">
                <input
                  type="number"
                  step="0.0001"
                  value={mapForm.map_lng}
                  onChange={(e) => setMapForm({ ...mapForm, map_lng: e.target.value })}
                />
              </Field>
            </div>
            <div className="grid-2">
              <Field label="Default Zoom (3–19)">
                <input
                  type="number"
                  min="3"
                  max="19"
                  value={mapForm.map_zoom}
                  onChange={(e) => setMapForm({ ...mapForm, map_zoom: e.target.value })}
                />
              </Field>
              <Field label="Map Tile Theme">
                <select value={mapForm.map_theme} onChange={(e) => setMapForm({ ...mapForm, map_theme: e.target.value })}>
                  <option value="dark">Dark Tactical</option>
                  <option value="standard">Standard Street</option>
                </select>
              </Field>
            </div>
            <div className="row">
              <button className="btn primary" type="submit">Save Map & Ward</button>
            </div>
            <p className="muted" style={{ fontSize: 12 }}>{OSM_TILE_POLICY_NOTE}</p>
          </form>
        </div>
      </div>

      <div className="panel resp-table-panel">
        <h2>3. Maintenance Team Capacity &amp; Dispatch Rules</h2>
        <div style={{ marginTop: 12 }}>
          <table className="resp-table resp-table-compact" role="table">
            <thead role="rowgroup">
              <tr role="row">
                <th role="columnheader">Crew Name</th>
                <th role="columnheader">Skill</th>
                <th role="columnheader">Active Load</th>
                <th role="columnheader">Max Capacity (1–50)</th>
                <th role="columnheader">Action</th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {teams.map((t) => (
                <tr key={t.name} role="row">
                  <td role="cell" data-label="Crew Name" className="wrap-cell"><b>{t.name}</b></td>
                  <td role="cell" data-label="Skill"><Pill tone="Info">{t.skill}</Pill></td>
                  <td role="cell" data-label="Active Load">{t.load} open / {t.capacity}</td>
                  <td role="cell" data-label="Max Capacity (1–50)" className="cap-cell">
                    <input
                      type="number"
                      min="1"
                      max="50"
                      aria-label={`Max capacity for ${t.name}`}
                      className="cap-num-input"
                      value={teamCaps[t.name] ?? String(t.capacity)}
                      onChange={(e) => setTeamCaps({ ...teamCaps, [t.name]: e.target.value })}
                    />
                  </td>
                  <td role="cell" data-label="Action">
                    <button className="btn-sm primary" type="button" onClick={() => saveTeamCapacity(t.name)}>
                      Update
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <form className="add-crew-form" style={{ marginTop: 14 }} onSubmit={addCrew}>
          <Field label="New Crew Name">
            <input
              placeholder="e.g. Ward East Lighting Crew"
              value={newTeam.name}
              onChange={(e) => setNewTeam({ ...newTeam, name: e.target.value })}
            />
          </Field>
          <Field label="Skill Specialty">
            <select value={newTeam.skill} onChange={(e) => setNewTeam({ ...newTeam, skill: e.target.value })}>
              {(data.valid_skills || ["Civil", "Electrical", "Fire safety", "Mechanical", "Sanitation"]).map((sk) => (
                <option key={sk} value={sk}>{sk}</option>
              ))}
            </select>
          </Field>
          <Field label="Capacity">
            <input
              type="number"
              min="1"
              max="50"
              className="cap-num-input"
              value={newTeam.capacity}
              onChange={(e) => setNewTeam({ ...newTeam, capacity: e.target.value })}
            />
          </Field>
          <button className="primary add-crew-btn" type="submit">Add Crew</button>
        </form>
      </div>

      <div className="grid-2">
        <div className="panel">
          <h2>4. Database, MongoDB Health & Exports</h2>
          <div className="stack storage-rows" style={{ marginTop: 12 }}>
            <div className="row between"><span className="muted">Database Target</span><b>{storage.db_file || "ward.db"}</b></div>
            <div className="row between"><span className="muted">Database Size</span><b>{storage.db_size_kb != null ? `${storage.db_size_kb} KB` : "Unavailable (Atlas managed)"}</b></div>
            <div className="row between"><span className="muted">Uploaded Photos</span><b>{storage.uploads_count ?? 0} files ({storage.uploads_kb != null ? `${storage.uploads_kb} KB` : "size unavailable"})</b></div>
            <div className="row between">
              <span className="muted">Records</span>
              <b>{counts.assets ?? 0} assets · {counts.complaints ?? 0} complaints · {counts.orders ?? 0} orders · {counts.users ?? 0} users</b>
            </div>
            <div className="row storage-actions" style={{ flexWrap: "wrap", gap: 8, marginTop: 6 }}>
              <button className="btn-sm primary" type="button" onClick={runMongoTest}>Test MongoDB Connection</button>
              <a className="btn-sm" href="/api/settings/export/complaints">Export Complaints CSV</a>
              <a className="btn-sm" href="/api/settings/export/orders">Export Orders CSV</a>
              <a className="btn-sm" href="/api/settings/export/audit">Export Audit CSV</a>
            </div>
            {mongoRes && (
              <div className="muted setting-status-box">
                MongoDB Health: <b>{mongoRes.ok ? "Connected" : "Not Connected"}</b>
                {mongoRes.db_name ? ` · DB: ${mongoRes.db_name}` : ""}
                {mongoRes.error ? ` · ${mongoRes.error}` : ""}
              </div>
            )}
            {!isSqlite && user?.role === "super_admin" && (
              <div className="setting-note muted" style={{ fontSize: 12, marginTop: 4 }}>
                Reset Demo Ward is disabled in MongoDB mode to protect shared Atlas staging/production data.
              </div>
            )}
            {user?.role === "super_admin" && isSqlite && (
              <div className="row between" style={{ marginTop: 8, paddingTop: 10, borderTop: "1px solid var(--line)" }}>
                <span className="muted" style={{ fontSize: 12 }}>Restore synthetic SQLite demo ward records (Super Admin only)</span>
                {!confirmReset ? (
                  <button className="btn-sm" type="button" onClick={() => setConfirmReset(true)}>Reset Demo Ward</button>
                ) : (
                  <div className="row" style={{ gap: 6 }}>
                    <button className="btn-sm btn-danger" type="button" onClick={doResetDemo}>Confirm Reset</button>
                    <button className="btn-sm" type="button" onClick={() => setConfirmReset(false)}>Cancel</button>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        <div className="panel">
          <h2>5. Account & Security</h2>
          <div className="stack" style={{ marginTop: 12 }}>
            <div className="row between"><span className="muted">Transport Security</span><Pill tone={security.https ? "Low" : "Pending"}>{security.https ? "HTTPS" : "Local HTTP"}</Pill></div>
            <div className="row between"><span className="muted">Max Photo Upload</span><b>{security.max_upload_mb ?? 6} MB</b></div>
            <div className="row between"><span className="muted">Login Rate Limit</span><b>{security.login_limit || "5 attempts / 300s"}</b></div>
            <div className="row between"><span className="muted">Maps API Key</span><Pill tone={security.maps_configured ? "Low" : "Pending"}>{security.maps_configured ? "Configured" : "Not Set"}</Pill></div>
          </div>
          <form className="stack" style={{ marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--line)" }} onSubmit={updatePassword}>
            <b>Change My Password ({user?.username})</b>
            <Field label="Current Password">
              <PasswordInput
                name="current_password"
                autoComplete="current-password"
                required
                value={pwForm.current_password}
                onChange={(e) => setPwForm({ ...pwForm, current_password: e.target.value })}
              />
            </Field>
            <div className="grid-2">
              <Field label="New Password (min 8 chars)">
                <PasswordInput
                  name="new_password"
                  autoComplete="new-password"
                  minLength={8}
                  required
                  value={pwForm.new_password}
                  onChange={(e) => setPwForm({ ...pwForm, new_password: e.target.value })}
                />
              </Field>
              <Field label="Confirm New Password">
                <PasswordInput
                  name="confirm_password"
                  autoComplete="new-password"
                  minLength={8}
                  required
                  value={pwForm.confirm_password}
                  onChange={(e) => setPwForm({ ...pwForm, confirm_password: e.target.value })}
                />
              </Field>
            </div>
            <div className="row">
              <button className="btn primary" type="submit">Update Password</button>
            </div>
          </form>
        </div>
      </div>

      {audit.length > 0 && (
        <div className="panel resp-table-panel">
          <h2>Recent Settings &amp; Security Audit</h2>
          <table className="resp-table resp-table-compact" role="table" style={{ marginTop: 10 }}>
            <thead role="rowgroup">
              <tr role="row"><th role="columnheader">Timestamp</th><th role="columnheader">Actor</th><th role="columnheader">Change</th></tr>
            </thead>
            <tbody role="rowgroup">
              {audit.map((a, idx) => (
                <tr key={idx} role="row">
                  <td role="cell" data-label="Timestamp" className="muted user-identity-cell">{a.at}</td>
                  <td role="cell" data-label="Actor" className="user-identity-cell"><b>{a.who}</b></td>
                  <td role="cell" data-label="Change" className="wrap-cell">{a.what}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function RiskPolicyConsole() {
  const toast = useContext(Toast);
  const state = useData("admin/risk-policy");
  const auditState = useData("admin/risk-policy/audit");
  const [busy, run] = useAction();
  const [thresholdDraft, setThresholdDraft] = useState(null);
  const [reasonDraft, setReasonDraft] = useState("");

  return (
    <Loading state={state}>{(d) => {
      const currentVal = thresholdDraft ?? d.complaint_criticality_threshold;
      const auditRows = Array.isArray(auditState.data) ? auditState.data : (d.audit_history || []);
      const scoring = d.complaint_scoring || {};
      const components = scoring.components || {};
      const weights = d.weights || {};
      const bands = d.bands || {};

      const submitPolicy = () => {
        let payload;
        try {
          payload = buildRiskPolicyPatchPayload(currentVal, reasonDraft);
        } catch (err) {
          toast(err.message);
          return;
        }
        run(
          "admin/risk-policy",
          payload,
          (res) => `Saved ${res.policy_id} v${res.version} (cutoff ${res.complaint_criticality_threshold}/100).`,
          () => {
            setThresholdDraft(null);
            setReasonDraft("");
            state.reload();
            auditState.reload();
            window.dispatchEvent(new Event("ward-refresh"));
          },
          "PATCH",
        );
      };

      return (
        <div className="stack">
          <div className="row between">
            <div>
              <h1>Risk Policy &amp; Audit</h1>
              <p className="muted">Configure the 0–100 complaint criticality threshold used by the deterministic asset risk engine.</p>
            </div>
            <div className="row">
              <Pill tone="Info">{d.policy_id}</Pill>
              <Pill tone="Info">Active v{d.version}</Pill>
            </div>
          </div>

          <div className="grid-2">
            <div className="panel stack">
              <div className="row between">
                <h2>Complaint Criticality Threshold</h2>
                <Pill tone={d.complaint_criticality_threshold <= 40 ? "Critical" : "Info"}>
                  {d.complaint_criticality_threshold}/100
                </Pill>
              </div>
              <p className="muted">
                Complaints scoring at or above <b>{d.complaint_criticality_threshold}/100</b> are marked critical and
                weighted by <b>{scoring.critical_complaint_multiplier ?? 1.5}x</b> within the fixed{" "}
                <b>{scoring.max_asset_risk_contribution ?? 15}-point</b> citizen complaint cap.
              </p>
              <Field label="Critical complaint threshold (1 to 100)">
                <input
                  type="number"
                  min="1"
                  max="100"
                  step="1"
                  disabled={busy}
                  value={currentVal ?? ""}
                  onChange={(e) => setThresholdDraft(e.target.value)}
                />
              </Field>
              <Field label="Policy change reason (optional)">
                <input
                  placeholder="Optional explanation for audit log"
                  maxLength={300}
                  disabled={busy}
                  value={reasonDraft}
                  onChange={(e) => setReasonDraft(e.target.value)}
                />
              </Field>
              <div className="locked-box">
                Last updated by <b>{d.updated_by}</b> ({d.updated_by_role}) at {d.updated_at}
                {d.reason ? ` · "${d.reason}"` : ""}
              </div>
              <div>
                <button className="primary" disabled={busy} onClick={submitPolicy}>
                  {busy ? "Saving…" : "Save New Policy Version"}
                </button>
              </div>
            </div>

            <div className="panel stack">
              <h2>Deterministic Model Reference</h2>
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>Complaint Criticality Scoring ({scoring.scale || "0_to_100"})</div>
                <div className="grid-2" style={{ gap: 8 }}>
                  {Object.entries(components).map(([k, v]) => (
                    <div key={k} className="row between locked-box" style={{ padding: "6px 10px" }}>
                      <span>{k.replaceAll("_", " ")}</span>
                      <b>+{v}</b>
                    </div>
                  ))}
                </div>
              </div>
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>100-Point Asset Risk Weights (Locked)</div>
                <div className="grid-2" style={{ gap: 8 }}>
                  {Object.entries(weights).map(([k, v]) => (
                    <div key={k} className="row between locked-box" style={{ padding: "6px 10px" }}>
                      <span>{k.replaceAll("_", " ")}</span>
                      <b>{v} pts</b>
                    </div>
                  ))}
                </div>
              </div>
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>Risk Bands</div>
                <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
                  {Object.entries(bands).map(([band, range]) => (
                    <Pill key={band} tone={band}>{band}: {Array.isArray(range) ? `${range[0]}–${range[1]}` : String(range)}</Pill>
                  ))}
                </div>
              </div>
            </div>
          </div>

          <div className="panel resp-table-panel">
            <div className="row between" style={{ marginBottom: 10 }}>
              <h2>Immutable Policy Audit History</h2>
              <span className="muted" style={{ fontSize: 12 }}>{auditRows.length} change record(s)</span>
            </div>
            {auditRows.length === 0 ? (
              <p className="muted">No policy threshold changes recorded yet.</p>
            ) : (
              <table className="resp-table resp-table-wide" role="table">
                <thead role="rowgroup">
                  <tr role="row">
                    <th role="columnheader">Audit ID</th>
                    <th role="columnheader">Timestamp</th>
                    <th role="columnheader">Actor</th>
                    <th role="columnheader">Action</th>
                    <th role="columnheader">Target</th>
                    <th role="columnheader">Threshold</th>
                    <th role="columnheader">Version</th>
                    <th role="columnheader">Reason</th>
                  </tr>
                </thead>
                <tbody role="rowgroup">
                  {auditRows.map((row) => (
                    <tr key={row.audit_id} role="row">
                      <td role="cell" data-label="Audit ID" className="wo-id-cell"><b>{row.audit_id}</b></td>
                      <td role="cell" data-label="Timestamp" className="muted">{row.timestamp}</td>
                      <td role="cell" data-label="Actor" className="wrap-cell">{row.actor_id} <span className="muted">({row.actor_role})</span></td>
                      <td role="cell" data-label="Action"><Pill tone="Info">{row.action}</Pill></td>
                      <td role="cell" data-label="Target">{row.target_id}</td>
                      <td role="cell" data-label="Threshold">{row.previous_threshold} → <b>{row.new_threshold}</b></td>
                      <td role="cell" data-label="Version">v{row.previous_version} → <b>v{row.new_version}</b></td>
                      <td role="cell" data-label="Reason" className="wide wrap-cell">{row.reason || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      );
    }}</Loading>
  );
}

export function RiskPolicy({ user }) {
  if (user?.role !== "super_admin") {
    return (
      <div className="panel narrow">
        <h2>Risk Policy Configuration</h2>
        <p className="muted" style={{ marginTop: 8 }}>
          Only a Super Admin can view or update the Complaint Criticality Policy. Backend authorization remains enforced.
        </p>
      </div>
    );
  }
  return <RiskPolicyConsole />;
}

import React, { useState } from "react";
import { api, useData } from "./api";
import { Field, Form, GoogleMapWidget, Icon, KpiCard, Loading, Photo, Pill, Toast, useAction, values } from "./common";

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
            <line x1={pad} y1={y} x2={w - pad} y2={y} stroke="rgba(107,148,255,0.14)" />
            <text x={4} y={y + 4} fill="#8ea4cc" fontSize="10">{Math.round(t * maxY)}</text>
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
            <text x={x} y={h - 8} fill="#8ea4cc" fontSize="11" textAnchor="middle">{d.label}</text>
          </g>
        );
      })}
    </svg>
  );
}

export function AdminAnalytics({ mapsKey, openAsset }) {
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
            <GoogleMapWidget
              mapsKey={mapsKey}
              points={(assets.data || []).map((a) => ({ ...a, x: a.map_x, y: a.map_y }))}
              height={290}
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

export function Orders() {
  const state = useData("orders");
  const overview = useData("overview");
  const [busy, run] = useAction();
  const teams = overview.data?.teams ?? [];
  return (
    <div className="stack">
      <Loading state={state} empty="No work orders yet. Run the agent.">{(list) => (
        <div className="panel scroll">
          <h2>Work Orders</h2>
          <table style={{ marginTop: 10 }}>
            <thead><tr><th>Order</th><th>Asset</th><th>Task and reason</th><th>Due</th><th>Status</th><th>Team</th></tr></thead>
            <tbody>{list.map((o) => (
              <tr key={o.id}>
                <td><b>WO-{o.id}</b>{o.escalated ? " ⚠" : ""}</td>
                <td>{o.asset_name}</td>
                <td className="wide"><b>{o.kind}</b><br /><span className="muted">{o.reason}</span></td>
                <td>{o.due_on}</td>
                <td><Pill tone={o.status === "closed" ? "Resolved" : o.status === "review" ? "InProgress" : "Pending"}>{o.status}</Pill><Photo name={o.photo} label="Proof" /></td>
                <td>{o.status === "queued" || o.status === "assigned" ? (
                  <select aria-label={`Team for WO-${o.id}`} value={o.team ?? ""} disabled={busy}
                    onChange={(e) => run(`orders/${o.id}/assign`, { team: e.target.value }, "Assigned.", () => { state.reload(); overview.reload(); })}>
                    <option value="" disabled>Choose team</option>
                    {teams.map((t) => <option key={t.name} value={t.name}>{t.name}</option>)}
                  </select>
                ) : o.team}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}</Loading>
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
    </div>
  );
}

export function Users() {
  const toast = React.useContext(Toast);
  const state = useData("users");
  const overview = useData("overview");
  const [role, setRole] = useState("employee");
  const [search, setSearch] = useState("");
  const [roleFilter, setRoleFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");
  const [issuedCreds, setIssuedCreds] = useState(null);
  const [editing, setEditing] = useState(null);
  const [editRole, setEditRole] = useState("employee");
  const [busy, run] = useAction();

  const teams = overview.data?.teams ?? [];

  const copyCreds = (creds) => {
    const txt = `Username: ${creds.user.username}\nEmail: ${creds.user.email || "—"}\nTemporary Password: ${creds.temporary_password}`;
    navigator.clipboard?.writeText(txt).then(() => toast("Credentials copied to clipboard.")).catch(() => toast("Copy manually from the card."));
  };

  const roleLabel = (r) => (r === "public" ? "Customer" : r.charAt(0).toUpperCase() + r.slice(1));

  return (
    <div className="stack">
      <div className="row between">
        <div>
          <h1>User &amp; Staff Management</h1>
          <p className="muted">Create Employee and Technician accounts, manage status, and issue temporary password resets.</p>
        </div>
      </div>

      {issuedCreds && (
        <div className="panel cred-banner">
          <div className="row between" style={{ alignItems: "flex-start" }}>
            <div className="stack" style={{ gap: 6 }}>
              <b>Temporary Credentials Ready — {issuedCreds.user.name} ({roleLabel(issuedCreds.user.role)})</b>
              <p className="muted">Share these credentials securely. This temporary password is shown once and must be changed on first login.</p>
              <div className="row" style={{ gap: 16, marginTop: 4 }}>
                <span><span className="muted">Username:</span> <code>{issuedCreds.user.username}</code></span>
                {issuedCreds.user.email && <span><span className="muted">Email:</span> <code>{issuedCreds.user.email}</code></span>}
                <span><span className="muted">Temporary Password:</span> <code className="temp-pw">{issuedCreds.temporary_password}</code></span>
              </div>
            </div>
            <div className="row">
              <button type="button" className="btn-sm primary" onClick={() => copyCreds(issuedCreds)}>
                <Icon name="copy" size={14} /> Copy
              </button>
              <button type="button" className="btn-sm" onClick={() => setIssuedCreds(null)}>Dismiss</button>
            </div>
          </div>
        </div>
      )}

      <div className="split">
        <Loading state={state}>{(list) => {
          const q = search.trim().toLowerCase();
          const filtered = list.filter((u) => {
            if (roleFilter !== "all" && u.role !== roleFilter) return false;
            if (statusFilter === "active" && !u.is_active) return false;
            if (statusFilter === "inactive" && u.is_active) return false;
            if (!q) return true;
            return (
              u.name.toLowerCase().includes(q) ||
              u.username.toLowerCase().includes(q) ||
              (u.email || "").toLowerCase().includes(q) ||
              (u.phone || "").toLowerCase().includes(q)
            );
          });

          return (
            <div className="panel scroll">
              <div className="row between" style={{ marginBottom: 12 }}>
                <h2>Registered Accounts ({filtered.length})</h2>
                <div className="row" style={{ gap: 8 }}>
                  <div className="search-wrap">
                    <Icon name="search" size={14} />
                    <input
                      aria-label="Search users"
                      placeholder="Search name, email, phone..."
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                    />
                  </div>
                  <select aria-label="Filter by role" value={roleFilter} onChange={(e) => setRoleFilter(e.target.value)}>
                    <option value="all">All Roles</option>
                    <option value="public">Customer</option>
                    <option value="employee">Employee</option>
                    <option value="technician">Technician</option>
                    <option value="admin">Admin</option>
                  </select>
                  <select aria-label="Filter by status" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                    <option value="all">All Status</option>
                    <option value="active">Active</option>
                    <option value="inactive">Inactive</option>
                  </select>
                </div>
              </div>

              <table>
                <thead>
                  <tr><th>User</th><th>Contact</th><th>Role</th><th>Team</th><th>Status</th><th>Actions</th></tr>
                </thead>
                <tbody>
                  {filtered.map((u) => (
                    <tr key={u.id} style={!u.is_active ? { opacity: 0.6 } : undefined}>
                      <td>
                        <b>{u.name}</b><br />
                        <span className="muted" style={{ fontSize: 12 }}>@{u.username}</span>
                      </td>
                      <td>
                        <span>{u.email || "—"}</span><br />
                        <span className="muted" style={{ fontSize: 12 }}>{u.phone || "—"}</span>
                      </td>
                      <td><Pill tone="Info">{roleLabel(u.role)}</Pill></td>
                      <td>{u.team || "—"}</td>
                      <td>
                        <div className="row" style={{ gap: 6 }}>
                          <Pill tone={u.is_active ? "Low" : "Critical"}>{u.is_active ? "Active" : "Inactive"}</Pill>
                          {u.must_change_password && <Pill tone="Pending">Temp PW</Pill>}
                        </div>
                      </td>
                      <td>
                        <div className="row" style={{ gap: 6 }}>
                          <button
                            type="button"
                            className="btn-sm"
                            onClick={() => {
                              setEditing(u);
                              setEditRole(u.role);
                            }}
                          >
                            <Icon name="edit" size={13} /> Edit
                          </button>
                          {u.role !== "admin" && (
                            <>
                              <button
                                type="button"
                                className="btn-sm"
                                disabled={busy}
                                onClick={() =>
                                  run(
                                    `users/${u.id}`,
                                    { is_active: !u.is_active },
                                    u.is_active ? "Account deactivated." : "Account activated.",
                                    () => state.reload(),
                                    "PATCH",
                                  )
                                }
                              >
                                {u.is_active ? "Deactivate" : "Activate"}
                              </button>
                              <button
                                type="button"
                                className="btn-sm"
                                disabled={busy}
                                onClick={() =>
                                  run(
                                    `users/${u.id}/reset-password`,
                                    {},
                                    "Temporary password generated.",
                                    (res) => {
                                      setIssuedCreds(res);
                                      state.reload();
                                    },
                                  )
                                }
                              >
                                Reset PW
                              </button>
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                  {filtered.length === 0 && (
                    <tr><td colSpan="6" className="muted">No matching accounts found.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          );
        }}</Loading>

        <div className="panel">
          <h2>Create Staff Account</h2>
          <p className="muted" style={{ marginBottom: 12 }}>
            Employee and Technician accounts receive a generated temporary password that must be changed on first sign-in.
          </p>
          <Form
            onSubmit={(d, form) =>
              run(
                "users",
                values(d),
                "Staff account created with temporary credentials.",
                (res) => {
                  setIssuedCreds(res);
                  form.reset();
                  setRole("employee");
                  state.reload();
                },
              )
            }
          >
            <Field label="Full Name"><input name="name" required placeholder="e.g. Rajesh Kumar" /></Field>
            <Field label="Email Address"><input name="email" type="email" required placeholder="staff@ward.gov.in" /></Field>
            <Field label="Phone Number"><input name="phone" type="tel" required placeholder="+91 98765 43210" /></Field>
            <Field label="Role">
              <select name="role" value={role} onChange={(e) => setRole(e.target.value)}>
                <option value="employee">Employee (Ward Officer)</option>
                <option value="technician">Technician (Field Crew)</option>
              </select>
            </Field>
            {role === "technician" && (
              <Field label="Assigned Team">
                <select name="team" required>
                  {teams.map((t) => <option key={t.name} value={t.name}>{t.name} ({t.skill})</option>)}
                </select>
              </Field>
            )}
            <button className="primary" disabled={busy}>Create Staff Account →</button>
          </Form>
        </div>
      </div>

      {editing && (
        <div className="modal-backdrop" onClick={() => setEditing(null)}>
          <div className="panel modal-card stack" onClick={(e) => e.stopPropagation()}>
            <div className="row between">
              <h2>Edit Account · @{editing.username}</h2>
              <button type="button" className="btn-sm" onClick={() => setEditing(null)}>Close</button>
            </div>
            <Form
              onSubmit={(d) => {
                const payload = {
                  name: d.get("name"),
                  email: d.get("email"),
                  phone: d.get("phone"),
                  is_active: d.has("is_active"),
                };
                if (editing.role !== "admin") {
                  payload.role = d.get("role");
                  if (d.get("role") === "technician") payload.team = d.get("team");
                }
                run(`users/${editing.id}`, payload, "Account updated.", () => {
                  setEditing(null);
                  state.reload();
                }, "PATCH");
              }}
            >
              <Field label="Full Name"><input name="name" required defaultValue={editing.name} /></Field>
              <Field label="Email Address"><input name="email" type="email" defaultValue={editing.email || ""} placeholder="Optional for legacy demo accounts" /></Field>
              <Field label="Phone Number"><input name="phone" type="tel" defaultValue={editing.phone || ""} placeholder="Optional for legacy demo accounts" /></Field>
              {editing.role !== "admin" && (
                <Field label="Role">
                  <select name="role" value={editRole} onChange={(e) => setEditRole(e.target.value)}>
                    <option value="employee">Employee</option>
                    <option value="technician">Technician</option>
                    <option value="public">Customer</option>
                  </select>
                </Field>
              )}
              {editing.role !== "admin" && editRole === "technician" && (
                <Field label="Assigned Team">
                  <select name="team" defaultValue={editing.team || teams[0]?.name}>
                    {teams.map((t) => <option key={t.name} value={t.name}>{t.name}</option>)}
                  </select>
                </Field>
              )}
              {editing.role !== "admin" && (
                <label className="row" style={{ gap: 8 }}>
                  <input type="checkbox" name="is_active" defaultChecked={editing.is_active} />
                  <span>Account Active</span>
                </label>
              )}
              <div className="row">
                <button className="primary" disabled={busy}>Save Changes</button>
                <button type="button" onClick={() => setEditing(null)}>Cancel</button>
              </div>
            </Form>
          </div>
        </div>
      )}
    </div>
  );
}

export function AgentLog({ ai, go }) {
  const state = useData("log");
  const [busy, run] = useAction();
  const [chatBusy, setChatBusy] = useState(false);
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState([
    {
      role: "ai",
      text: "Hello! I'm your WardSense AI Agent.\nYou can ask me to:\n• Check a complaint's risk\n• Find high-risk or recurring asset details\n• Suggest or run a maintenance plan",
    },
  ]);

  const ask = async (q) => {
    const text = (q ?? input).trim();
    if (!text || chatBusy) return;
    if (!q) setInput("");
    const next = [...messages, { role: "user", text }];
    setMessages(next);
    setChatBusy(true);
    try {
      const res = await api("agent/chat", { message: text, history: next.slice(-6) });
      setMessages([...next, { role: "ai", text: res.reply, actions: res.actions || [] }]);
      if (res.actions?.length) window.dispatchEvent(new Event("ward-refresh"));
      state.reload();
    } catch (e) {
      setMessages([...next, { role: "ai", text: `Error: ${e.message}` }]);
    } finally {
      setChatBusy(false);
    }
  };

  return (
    <div className="stack">
      <div className="row between">
        <div className="row">
          <h1>AI Agent</h1>
          <Pill tone="Info">Beta</Pill>
        </div>
        <div className="row">
          <Pill tone={ai ? "Low" : "Pending"}>{ai ? "⚡ Powered by Gemini" : "Rule Engine Active"}</Pill>
          <button
            className="primary"
            disabled={busy}
            onClick={() =>
              run("agent/run", {}, "Planning run finished.", (r) => {
                setMessages((m) => [...m, { role: "ai", text: `Planning Cycle Summary:\n${r.summary}` }]);
                state.reload();
              })
            }
          >
            {busy ? "Running…" : ai ? "Run AI planning cycle" : "Run rule check"}
          </button>
        </div>
      </div>

      <div className="agent-grid">
        <div className="panel chat-box">
          <div className="chat-messages">
            {messages.map((m, i) => (
              <div key={i} className={`chat-bubble ${m.role}`}>
                {m.text}
                {m.actions?.length > 0 && (
                  <div className="action-badges">
                    {m.actions.map((act, idx) => <span key={idx} className="action-badge">✓ {act}</span>)}
                  </div>
                )}
              </div>
            ))}
            {chatBusy && <div className="chat-bubble ai muted">Thinking…</div>}
          </div>
          <form
            className="chat-input-row"
            onSubmit={(e) => {
              e.preventDefault();
              ask();
            }}
          >
            <input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Ask a question about complaints, assets, or risk…"
              disabled={chatBusy}
            />
            <button className="primary" disabled={chatBusy || !input.trim()}>
              <Icon name="send" size={16} /> Send
            </button>
          </form>
        </div>

        <div className="stack">
          <div className="panel stack">
            <h2>Quick Actions</h2>
            <button className="quick-btn" onClick={() => ask("Which assets are currently high risk or recurring failures?")}>
              <Icon name="report" size={16} /> High Risk Assets
            </button>
            <button className="quick-btn" onClick={() => ask("Summarize all pending open complaints and their urgency.")}>
              <Icon name="complaints" size={16} /> Pending Complaints
            </button>
            <button className="quick-btn" onClick={() => ask("Which assets have overdue inspections right now?")}>
              <Icon name="clock" size={16} /> Maintenance Schedule
            </button>
            <button className="quick-btn" onClick={() => ask("Generate a concise ward status report with top 3 priorities.")}>
              <Icon name="analytics" size={16} /> Generate Report
            </button>
            {go && <button className="btn-sm" onClick={() => go("orders")}>Open Work Orders →</button>}
          </div>

          <div className="panel" style={{ maxHeight: 230, overflowY: "auto" }}>
            <h2>Activity Log</h2>
            <Loading state={state} empty="No activity yet.">{(rows) => (
              <ul className="clean">{rows.slice(0, 10).map((r, i) => (
                <li key={i}><span className="muted" style={{ fontSize: 11 }}>{r.at.replace("T", " ")}</span><br />{r.message}</li>
              ))}</ul>
            )}</Loading>
          </div>
        </div>
      </div>
    </div>
  );
}

export function Settings({ ai, mapsKey }) {
  return (
    <div className="panel narrow">
      <h2>System & API Integrations</h2>
      <div className="stack" style={{ marginTop: 14 }}>
        <div className="row between">
          <span>Google Maps JavaScript API</span>
          <Pill tone={mapsKey ? "Low" : "Pending"}>{mapsKey ? "Connected" : "SVG Fallback"}</Pill>
        </div>
        <div className="row between">
          <span>Gemini AI Agent</span>
          <Pill tone={ai ? "Low" : "Pending"}>{ai ? "Connected (Gemini AI)" : "Disabled"}</Pill>
        </div>
        <div className="row between">
          <span>Risk Rule Engine & Daily Scheduler</span>
          <Pill tone="Low">Active</Pill>
        </div>
      </div>
    </div>
  );
}

import React, { useState } from "react";
import { api, useData } from "./api";
import { Field, Form, Icon, KpiCard, LeafletMapWidget, Loading, Photo, Pill, useAction, values } from "./common";
import { OSM_TILE_POLICY_NOTE } from "./geo";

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

export function Users({ currentUser }) {
  const state = useData("users");
  const overview = useData("overview");
  const [role, setRole] = useState("employee");
  const [busy, run] = useAction();
  const roles = currentUser?.role === "super_admin"
    ? ["employee", "technician", "admin", "super_admin", "public"]
    : ["employee", "technician", "admin", "public"];
  return (
    <div className="split">
      <Loading state={state}>{(list) => (
        <div className="panel scroll">
          <h2>Registered Users</h2>
          <table style={{ marginTop: 10 }}>
            <thead><tr><th>Username</th><th>Name</th><th>Role</th><th>Team</th></tr></thead>
            <tbody>{list.map((u) => (
              <tr key={u.id}>
                <td><b>{u.username}</b></td><td>{u.name}</td><td><Pill tone="Info">{u.role}</Pill></td><td>{u.team || "—"}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}</Loading>
      <div className="panel">
        <h2>Add a user</h2>
        <Form onSubmit={(d, form) => run("users", values(d), "User added.", () => { form.reset(); setRole("employee"); state.reload(); })}>
          <Field label="Name"><input name="name" required /></Field>
          <Field label="Username"><input name="username" required /></Field>
          <Field label="Password (8 or more characters)"><input name="password" type="password" minLength="8" required /></Field>
          <Field label="Role">
            <select name="role" value={role} onChange={(e) => setRole(e.target.value)}>
              {roles.map((r) => <option key={r}>{r}</option>)}
            </select>
          </Field>
          {role === "technician" && (
            <Field label="Team">
              <select name="team">{overview.data?.teams.map((t) => <option key={t.name}>{t.name}</option>)}</select>
            </Field>
          )}
          <button className="primary" disabled={busy}>Add user</button>
        </Form>
      </div>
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

export function Settings({ ai, user, onSettingsSaved }) {
  const state = useData("settings");
  const [busy, run] = useAction();
  const [draft, setDraft] = useState(null);
  const [capEdits, setCapEdits] = useState({});
  const [mongoRes, setMongoRes] = useState(null);
  const [confirmReset, setConfirmReset] = useState(false);

  return (
    <Loading state={state}>{(d) => {
      const cfg = draft || d.settings;
      const setField = (k, v) => setDraft({ ...cfg, [k]: v });
      const saveCfg = (keys, msg) => {
        const payload = {};
        keys.forEach((k) => { payload[k] = cfg[k]; });
        run("settings", payload, msg, (res) => {
          setDraft(res.settings);
          state.reload();
          onSettingsSaved?.(res.settings);
        });
      };

      return (
        <div className="stack">
          <div className="row between">
            <div>
              <h1>Settings &amp; Administration</h1>
              <p className="muted">Configure AI agent controls, maintenance team capacities, map defaults, exports, and security.</p>
            </div>
            <Pill tone="Info">{cfg.ward_label || "WardSense"}</Pill>
          </div>

          <div className="grid-2">
            {/* 1. AI Agent & Demo Controls */}
            <div className="panel stack">
              <div className="row between">
                <h2>1. AI Agent &amp; Demo Controls</h2>
                <Pill tone={ai ? "Low" : "Pending"}>{ai ? "Gemini Key Active" : "Rule Fallback"}</Pill>
              </div>
              <Field label="AI Analysis Simulation Mode">
                <select value={cfg.ai_sim_mode || "ok"} onChange={(e) => setField("ai_sim_mode", e.target.value)}>
                  <option value="ok">Live Gemini AI (200 OK)</option>
                  <option value="429">Simulate 429 Quota Exceeded (3 retries + fallback)</option>
                  <option value="503">Simulate 503 Service Unavailable (3 retries + fallback)</option>
                </select>
              </Field>
              <Field label="Gemini Model">
                <select value={cfg.ai_model || "gemini-3.5-flash-lite"} onChange={(e) => setField("ai_model", e.target.value)}>
                  <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite (Recommended)</option>
                  <option value="gemini-flash-lite-latest">gemini-flash-lite-latest</option>
                  <option value="gemini-3-flash-preview">gemini-3-flash-preview</option>
                </select>
              </Field>
              <label className="row">
                <input
                  type="checkbox"
                  checked={cfg.ai_auto_triage === "1"}
                  onChange={(e) => setField("ai_auto_triage", e.target.checked ? "1" : "0")}
                />
                <span>Auto-triage new citizen complaints in background</span>
              </label>
              <label className="row">
                <input
                  type="checkbox"
                  checked={cfg.ai_photo_check === "1"}
                  onChange={(e) => setField("ai_photo_check", e.target.checked ? "1" : "0")}
                />
                <span>Enable AI proof-photo check on work-order verification</span>
              </label>
              <div>
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() => saveCfg(["ai_sim_mode", "ai_model", "ai_auto_triage", "ai_photo_check"], "AI settings saved.")}
                >
                  Save AI Settings
                </button>
              </div>
            </div>

            {/* 3. Map & Ward Configuration */}
            <div className="panel stack">
              <div className="row between">
                <h2>3. Map &amp; Ward Configuration</h2>
                <Pill tone="Low">Leaflet + OpenStreetMap</Pill>
              </div>
              <Field label="Municipality / Ward Label">
                <input value={cfg.ward_label || ""} onChange={(e) => setField("ward_label", e.target.value)} maxLength={80} />
              </Field>
              <div className="grid-3">
                <Field label="Default Lat">
                  <input type="number" step="0.0001" value={cfg.map_lat || "12.9716"} onChange={(e) => setField("map_lat", e.target.value)} />
                </Field>
                <Field label="Default Lng">
                  <input type="number" step="0.0001" value={cfg.map_lng || "77.5946"} onChange={(e) => setField("map_lng", e.target.value)} />
                </Field>
                <Field label="Default Zoom">
                  <input type="number" min="3" max="19" value={cfg.map_zoom || "14"} onChange={(e) => setField("map_zoom", e.target.value)} />
                </Field>
              </div>
              <Field label="Map Tile Style">
                <select value={cfg.map_theme || "dark"} onChange={(e) => setField("map_theme", e.target.value)}>
                  <option value="dark">Dark-Tinted Ward Map</option>
                  <option value="standard">Standard OpenStreetMap</option>
                </select>
              </Field>
              <div>
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() => saveCfg(["ward_label", "map_lat", "map_lng", "map_zoom", "map_theme"], "Map & ward settings saved.")}
                >
                  Save Map &amp; Ward Settings
                </button>
              </div>
              <p className="muted" style={{ fontSize: 12 }}>{OSM_TILE_POLICY_NOTE}</p>
            </div>
          </div>

          {/* 2. Maintenance Teams & Capacity */}
          <div className="panel stack">
            <h2>2. Maintenance Team Capacity &amp; Dispatch</h2>
            <div className="scroll">
              <table>
                <thead><tr><th>Team Name</th><th>Skill</th><th>Active Load</th><th>Max Capacity</th><th>Action</th></tr></thead>
                <tbody>
                  {d.teams.map((t) => {
                    const val = capEdits[t.name] ?? t.capacity;
                    return (
                      <tr key={t.name}>
                        <td><b>{t.name}</b></td>
                        <td><Pill tone="Info">{t.skill}</Pill></td>
                        <td>{t.load} assigned</td>
                        <td>
                          <input
                            type="number"
                            min="1"
                            max="50"
                            style={{ width: 84 }}
                            aria-label={`Capacity for ${t.name}`}
                            value={val}
                            onChange={(e) => setCapEdits({ ...capEdits, [t.name]: e.target.value })}
                          />
                        </td>
                        <td>
                          <button
                            className="btn-sm"
                            disabled={busy}
                            onClick={() =>
                              run("settings/teams", { name: t.name, capacity: Number(val) }, `Updated ${t.name} capacity.`, () => {
                                state.reload();
                                window.dispatchEvent(new Event("ward-refresh"));
                              })
                            }
                          >
                            Update
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <Form
              className="row"
              onSubmit={(fd, form) =>
                run("settings/teams", { action: "create", ...values(fd) }, "Maintenance team created.", () => {
                  form.reset();
                  state.reload();
                  window.dispatchEvent(new Event("ward-refresh"));
                })
              }
            >
              <input name="name" placeholder="New team name" required />
              <select name="skill">{d.skills.map((s) => <option key={s}>{s}</option>)}</select>
              <input name="capacity" type="number" min="1" max="50" defaultValue="2" style={{ width: 90 }} />
              <button disabled={busy}>+ Add Crew</button>
            </Form>
          </div>

          <div className="grid-2">
            {/* 4. Database, MongoDB Health & Exports */}
            <div className="panel stack">
              <h2>4. Database, MongoDB Health &amp; Exports</h2>
              <div className="stack" style={{ gap: 6 }}>
                <div className="row between"><span className="muted">Active Database</span><b>{d.storage.db_file} ({d.storage.db_size_kb} KB)</b></div>
                <div className="row between"><span className="muted">Uploaded Proof Photos</span><b>{d.storage.uploads_count} files ({d.storage.uploads_kb} KB)</b></div>
                <div className="row between">
                  <span className="muted">Records</span>
                  <b>{d.storage.counts.assets} assets · {d.storage.counts.complaints} complaints · {d.storage.counts.orders} orders · {d.storage.counts.audit_log} audits</b>
                </div>
              </div>
              <div className="row">
                <button
                  disabled={busy}
                  onClick={async () => {
                    const res = await run("settings/test-mongo", {}, null);
                    if (res) setMongoRes(res);
                  }}
                >
                  Test MongoDB Connection
                </button>
                <a className="btn-sm" href="/api/settings/export/complaints">Export Complaints CSV</a>
                <a className="btn-sm" href="/api/settings/export/orders">Export Orders CSV</a>
                <a className="btn-sm" href="/api/settings/export/audit">Export Audit CSV</a>
              </div>
              {mongoRes && (
                <div className={`advice ${mongoRes.ok ? "" : "fb"}`}>
                  <b>MongoDB ({mongoRes.configured ? (mongoRes.ok ? "Connected" : "Connection Failed") : "Not Configured"})</b>
                  <p>{mongoRes.message || mongoRes.error || `Replica set: ${mongoRes.set_name || "standalone"} · DB: ${mongoRes.db_name}`}</p>
                </div>
              )}
              {user?.role === "super_admin" && (
                <div style={{ borderTop: "1px solid var(--line)", paddingTop: 10 }}>
                  {!confirmReset ? (
                    <button disabled={busy} onClick={() => setConfirmReset(true)}>Reset &amp; Re-seed Demo Data</button>
                  ) : (
                    <div className="row">
                      <span className="muted" style={{ color: "#fca5a5" }}>Confirm reset of complaints, orders, and assets?</span>
                      <button
                        className="primary"
                        disabled={busy}
                        onClick={() =>
                          run("settings/reset-demo", {}, "Demo dataset reset and re-seeded.", () => {
                            setConfirmReset(false);
                            state.reload();
                            window.dispatchEvent(new Event("ward-refresh"));
                          })
                        }
                      >
                        Confirm Reset
                      </button>
                      <button disabled={busy} onClick={() => setConfirmReset(false)}>Cancel</button>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* 5. Account & Security */}
            <div className="panel stack">
              <h2>5. Account &amp; Security</h2>
              <div className="stack" style={{ gap: 6 }}>
                <div className="row between"><span className="muted">Signed in</span><b>{user?.name} ({user?.role})</b></div>
                <div className="row between"><span className="muted">HTTPS Secure Cookies</span><Pill tone={d.security.https ? "Low" : "Pending"}>{d.security.https ? "Enabled" : "Local HTTP Mode"}</Pill></div>
                <div className="row between"><span className="muted">Upload Limit / Login Throttle</span><b>{d.security.max_upload_mb} MB · {d.security.login_limit}</b></div>
              </div>
              <h3>Change My Password</h3>
              <Form
                onSubmit={(fd, form) =>
                  run("account/password", values(fd), "Password updated.", () => form.reset())
                }
              >
                <Field label="Current password"><input name="current_password" type="password" required /></Field>
                <Field label="New password (8 or more characters)"><input name="new_password" type="password" minLength="8" required /></Field>
                <button className="primary" disabled={busy}>Update Password</button>
              </Form>
            </div>
          </div>
        </div>
      );
    }}</Loading>
  );
}

export function RiskPolicy({ user }) {
  const state = useData("policy");
  const [busy, run] = useAction();
  const [threshold, setThreshold] = useState(null);
  const [note, setNote] = useState("");
  const canEdit = user?.role === "super_admin";

  return (
    <Loading state={state}>{(d) => {
      const currentVal = threshold ?? d.policy.threshold;
      return (
        <div className="stack">
          <div className="row between">
            <div>
              <h1>Risk Policy &amp; Audit</h1>
              <p className="muted">Configure complaint criticality threshold with version history and audit trail.</p>
            </div>
            <Pill tone="Info">Active: v{d.policy.version}</Pill>
          </div>

          <div className="grid-2">
            <div className="panel stack">
              <h2>Complaint criticality</h2>
              <p className="muted">
                Active policy v{d.policy.version}. A complaint is critical when its severity is at or above the threshold.
              </p>
              <Field label="Critical complaint threshold (1 to 10)">
                <input
                  type="number"
                  min="1"
                  max="10"
                  disabled={!canEdit || busy}
                  value={currentVal}
                  onChange={(e) => setThreshold(e.target.value)}
                />
              </Field>
              <Field label="Policy change note (optional)">
                <input
                  placeholder="Reason for threshold change"
                  disabled={!canEdit || busy}
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                />
              </Field>
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>Complaint weight in the 100-point score</div>
                <div className="locked-box">15 points, fixed. Changing the weight needs a separate agreed change.</div>
              </div>
              <div>
                <button
                  className="primary"
                  disabled={!canEdit || busy}
                  onClick={() =>
                    run(
                      "policy",
                      { threshold: Number(currentVal), note },
                      (res) => `Saved as v${res.policy.version}. Risk scores now use it.`,
                      () => { setThreshold(null); setNote(""); state.reload(); window.dispatchEvent(new Event("ward-refresh")); },
                    )
                  }
                >
                  Save new policy version
                </button>
              </div>
              {!canEdit && (
                <p className="muted" style={{ color: "#fca5a5" }}>
                  Only a Super Admin can change this policy. The backend refuses the request for any other role, so hiding the button is not the protection.
                </p>
              )}
            </div>

            <div className="panel scroll">
              <h2>Effect on current assets</h2>
              <table style={{ marginTop: 10 }}>
                <thead><tr><th>Asset</th><th>Critical complaints</th><th>Risk</th></tr></thead>
                <tbody>{d.assets.map((a) => (
                  <tr key={a.id}>
                    <td><b>{a.id}</b> · {a.name}</td>
                    <td><Pill tone={a.critical_complaints > 0 ? "Critical" : "Low"}>{a.critical_complaints}</Pill></td>
                    <td><Pill tone={a.band}>{a.score}/100 · {a.band}</Pill></td>
                  </tr>
                ))}</tbody>
              </table>
              <p className="muted" style={{ marginTop: 8, fontSize: 12 }}>
                Each stored assessment records the policy version it used, so earlier scores stay traceable.
              </p>
            </div>
          </div>

          <div className="grid-2">
            <div className="panel scroll">
              <h2>Policy versions</h2>
              <table style={{ marginTop: 10 }}>
                <thead><tr><th>Version</th><th>Threshold</th><th>Changed by</th><th>When</th></tr></thead>
                <tbody>{d.history.map((h) => (
                  <tr key={h.version}>
                    <td><b>v{h.version}</b>{h.version === d.policy.version ? " (active)" : ""}</td>
                    <td>{h.threshold}</td>
                    <td>{h.changed_by}</td>
                    <td className="muted">{h.changed_at}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>

            <div className="panel" style={{ maxHeight: 320, overflowY: "auto" }}>
              <h2>Audit log</h2>
              <ul className="clean" style={{ marginTop: 8 }}>
                {d.audit.map((e, i) => (
                  <li key={i}><span className="muted" style={{ fontSize: 11 }}>{e.at}</span><br /><b>{e.who}:</b> {e.what}</li>
                ))}
              </ul>
            </div>
          </div>
        </div>
      );
    }}</Loading>
  );
}

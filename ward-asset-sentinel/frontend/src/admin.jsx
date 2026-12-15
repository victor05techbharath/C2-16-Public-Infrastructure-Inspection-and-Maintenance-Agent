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
  const teamsState = useData("work-order-teams");
  const [busy, run] = useAction();
  const teams = teamsState.data ?? [];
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
                    onChange={(e) => run(`orders/${o.id}/assign`, { team: e.target.value }, "Assigned.", () => { state.reload(); teamsState.reload(); })}>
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
  const state = useData("users");
  const overview = useData("overview");
  const [role, setRole] = useState("employee");
  const [busy, run] = useAction();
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
              {["employee", "technician", "admin", "public"].map((r) => <option key={r}>{r}</option>)}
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

export function Settings({ ai }) {
  return (
    <div className="panel narrow">
      <h2>System & API Integrations</h2>
      <div className="stack" style={{ marginTop: 14 }}>
        <div className="row between">
          <span>Interactive GIS Map</span>
          <Pill tone="Low">Leaflet + OpenStreetMap</Pill>
        </div>
        <div className="row between">
          <span>Gemini AI Agent</span>
          <Pill tone={ai ? "Low" : "Pending"}>{ai ? "Connected (Gemini AI)" : "Disabled"}</Pill>
        </div>
        <div className="row between">
          <span>Risk Rule Engine & Daily Scheduler</span>
          <Pill tone="Low">Active</Pill>
        </div>
        <p className="muted" style={{ fontSize: 12 }}>{OSM_TILE_POLICY_NOTE}</p>
      </div>
    </div>
  );
}

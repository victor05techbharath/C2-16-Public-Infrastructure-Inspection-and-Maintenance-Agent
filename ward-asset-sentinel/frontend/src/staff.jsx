import React, { useEffect, useState } from "react";
import { useData } from "./api";
import { Field, Form, KpiCard, LeafletMapWidget, Loading, Photo, Pill, formatOrderId, useAction, values } from "./common";
import { WorkOrderDetailsModal } from "./WorkOrderDetails";
import { OSM_TILE_POLICY_NOTE } from "./geo";
import { getComplaintCriticalityMeta, getCriticalComplaintCount, isPhotoCheckSupported } from "./policyContract";
import { filterAssets } from "./phaseEUtils";

function RiskDonut({ high = 0, medium = 0, low = 0 }) {
  const total = Math.max(1, high + medium + low);
  const r = 48;
  const c = 2 * Math.PI * r;
  const hLen = (high / total) * c;
  const mLen = (medium / total) * c;
  const lLen = (low / total) * c;
  const highPct = Math.round((high / total) * 100);
  const medPct = Math.round((medium / total) * 100);
  const lowPct = Math.max(0, 100 - highPct - medPct);

  return (
    <div className="donut-wrap">
      <svg width="132" height="132" viewBox="0 0 132 132">
        <g transform="rotate(-90 66 66)">
          <circle cx="66" cy="66" r={r} fill="none" stroke="var(--chart-track)" strokeWidth="16" />
          <circle cx="66" cy="66" r={r} fill="none" stroke="#ef4444" strokeWidth="16" strokeDasharray={`${hLen} ${c}`} strokeDashoffset="0" />
          <circle cx="66" cy="66" r={r} fill="none" stroke="#f59e0b" strokeWidth="16" strokeDasharray={`${mLen} ${c}`} strokeDashoffset={-hLen} />
          <circle cx="66" cy="66" r={r} fill="none" stroke="#22c55e" strokeWidth="16" strokeDasharray={`${lLen} ${c}`} strokeDashoffset={-(hLen + mLen)} />
        </g>
        <text x="66" y="64" textAnchor="middle" fill="var(--ink-strong)" fontSize="20" fontWeight="700">{highPct}%</text>
        <text x="66" y="80" textAnchor="middle" fill="var(--muted)" fontSize="10">High Risk</text>
      </svg>
      <div className="legend-list">
        <div className="legend-row"><span><span className="dot" style={{ background: "#ef4444" }} />High Risk</span><b>{highPct}%</b></div>
        <div className="legend-row"><span><span className="dot" style={{ background: "#f59e0b" }} />Medium Risk</span><b>{medPct}%</b></div>
        <div className="legend-row"><span><span className="dot" style={{ background: "#22c55e" }} />Low Risk</span><b>{lowPct}%</b></div>
      </div>
    </div>
  );
}

export function OfficerDashboard({ go, openAsset }) {
  const analytics = useData("analytics");
  const complaints = useData("complaints");
  const assets = useData("assets");
  const [typeFilter, setTypeFilter] = useState("All");

  return (
    <Loading state={analytics}>{(d) => {
      const assetList = assets.data || [];
      const filteredAssets = typeFilter === "All" ? assetList : assetList.filter((a) => a.type === typeFilter);
      const types = ["All", ...new Set(assetList.map((a) => a.type))];
      const compList = complaints.data || [];

      return (
        <div className="stack">
          <div className="row between">
            <div>
              <h1>Officer Dashboard</h1>
              <p className="muted">Monitor complaints, assess risk, and assign maintenance work.</p>
            </div>
            <select aria-label="Filter by asset type" value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
              {types.map((t) => <option key={t} value={t}>{t === "All" ? "All Asset Types" : t}</option>)}
            </select>
          </div>

          <section className="stats">
            <KpiCard tone="blue" icon="complaints" label="Total Complaints" value={d.complaints.total} />
            <KpiCard tone="green" icon="check" label="Resolved" value={d.complaints.resolved} />
            <KpiCard tone="amber" icon="report" label="At Risk" value={d.high_risk} />
            <KpiCard tone="purple" icon="clock" label="Overdue" value={d.overdue} />
          </section>

          <div className="officer-grid">
            <div className="panel">
              <h2>Risk Overview</h2>
              <div style={{ marginTop: 14 }}>
                <RiskDonut high={d.high_risk} medium={d.medium_risk} low={d.low_risk} />
              </div>
            </div>

            <div className="panel">
              <div className="row between" style={{ marginBottom: 8 }}>
                <h2>Recent Complaints</h2>
                <button className="link" onClick={() => go("track")}>View All →</button>
              </div>
              {compList.length === 0 ? (
                <p className="muted">No complaints recorded.</p>
              ) : (
                <ul className="clean">
                  {compList.slice(0, 4).map((c) => {
                    const tone = c.ai_urgency === "high" ? "High" : c.ai_urgency === "low" ? "Low" : c.status === "Resolved" ? "Low" : "Medium";
                    const label = c.ai_urgency ? c.ai_urgency.toUpperCase() : c.status === "Resolved" ? "Resolved" : "Open";
                    const crit = getComplaintCriticalityMeta(c);
                    return (
                      <li key={c.id} className="row between">
                        <div style={{ minWidth: 0, flex: "1 1 140px" }}>
                          <div><b>{c.asset_name}</b></div>
                          <div className="muted" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{c.text}</div>
                        </div>
                        <div className="row" style={{ gap: 8 }}>
                          {crit && crit.isCritical && <Pill tone="Critical">Critical {crit.score}/{crit.threshold}</Pill>}
                          <Pill tone={tone}>{label}</Pill>
                          <span className="muted" style={{ fontSize: 11 }}>{c.created_on}</span>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>

            <div className="panel">
              <div className="row between" style={{ marginBottom: 8 }}>
                <h2>Ward Risk Map</h2>
                <button className="link" onClick={() => go("map")}>Expand →</button>
              </div>
              <LeafletMapWidget
                mode="assets"
                points={filteredAssets.map((a) => ({ ...a, provenance: "synthetic_asset" }))}
                height={250}
                provenanceNotice="Square badges = synthetic demo positions (from ward map_x/map_y)"
                onSelect={(p) => openAsset(p.id)}
              />
            </div>
          </div>
        </div>
      );
    }}</Loading>
  );
}

export function Overview() {
  const { data } = useData("overview");
  if (!data) return null;
  return (
    <section className="stats">
      <KpiCard tone="blue" icon="report" label="High or critical risk" value={data.high_risk} />
      <KpiCard tone="amber" icon="trend" label="Recurring failures" value={data.recurring} />
      <KpiCard tone="purple" icon="clock" label="Overdue inspections" value={data.overdue} />
      <KpiCard tone="green" icon="orders" label="Open work orders" value={data.open_orders} />
    </section>
  );
}

function Detail({ id, changed }) {
  const state = useData(`assets/${id}`);
  const [busy, run] = useAction();
  const done = (form) => () => { form.reset(); state.reload(); changed(); };
  return (
    <Loading state={state}>{(a) => {
      const critCount = getCriticalComplaintCount(a);
      const polVer = a.risk?.policy_version;
      const polThresh = a.risk?.complaint_criticality_threshold;
      return (
        <div className="panel" id="asset-detail-panel">
          <div className="mobile-detail-bar" style={{ marginBottom: 10 }}>
            <span className="muted" style={{ fontSize: 12 }}>Asset Detail</span>
            <button
              type="button"
              className="btn-sm"
              onClick={() => document.getElementById("assets-list-panel")?.scrollIntoView({ behavior: "smooth", block: "start" })}
            >
              ↑ Back to Assets
            </button>
          </div>
          <div className="row between">
            <h2>{a.name}</h2>
            <div className="row">
              {a.risk.recurring && <Pill tone="Critical">Recurring failures</Pill>}
              <Pill tone={a.risk.band}>{a.risk.band} · {a.risk.score}/100</Pill>
            </div>
          </div>
          <p className="muted">
            {a.id} · {a.type} · {a.place} · next inspection {a.next_inspection}
            {polVer != null ? ` · Policy v${polVer}` : ""}
            {polThresh != null ? ` (cutoff ${polThresh}/100)` : ""}
            {critCount !== null ? ` · Critical complaints: ${critCount}` : " · Critical complaints: Unavailable"}
          </p>
          <div className="advice">
            <b>Rule-based Recommendation: {a.recommendation?.kind ?? "Keep on schedule"}</b>
            <p>{a.recommendation?.reason ?? "No action needed before the next inspection."}</p>
          {a.order && (
            <p className="muted">
              {formatOrderId(a.order.id)} · {a.order.status} · {a.order.team ?? "unassigned"} · due {a.order.due_on}
              {a.order.source === "ai" && ` · AI: ${a.order.reason}`}
            </p>
          )}
        </div>
        <h3>Why this score</h3>
        {a.risk.factors.map((f) => (
          <div className="factor" key={f.label}>
            <span>{f.label}</span>
            <meter min="0" max={f.max} value={f.value} />
            <span className="muted">{f.value}/{f.max}</span>
          </div>
        ))}
        <h3>Record an inspection</h3>
        <Form className="row wrap-form" onSubmit={(d, form) => run(`assets/${id}/inspections`, values(d), "Inspection recorded.", done(form))}>
          <select name="condition" aria-label="Condition" defaultValue={a.condition}>
            {["Unsafe", "Poor", "Worn", "Fair", "Good"].map((t, i) => <option key={t} value={i + 1}>{i + 1} · {t}</option>)}
          </select>
          <input name="findings" placeholder="Findings" aria-label="Findings" style={{ flex: "1 1 160px" }} />
          <button type="submit" className="primary" disabled={busy}>Save inspection</button>
        </Form>
        <h3>Report a failure</h3>
        <Form className="row wrap-form" onSubmit={(d, form) => run(`assets/${id}/failures`, values(d), "Failure recorded.", done(form))}>
          <input name="text" placeholder="What failed" aria-label="What failed" required style={{ flex: "1 1 160px" }} />
          <button type="submit" disabled={busy}>Save failure</button>
        </Form>
        <h3>History</h3>
        <ul className="clean">
          {a.history.map((h, i) => (
            <li key={i}><span className="muted">{h.on_date} · {h.actor}</span><br />{h.text}</li>
          ))}
        </ul>
      </div>
      );
    }}</Loading>
  );
}

function RegisterAsset({ types, changed }) {
  const [busy, run] = useAction();
  return (
    <details style={{ marginTop: 14 }}>
      <summary style={{ cursor: "pointer", fontWeight: 600 }}>+ Register a new asset</summary>
      <Form
        onSubmit={(d, form) =>
          run("assets", { ...values(d), exposed: d.has("exposed") }, (r) => `${r.id} registered.`, () => {
            form.reset();
            changed();
          })
        }
      >
        <Field label="Name"><input name="name" required /></Field>
        <Field label="Location"><input name="place" required /></Field>
        <Field label="Type"><select name="type">{types.map((t) => <option key={t}>{t}</option>)}</select></Field>
        <Field label="Criticality (1 to 5)"><input name="criticality" type="number" min="1" max="5" defaultValue="3" /></Field>
        <div className="grid-2">
          <Field label="Map X (0–800)"><input name="map_x" type="number" min="0" max="800" defaultValue="400" /></Field>
          <Field label="Map Y (0–480)"><input name="map_y" type="number" min="0" max="480" defaultValue="240" /></Field>
        </div>
        <label className="row"><input type="checkbox" name="exposed" /> Exposed location (school, hospital, flood-prone)</label>
        <button className="primary" disabled={busy}>Register</button>
      </Form>
    </details>
  );
}

export function Assets({ user, types, selected, select }) {
  const state = useData("assets");
  const [query, setQuery] = useState("");
  const [typeFilter, setTypeFilter] = useState("all");
  const [bandFilter, setBandFilter] = useState("all");
  const hasFilters = Boolean(query.trim() || typeFilter !== "all" || bandFilter !== "all");
  const clearFilters = () => {
    setQuery("");
    setTypeFilter("all");
    setBandFilter("all");
  };
  const rawList = Array.isArray(state.data) ? state.data : [];
  const filteredIds = filterAssets(rawList, { query, type: typeFilter, riskBand: bandFilter }).map((a) => a.id);
  useEffect(() => {
    if (Array.isArray(state.data) && filteredIds.length > 0 && !filteredIds.includes(selected)) {
      select(filteredIds[0]);
    }
  }, [state.data, query, typeFilter, bandFilter, selected]);

  return (
    <Loading state={state}>{(list) => {
      const filtered = filterAssets(list, { query, type: typeFilter, riskBand: bandFilter });
      const id = filtered.some((a) => a.id === selected) ? selected : (filtered[0]?.id ?? null);
      const typeOptions = Array.from(new Set([...(types || []), ...list.map((a) => a.type).filter(Boolean)]));
      const samplePolicyAsset = list.find((item) => item.risk?.policy_version != null || item.risk?.complaint_criticality_threshold != null);
      const polVer = samplePolicyAsset?.risk?.policy_version;
      const polThresh = samplePolicyAsset?.risk?.complaint_criticality_threshold;
      const selectedAsset = filtered.find((a) => a.id === id);
      return (
        <div className="split">
          <div className="panel" id="assets-list-panel">
            <div className="row between" style={{ gap: 10 }}>
              <h2>Assets by risk</h2>
              <span className="muted filter-count" style={{ fontSize: 12 }}>
                Showing {filtered.length} of {list.length} assets
              </span>
            </div>
            <div className="filter-bar" role="search" aria-label="Filter assets">
              <input
                type="search"
                aria-label="Search assets"
                placeholder="Search ID, name, or location…"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <select
                aria-label="Filter assets by type"
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value)}
              >
                <option value="all">All Types</option>
                {typeOptions.map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
              <select
                aria-label="Filter assets by risk band"
                value={bandFilter}
                onChange={(e) => setBandFilter(e.target.value)}
              >
                <option value="all">All Risk Bands</option>
                {["Critical", "High", "Medium", "Low"].map((b) => <option key={b} value={b}>{b}</option>)}
              </select>
              <button type="button" className="btn-sm" disabled={!hasFilters} onClick={clearFilters}>
                Clear Filters
              </button>
            </div>
            {polVer != null && (
              <p className="muted" style={{ fontSize: 12, marginTop: 8 }}>
                Deterministic scores under Policy v{polVer}
                {polThresh != null ? ` (critical complaint cutoff ${polThresh}/100)` : ""}.
              </p>
            )}
            {selectedAsset && (
              <div className="mobile-detail-bar" style={{ marginTop: 8 }}>
                <span className="muted" style={{ fontSize: 12 }}>
                  Selected: <b>{selectedAsset.name}</b>
                </span>
                <button
                  type="button"
                  className="btn-sm primary"
                  onClick={() => document.getElementById("asset-detail-panel")?.scrollIntoView({ behavior: "smooth", block: "start" })}
                >
                  View Detail ↓
                </button>
              </div>
            )}
            <div style={{ marginTop: 8 }}>
              {filtered.length === 0 ? (
                <div className="empty-filter-state">
                  <p className="muted">No assets match the active search or filters.</p>
                  <button type="button" className="btn-sm" onClick={clearFilters}>Clear Filters</button>
                </div>
              ) : filtered.map((a) => {
                const critCount = getCriticalComplaintCount(a);
                return (
                  <button className="item" key={a.id} aria-current={a.id === id} onClick={() => select(a.id)}>
                    <span className={`score ${a.risk.band}`}>{a.risk.score}</span>
                    <span>
                      <b>{a.name}</b><br />
                      <span className="muted">{a.id} · {a.place}</span>
                      {critCount !== null && critCount > 0 && (
                        <span className="muted" style={{ color: "var(--crit-ink)", marginLeft: 6 }}>
                          · {critCount} critical complaint{critCount > 1 ? "s" : ""}
                        </span>
                      )}
                    </span>
                    <Pill tone={a.risk.band}>{a.risk.recurring ? "Recurring" : a.risk.band}</Pill>
                  </button>
                );
              })}
            </div>
            {(user.role === "admin" || user.role === "super_admin") && <RegisterAsset types={types} changed={state.reload} />}
          </div>
          {id ? <Detail key={id} id={id} changed={state.reload} /> : (
            <div className="panel" id="asset-detail-panel">
              <h2>Asset Details</h2>
              <p className="muted" style={{ marginTop: 8 }}>Select an asset or adjust filters to inspect risk details.</p>
            </div>
          )}
        </div>
      );
    }}</Loading>
  );
}

export function MapView({ user, open }) {
  const tech = user.role === "technician";
  const state = useData(tech ? "orders" : "assets");
  const [picked, setPicked] = useState(null);
  return (
    <Loading state={state} empty="No jobs to show on the map.">{(list) => {
      const points = list.map((x) => ({
        key: x.id,
        id: tech ? x.asset_id : x.id,
        name: tech ? x.asset_name : x.name,
        place: x.place,
        lat: x.lat,
        lng: x.lng,
        risk: x.risk,
        provenance: tech ? "inherited_asset" : "synthetic_asset",
      }));
      const p = points.find((q) => q.id === picked);
      return (
        <div className="panel stack">
          <div className="row between">
            <div>
              <h2>{tech ? "My Job Locations" : "Ward Risk Map"}</h2>
              <p className="muted">
                {tech
                  ? "Interactive OpenStreetMap — work orders inherit synthetic demo asset coordinates."
                  : `Interactive OpenStreetMap — risk-coded synthetic demo asset positions. ${OSM_TILE_POLICY_NOTE}`}
              </p>
            </div>
            <div className="row muted" style={{ fontSize: 12 }}>
              <span><span className="dot" style={{ background: "#ef4444" }} />High / Critical</span>
              <span><span className="dot" style={{ background: "#f59e0b" }} />Medium</span>
              <span><span className="dot" style={{ background: "#22c55e" }} />Low</span>
            </div>
          </div>
          <LeafletMapWidget
            mode={tech ? "jobs" : "assets"}
            points={points}
            selectedId={picked}
            onSelect={(q) => setPicked(q.id)}
            height={460}
            tall
            provenanceNotice={
              tech
                ? "Synthetic positions inherited from parent asset (ward grid)"
                : "Synthetic demo asset positions projected from ward grid (map_x/map_y)"
            }
          />
          {p ? (
            <div className="advice row between">
              <div>
                <b>{p.name}</b> · {p.place} · <Pill tone={p.risk.band}>{p.risk.band} ({p.risk.score})</Pill>
                <span className="muted" style={{ marginLeft: 8, fontSize: 12 }}>
                  ({Number(p.lat).toFixed(5)}, {Number(p.lng).toFixed(5)} · Synthetic demo position)
                </span>
              </div>
              {!tech && <button className="primary btn-sm" onClick={() => open(p.id)}>Open full record</button>}
            </div>
          ) : (
            <p className="muted">Click any marker on the map to view details.</p>
          )}
        </div>
      );
    }}</Loading>
  );
}

export function Verify({ ai, storageBackend, photoCheckSupported, user }) {
  const canCheckPhoto = typeof photoCheckSupported === "boolean"
    ? Boolean(ai && photoCheckSupported)
    : isPhotoCheckSupported({ ai, storage_backend: storageBackend });
  const state = useData("orders");
  const [activeOrderId, setActiveOrderId] = useState(null);
  const [busy, run] = useAction();
  return (
    <>
      <Loading state={state}>{(all) => {
        const list = all.filter((o) => o.status === "review");
        if (!list.length) return <div className="panel muted">Nothing is waiting for verification.</div>;
        return (
          <div className="cards">{list.map((o) => (
            <article className="panel" key={o.id}>
              <div className="row between">
                <h2>{formatOrderId(o.id)} · {o.asset_name}</h2>
                <div className="row" style={{ gap: 8 }}>
                  <Pill tone="InProgress">Pending Review</Pill>
                  <button type="button" className="btn-sm" onClick={() => setActiveOrderId(o.id)}>Work Order Details</button>
                </div>
              </div>
              <p className="muted">{o.kind} · {o.team ?? "Inspection"} · {o.place}</p>
              <p style={{ marginTop: 8 }}>{o.note}</p>
              <Photo name={o.photo} label={`Proof for ${formatOrderId(o.id)}`} />
              {o.ai_check && <div className="advice">AI photo check: {o.ai_check}</div>}
              {canCheckPhoto && o.photo && (
                <button style={{ marginBottom: 10 }} disabled={busy} onClick={() => run(`orders/${o.id}/check-photo`, {}, "AI photo check finished.", state.reload)}>
                  Ask AI to check photo
                </button>
              )}
              <Form
                onSubmit={(d, form) => {
                  const approved = form.dataset.choice === "approve";
                  run(`orders/${o.id}/verify`, { approved, replaced: d.has("replaced"), comment: d.get("comment") }, approved ? "Verified and closed." : "Sent back.", state.reload);
                }}
              >
                <input name="comment" placeholder="Verification comment (optional)" aria-label="Comment" />
                <label className="row"><input type="checkbox" name="replaced" /> The asset was replaced with a new one</label>
                <div className="row">
                  <button className="primary" disabled={busy} onClick={(e) => (e.currentTarget.form.dataset.choice = "approve")}>Verify and close</button>
                  <button disabled={busy} onClick={(e) => (e.currentTarget.form.dataset.choice = "reject")}>Send back</button>
                </div>
              </Form>
            </article>
          ))}</div>
        );
      }}</Loading>
      {activeOrderId && (
        <WorkOrderDetailsModal
          orderId={activeOrderId}
          user={user || { role: "employee" }}
          ai={ai}
          storageBackend={storageBackend}
          photoCheckSupported={photoCheckSupported}
          onClose={() => setActiveOrderId(null)}
          onUpdated={state.reload}
        />
      )}
    </>
  );
}

export function Schedule() {
  const state = useData("assets");
  const today = new Date().toLocaleDateString("en-CA");
  const exportCsv = (list) => {
    const rows = [["ID", "Name", "Type", "Place", "Score", "Band", "Last Inspected", "Next Due"]];
    list.forEach((a) => rows.push([a.id, a.name, a.type, a.place, a.risk.score, a.risk.band, a.last_inspected, a.next_inspection]));
    const csv = rows.map((r) => r.map((v) => `"${String(v).replace(/"/g, '""')}"`).join(",")).join("\n");
    const blob = new Blob([csv], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "ward-inspection-schedule.csv";
    a.click();
  };
  return (
    <Loading state={state}>{(list) => (
      <div className="panel resp-table-panel">
        <div className="row between" style={{ marginBottom: 12 }}>
          <div>
            <h2>Inspection Schedule & Reports</h2>
            <p className="muted">Sorted by earliest inspection due date.</p>
          </div>
          <button type="button" onClick={() => exportCsv(list)}>Export CSV</button>
        </div>
        <table className="resp-table resp-table-med" role="table">
          <thead role="rowgroup"><tr role="row"><th role="columnheader">Asset</th><th role="columnheader">Type</th><th role="columnheader">Last inspected</th><th role="columnheader">Next due</th><th role="columnheader">State</th></tr></thead>
          <tbody role="rowgroup">{[...list].sort((a, b) => a.next_inspection.localeCompare(b.next_inspection)).map((a) => (
            <tr key={a.id} role="row">
              <td role="cell" data-label="Asset" className="wrap-cell"><b>{a.id}</b> · {a.name}</td>
              <td role="cell" data-label="Type">{a.type}</td>
              <td role="cell" data-label="Last inspected">{a.last_inspected}</td>
              <td role="cell" data-label="Next due">{a.next_inspection}</td>
              <td role="cell" data-label="State"><Pill tone={a.next_inspection < today ? "Critical" : "Low"}>{a.next_inspection < today ? "Overdue" : "On schedule"}</Pill></td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    )}</Loading>
  );
}

export function Jobs({ user }) {
  const state = useData("orders?include_closed=1");
  const [filter, setFilter] = useState("all");
  const [activeId, setActiveId] = useState(null);

  return (
    <div className="stack">
      <div className="row between">
        <div>
          <h1>My Work Orders</h1>
          <p className="muted">{user.team || "Assigned crew"} — View and update assigned tasks.</p>
        </div>
      </div>

      <Loading state={state} empty="No jobs for your team right now.">{(list) => {
        const counts = {
          all: list.length,
          pending: list.filter((o) => o.status === "assigned" || o.status === "in_progress").length,
          review: list.filter((o) => o.status === "review").length,
          closed: list.filter((o) => o.status === "closed").length,
        };
        const visible = list.filter((o) => {
          if (filter === "pending") return o.status === "assigned" || o.status === "in_progress";
          if (filter === "review") return o.status === "review";
          if (filter === "closed") return o.status === "closed";
          return true;
        });

        return (
          <>
            <div className="tabs">
              <button className={`tab-btn ${filter === "all" ? "active" : ""}`} onClick={() => setFilter("all")}>All ({counts.all})</button>
              <button className={`tab-btn ${filter === "pending" ? "active" : ""}`} onClick={() => setFilter("pending")}>Active ({counts.pending})</button>
              <button className={`tab-btn ${filter === "review" ? "active" : ""}`} onClick={() => setFilter("review")}>In Review ({counts.review})</button>
              <button className={`tab-btn ${filter === "closed" ? "active" : ""}`} onClick={() => setFilter("closed")}>Completed ({counts.closed})</button>
            </div>

            <div className="panel resp-table-panel">
              <table className="resp-table resp-table-wide" role="table">
                <thead role="rowgroup">
                  <tr role="row"><th role="columnheader">ID</th><th role="columnheader">Asset</th><th role="columnheader">Issue / Task</th><th role="columnheader">Priority</th><th role="columnheader">Status</th><th role="columnheader">Due Date</th><th role="columnheader">Action</th></tr>
                </thead>
                <tbody role="rowgroup">
                  {visible.map((o) => {
                    const statusLabel = o.status === "closed" ? "Completed" : o.status === "review" ? "In Review" : o.status === "in_progress" ? "In Progress" : "Pending";
                    const statusTone = o.status === "closed" ? "Completed" : o.status === "review" || o.status === "in_progress" ? "InProgress" : "Pending";
                    return (
                      <tr key={o.id} role="row">
                        <td role="cell" data-label="Order" className="wo-id-cell"><b>#{formatOrderId(o.id)}</b></td>
                        <td role="cell" data-label="Asset" className="wrap-cell">{o.asset_name}<br /><span className="muted" style={{ fontSize: 12 }}>{o.place}</span></td>
                        <td role="cell" data-label="Issue / Task" className="wide wrap-cell"><b>{o.kind}</b><br /><span className="muted" style={{ fontSize: 12 }}>{o.complaints?.[0] || o.reason}</span></td>
                        <td role="cell" data-label="Priority"><Pill tone={o.risk.band}>{o.escalated ? "Escalated" : o.risk.band}</Pill></td>
                        <td role="cell" data-label="Status"><Pill tone={statusTone}>{statusLabel}</Pill></td>
                        <td role="cell" data-label="Due Date">{o.due_on}</td>
                        <td role="cell" data-label="Action" className="wo-actions-cell">
                          <button type="button" className={o.status === "assigned" || o.status === "in_progress" ? "primary btn-sm" : "btn-sm"} onClick={() => setActiveId(o.id)}>
                            {o.status === "assigned" || o.status === "in_progress" ? "Update" : "View"}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {activeId && (
              <WorkOrderDetailsModal
                orderId={activeId}
                user={user}
                onClose={() => setActiveId(null)}
                onUpdated={state.reload}
              />
            )}
          </>
        );
      }}</Loading>
    </div>
  );
}

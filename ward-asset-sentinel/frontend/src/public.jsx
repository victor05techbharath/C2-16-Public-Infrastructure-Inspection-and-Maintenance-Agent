import React, { useState } from "react";
import { useData } from "./api";
import { Field, Form, GoogleMapWidget, Icon, KpiCard, Loading, Photo, Pill, useAction } from "./common";

function statusTone(status) {
  if (status === "Resolved") return "Resolved";
  if (status === "Team assigned" || status === "Work done, being checked") return "InProgress";
  return "Pending";
}

export function CitizenDashboard({ user, go, openChat }) {
  const state = useData("complaints");
  return (
    <Loading state={state}>{(list) => {
      const resolved = list.filter((c) => c.status === "Resolved").length;
      const inProgress = list.filter((c) => c.status === "Team assigned" || c.status === "Work done, being checked").length;
      const pending = list.length - resolved - inProgress;
      return (
        <div className="stack">
          <div className="hero-banner">
            <div>
              <h1>Hello, {user.name.split(" ")[0]}!</h1>
              <p className="muted">Let's keep our ward safe and smart.</p>
            </div>
            <svg width="190" height="64" viewBox="0 0 190 64" fill="none" opacity="0.45" aria-hidden="true">
              <path d="M5 64V36h18v28M28 64V18h22v46M56 64V26h16v38M78 64V10h24v54M108 64V22h18v42M132 64V30h20v34M158 64V16h24v48" stroke="#60a5fa" strokeWidth="2" fill="rgba(37,99,235,0.22)" />
            </svg>
          </div>

          <section className="stats">
            <KpiCard tone="blue" icon="complaints" label="Total Complaints" value={list.length} />
            <KpiCard tone="green" icon="check" label="Resolved" value={resolved} />
            <KpiCard tone="amber" icon="clock" label="Pending" value={pending} />
            <KpiCard tone="purple" icon="trend" label="In Progress" value={inProgress} />
          </section>

          <div className="grid-2">
            <div className="panel" style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", gap: 16 }}>
              <div className="row between" style={{ alignItems: "flex-start" }}>
                <div>
                  <h2>Report a New Issue</h2>
                  <p className="muted" style={{ marginTop: 6 }}>All complaints are filed through the AI Chatbot with photo &amp; GPS.</p>
                </div>
                <div className="feature-icon"><Icon name="ai" size={22} /></div>
              </div>
              <div className="row">
                <button
                  className="primary"
                  onClick={() => {
                    openChat?.();
                    window.dispatchEvent(new CustomEvent("ward-chat-prompt", { detail: { startWizard: "complaint" } }));
                  }}
                >
                  Apply via Chatbot →
                </button>
                <button onClick={() => go("report")}>Pick on Map</button>
              </div>
            </div>

            <div className="panel">
              <div className="row between" style={{ marginBottom: 10 }}>
                <h2>My Complaints</h2>
                <button className="link" onClick={() => go("track")}>View All →</button>
              </div>
              {list.length === 0 ? (
                <p className="muted">No complaints submitted yet.</p>
              ) : (
                <ul className="clean">
                  {list.slice(0, 4).map((c) => (
                    <li key={c.id} className="row between">
                      <div style={{ minWidth: 0 }}>
                        <div><b>{c.asset_name}</b></div>
                        <div className="muted">{c.place}</div>
                      </div>
                      <div className="row" style={{ gap: 10 }}>
                        <Pill tone={statusTone(c.status)}>{c.status}</Pill>
                        <span className="muted">{c.created_on}</span>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          <div className="panel row between">
            <div className="row" style={{ gap: 12 }}>
              <div className="feature-icon"><Icon name="ai" size={20} /></div>
              <div>
                <b>Need help?</b>
                <p className="muted">Ask our AI Assistant about complaint status, locations, or reporting steps.</p>
              </div>
            </div>
            <button className="primary" onClick={() => openChat?.()}>Chat Now →</button>
          </div>
        </div>
      );
    }}</Loading>
  );
}

export function Report({ go, mapsKey, openChat }) {
  const places = useData("places");
  const [where, setWhere] = useState(null);
  const [note, setNote] = useState("");
  const [busy, run] = useAction();

  const locate = () => {
    if (!navigator.geolocation) return setNote("This browser cannot share a location.");
    setNote("Finding your location…");
    navigator.geolocation.getCurrentPosition(
      (p) => { setWhere({ lat: p.coords.latitude, lng: p.coords.longitude }); setNote("Location pinned."); },
      () => setNote("Location not shared. You can click the map or still submit."),
    );
  };

  const mapPoints = where
    ? [{ id: "PIN", name: "Reported location", place: `${where.lat.toFixed(5)}, ${where.lng.toFixed(5)}`, lat: where.lat, lng: where.lng, risk: { band: "High", score: "!" } }]
    : (places.data || []).slice(0, 10).map((a, i) => ({ ...a, x: 100 + (i % 4) * 180, y: 100 + Math.floor(i / 4) * 130 }));

  return (
    <div className="grid-2" style={{ alignItems: "start" }}>
      <div className="panel">
        <h2>Apply Complaint via AI Chatbot</h2>
        <p className="muted" style={{ marginBottom: 10 }}>Every complaint is processed through the WardSense AI Chatbot.</p>
        <Loading state={places}>{(list) => (
          <Form
            onSubmit={(data, form) => {
              const assetId = data.get("asset_id");
              const issue = data.get("text");
              const fd = new FormData();
              fd.set("message", `File a complaint on ${assetId}: ${issue}`);
              const file = data.get("photo");
              if (file && file.size > 0) fd.set("photo", file);
              if (where) {
                fd.set("lat", where.lat);
                fd.set("lng", where.lng);
              }
              run("agent/chat", fd, (r) => r.actions?.[0] || "Sent via AI Chatbot.", () => {
                form.reset();
                setWhere(null);
                openChat?.();
                window.dispatchEvent(new Event("ward-refresh"));
                go("track");
              });
            }}
          >
            <Field label="What is broken">
              <select name="asset_id">{list.map((a) => <option key={a.id} value={a.id}>{a.name} · {a.place}</option>)}</select>
            </Field>
            <Field label="What is wrong (any language)">
              <textarea name="text" rows="3" required maxLength="500" placeholder="Describe the issue..." />
            </Field>
            <Field label="Photo (optional)">
              <input type="file" name="photo" accept="image/*" />
            </Field>
            <div className="row">
              <button type="button" onClick={locate}>Add my GPS location</button>
              <span className="muted">{note || (where ? `${where.lat.toFixed(4)}, ${where.lng.toFixed(4)}` : "Or click on the map")}</span>
            </div>
            <button className="primary" disabled={busy}>Submit via AI Chatbot →</button>
          </Form>
        )}</Loading>
      </div>

      <div className="panel">
        <h2>Pin Location on Map</h2>
        <p className="muted" style={{ marginBottom: 10 }}>Click anywhere on the ward map to attach coordinates.</p>
        <GoogleMapWidget
          mapsKey={mapsKey}
          points={mapPoints}
          height={330}
          onMapClick={(coords) => {
            setWhere(coords);
            setNote(`Pinned ${coords.lat.toFixed(4)}, ${coords.lng.toFixed(4)}`);
          }}
        />
      </div>
    </div>
  );
}

function hasValidCoords(c) {
  return c.lat != null && c.lng != null && Number.isFinite(Number(c.lat)) && Number.isFinite(Number(c.lng));
}

export function Complaints({ mapsKey }) {
  const state = useData("complaints");
  const [openLocId, setOpenLocId] = useState(null);

  return (
    <Loading state={state} empty="No complaints yet.">{(list) => (
      <div className="cards">{list.map((c) => {
        const hasGps = hasValidCoords(c);
        const lat = hasGps ? Number(c.lat) : null;
        const lng = hasGps ? Number(c.lng) : null;
        const isOpen = openLocId === c.id;

        return (
          <article className="panel" key={c.id}>
            <div className="row between">
              <b>C-{c.id} · {c.asset_name}</b>
              <div className="row" style={{ gap: 8 }}>
                {hasGps && (
                  <button
                    type="button"
                    className={isOpen ? "btn-sm primary" : "btn-sm"}
                    onClick={() => setOpenLocId(isOpen ? null : c.id)}
                  >
                    <Icon name="pin" size={14} /> {isOpen ? "Close Location" : "View Location"}
                  </button>
                )}
                <Pill tone={statusTone(c.status)}>{c.status}</Pill>
              </div>
            </div>
            <p style={{ marginTop: 6 }}>{c.text}</p>
            <p className="muted">
              {c.place} · {c.created_on}
              {c.ai_category && ` · AI triage: ${c.ai_category} (${c.ai_urgency} urgency)`}
            </p>
            {!hasGps && (
              <p className="muted" style={{ marginTop: 6 }}>
                GPS location was not captured for this complaint.
              </p>
            )}

            {hasGps && isOpen && (
              <div className="location-preview stack">
                <div className="row between">
                  <div>
                    <b>C-{c.id} · {c.asset_name}</b>
                    <div className="muted" style={{ marginTop: 2 }}>
                      {c.text} · Reported at {c.place}
                    </div>
                  </div>
                  <button type="button" className="btn-sm" onClick={() => setOpenLocId(null)}>
                    Close
                  </button>
                </div>

                <div className="row between">
                  <span className="muted">
                    Captured Coordinates: <b>{lat.toFixed(6)}, {lng.toFixed(6)}</b>
                  </span>
                </div>

                <GoogleMapWidget
                  mapsKey={mapsKey}
                  height={250}
                  selectedId={`C-${c.id}`}
                  points={[
                    {
                      id: `C-${c.id}`,
                      name: `C-${c.id} · ${c.asset_name}`,
                      place: `${c.place} (${lat.toFixed(5)}, ${lng.toFixed(5)})`,
                      lat,
                      lng,
                      risk: {
                        band: c.ai_urgency === "high" ? "High" : c.status === "Resolved" ? "Low" : "Medium",
                        score: String(c.id),
                      },
                    },
                  ]}
                />

                {!mapsKey && (
                  <p className="muted" style={{ fontSize: 12 }}>
                    Live map tiles are unavailable without a Google Maps API key. The schematic preview is not an exact geographic map; use the captured coordinates or external Google Maps links below.
                  </p>
                )}

                <div className="row location-actions">
                  <a
                    className="btn-link primary"
                    href={`https://www.google.com/maps/search/?api=1&query=${lat},${lng}`}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    Show on Google Maps ↗
                  </a>
                  <a
                    className="btn-link"
                    href={`https://www.google.com/maps/dir/?api=1&destination=${lat},${lng}`}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    Get Directions ↗
                  </a>
                </div>
              </div>
            )}

            <Photo name={c.photo} label={`Photo for complaint ${c.id}`} />
          </article>
        );
      })}</div>
    )}</Loading>
  );
}

export function Profile({ user }) {
  return (
    <div className="panel narrow">
      <h2>Account Profile</h2>
      <div className="stack" style={{ marginTop: 14 }}>
        <div className="row between"><span className="muted">Name</span><b>{user.name}</b></div>
        <div className="row between"><span className="muted">Username</span><b>{user.username}</b></div>
        <div className="row between"><span className="muted">Role</span><Pill tone="Info">{user.role}</Pill></div>
        {user.team && <div className="row between"><span className="muted">Assigned Team</span><b>{user.team}</b></div>}
      </div>
    </div>
  );
}

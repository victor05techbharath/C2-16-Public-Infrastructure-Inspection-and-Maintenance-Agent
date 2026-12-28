import React, { useContext, useEffect, useRef, useState } from "react";
import { api, useData } from "./api";
import { buildComplaintFormData } from "./complaintPayload";
import { Field, Form, Icon, KpiCard, LeafletMapWidget, Loading, PasswordInput, Photo, Pill, ThemeControl, Toast, useAction } from "./common";
import { OSM_TILE_POLICY_NOTE, isValidCoordPair } from "./geo";
import { formatDistanceMeters, resolveLocationContext } from "./locationService";
import { getComplaintCriticalityMeta } from "./policyContract";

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
                  <p className="muted" style={{ marginTop: 6 }}>Submit via the guided AI Assistant or the direct Report Issue form with photo &amp; GPS.</p>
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

const ISSUE_CATEGORIES = [
  "Streetlight",
  "Road segment",
  "Drain",
  "Water pump",
  "Public toilet",
  "CCTV camera",
  "Park equipment",
  "Fire extinguisher",
  "Other infrastructure",
];

export function Report({ go, openChat }) {
  const places = useData("places");
  const [where, setWhere] = useState(null);
  const [note, setNote] = useState("");
  const [geoStatus, setGeoStatus] = useState("idle"); // idle | locating | loading | resolved | denied | error
  const [radiusM, setRadiusM] = useState(500);
  const [locInfo, setLocInfo] = useState(null);
  const [skipGeocode, setSkipGeocode] = useState(false);
  const [reportedAddress, setReportedAddress] = useState("");
  const [selectedAssetId, setSelectedAssetId] = useState("");
  const [assetMode, setAssetMode] = useState("manual"); // manual | nearby | unmatched
  const [issueCategory, setIssueCategory] = useState(ISSUE_CATEGORIES[0]);
  const [busy, run, formError, clearError, setFormError] = useAction();

  const resolveSeqRef = useRef(0);
  const abortRef = useRef(null);

  useEffect(() => () => {
    abortRef.current?.abort();
  }, []);

  const resolveCoords = async (coords, nextRadius = radiusM, nextSkip = skipGeocode) => {
    if (!coords || !isValidCoordPair(coords.lat, coords.lng)) return;
    const seq = ++resolveSeqRef.current;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setGeoStatus("loading");
    try {
      const res = await resolveLocationContext(coords.lat, coords.lng, {
        radiusM: nextRadius,
        skipGeocode: nextSkip,
        signal: controller.signal,
      });
      if (seq !== resolveSeqRef.current) return;
      setLocInfo(res);
      setGeoStatus("resolved");
      setReportedAddress(res.address_available && res.formatted_address ? res.formatted_address : "");
      if (Array.isArray(res.nearby_assets) && res.nearby_assets.length > 0) {
        setAssetMode("nearby");
        setSelectedAssetId(res.nearby_assets[0].id);
      } else {
        setAssetMode("unmatched");
        setSelectedAssetId("__UNMATCHED__");
      }
      setNote(
        res.address_available && res.formatted_address
          ? res.formatted_address
          : res.fallback_text || "Address unavailable — coordinates saved",
      );
    } catch (err) {
      if (err?.name === "AbortError" || seq !== resolveSeqRef.current) return;
      setLocInfo({
        address_available: false,
        formatted_address: null,
        fallback_text: "Address unavailable — coordinates saved",
        nearby_assets: [],
        radius_m: nextRadius,
      });
      setReportedAddress("");
      setAssetMode("unmatched");
      setSelectedAssetId("__UNMATCHED__");
      setGeoStatus("resolved");
      setNote("Address unavailable — coordinates saved");
    }
  };

  const applyPinnedCoords = (coords) => {
    clearError();
    setWhere(coords);
    setNote(`Pinned ${Number(coords.lat).toFixed(5)}, ${Number(coords.lng).toFixed(5)}`);
    resolveCoords(coords, radiusM);
  };

  const locate = () => {
    if (!navigator.geolocation) {
      setGeoStatus("error");
      setNote("This browser cannot share a location. Click anywhere on the map instead.");
      return;
    }
    setGeoStatus("locating");
    setNote("Finding your location…");
    navigator.geolocation.getCurrentPosition(
      (p) => {
        applyPinnedCoords({ lat: p.coords.latitude, lng: p.coords.longitude });
      },
      (err) => {
        setGeoStatus(err?.code === 1 ? "denied" : "error");
        setNote(
          err?.code === 1
            ? "Location permission denied. Click anywhere on the map to pin the location, or choose an asset below."
            : "Location not shared. Click anywhere on the map or choose an asset below.",
        );
      },
      { enableHighAccuracy: true, timeout: 10000, maximumAge: 30000 },
    );
  };

  const mapPoints = where && isValidCoordPair(where.lat, where.lng)
    ? [{
        id: "PIN",
        name: "Reported location pin",
        place: reportedAddress || `${Number(where.lat).toFixed(5)}, ${Number(where.lng).toFixed(5)}`,
        lat: Number(where.lat),
        lng: Number(where.lng),
        markerColor: "#06b6d4",
        markerLabel: "PIN",
        provenance: "picked_pin",
      }]
    : [];

  return (
    <div className="grid-2" style={{ alignItems: "start" }}>
      <div className="panel">
        <h2>Report Infrastructure Issue</h2>
        <p className="muted" style={{ marginBottom: 10 }}>
          Share GPS or click the OpenStreetMap street view to auto-detect the address and identify nearby registered assets.
        </p>
        {formError && <div role="alert" className="form-error">{formError}</div>}
        <Loading state={places}>{(list) => {
          const nearby = locInfo?.nearby_assets || [];
          const hasPin = Boolean(where && isValidCoordPair(where.lat, where.lng));
          const effectiveAssetId =
            assetMode === "unmatched"
              ? ""
              : selectedAssetId && selectedAssetId !== "__UNMATCHED__"
                ? selectedAssetId
                : (!hasPin ? (list[0]?.id || "") : "");

          return (
            <Form
              onValidationError={(msg) => setFormError(msg)}
              onSubmit={(data, form) => {
                const fd = buildComplaintFormData(data, where);
                run("complaints", fd, (r) => `Complaint C-${r.id} submitted.`, () => {
                  form.reset();
                  setWhere(null);
                  setNote("");
                  setGeoStatus("idle");
                  setLocInfo(null);
                  setReportedAddress("");
                  setAssetMode("manual");
                  setSelectedAssetId(list[0]?.id || "");
                  clearError();
                  window.dispatchEvent(new Event("ward-refresh"));
                  go("track");
                });
              }}
            >
              <div className="location-control-box stack" style={{ gap: 8 }}>
                <div className="row between">
                  <div className="row" style={{ gap: 8 }}>
                    <button type="button" onClick={locate}>
                      <Icon name="pin" size={15} /> Add my GPS location
                    </button>
                    {hasPin && (
                      <button
                        type="button"
                        className="btn-sm"
                        onClick={() => {
                          abortRef.current?.abort();
                          setWhere(null);
                          setLocInfo(null);
                          setReportedAddress("");
                          setGeoStatus("idle");
                          setAssetMode("manual");
                          setSelectedAssetId(list[0]?.id || "");
                          setNote("");
                        }}
                      >
                        Clear GPS
                      </button>
                    )}
                  </div>
                  {hasPin && (
                    <span className="muted" style={{ fontSize: 12 }}>
                      {where.lat.toFixed(5)}, {where.lng.toFixed(5)}
                    </span>
                  )}
                </div>

                {(geoStatus === "locating" || geoStatus === "loading") && (
                  <div className="advice" role="status" aria-live="polite" style={{ margin: 0 }}>
                    <b>{geoStatus === "locating" ? "Acquiring GPS coordinates…" : "Resolving street address & checking nearby registered assets…"}</b>
                  </div>
                )}

                <label className="row setting-toggle" style={{ gap: 8, cursor: "pointer", fontSize: 12 }}>
                  <input
                    type="checkbox"
                    checked={skipGeocode}
                    onChange={(e) => {
                      const nextSkip = e.target.checked;
                      setSkipGeocode(nextSkip);
                      if (hasPin) resolveCoords(where, radiusM, nextSkip);
                    }}
                  />
                  <span className="muted">
                    Skip external address lookup (keep GPS coordinates &amp; local registered-asset scan only)
                  </span>
                </label>
                <p className="muted" style={{ fontSize: 11.5, margin: 0 }}>
                  When enabled, selected coordinates may be transmitted to an external geocoding provider (© OpenStreetMap Nominatim) to suggest a street address; complaint text, photos, and personal details are never sent.
                </p>

                {(geoStatus === "denied" || geoStatus === "error") && (
                  <div className="setting-note" role="status" aria-live="polite">
                    <span style={{ fontSize: 12.5 }}>{note}</span>
                  </div>
                )}

                {hasPin && geoStatus === "resolved" && locInfo && (
                  <div className="location-resolved-card stack" style={{ gap: 6 }}>
                    <div className="row between">
                      <span className="muted" style={{ fontSize: 11.5, fontWeight: 600, textTransform: "uppercase" }}>
                        Detected Location
                      </span>
                      <span className="muted" style={{ fontSize: 11 }}>
                        {locInfo.attribution || (locInfo.address_available ? "© OpenStreetMap contributors (Nominatim)" : "Local fallback")}
                      </span>
                    </div>
                    {locInfo.address_available ? (
                      <>
                        <div style={{ fontWeight: 600 }}>{locInfo.formatted_address}</div>
                        <div className="row" style={{ gap: 6 }}>
                          {locInfo.components?.road && <Pill tone="Info">{locInfo.components.road}</Pill>}
                          {locInfo.components?.neighbourhood && <Pill tone="Info">{locInfo.components.neighbourhood}</Pill>}
                          {locInfo.components?.city && <Pill tone="Low">{locInfo.components.city}</Pill>}
                        </div>
                      </>
                    ) : (
                      <div className="muted" style={{ fontWeight: 600 }}>
                        {locInfo.fallback_text || "Address unavailable — coordinates saved"}
                      </div>
                    )}
                    <Field label="Confirm / Edit Location Address">
                      <input
                        name="reported_address"
                        maxLength={240}
                        placeholder="Street, locality, or landmark"
                        value={reportedAddress}
                        onChange={(e) => {
                          setReportedAddress(e.target.value);
                          clearError();
                        }}
                      />
                    </Field>
                  </div>
                )}
              </div>

              {hasPin && geoStatus === "resolved" ? (
                <div className="stack" style={{ gap: 8 }}>
                  <input type="hidden" name="asset_id" value={effectiveAssetId} />
                  <div className="row between">
                    <span style={{ fontSize: 12, fontWeight: 600, color: "var(--muted)" }}>
                      Nearby Registered Infrastructure Assets (within {locInfo?.radius_m || radiusM} m)
                    </span>
                    <button
                      type="button"
                      className="link"
                      style={{ fontSize: 12 }}
                      onClick={() => {
                        const nextR = radiusM >= 1500 ? 500 : 1500;
                        setRadiusM(nextR);
                        resolveCoords(where, nextR);
                      }}
                    >
                      {radiusM >= 1500 ? "Narrow to 500 m" : "Expand search to 1.5 km"}
                    </button>
                  </div>

                  {nearby.length > 0 ? (
                    <div className="nearby-list stack" style={{ gap: 6 }}>
                      {nearby.map((a) => {
                        const active = assetMode === "nearby" && selectedAssetId === a.id;
                        return (
                          <button
                            key={a.id}
                            type="button"
                            className={`nearby-asset-btn ${active ? "selected" : ""}`}
                            aria-pressed={active}
                            onClick={() => {
                              setAssetMode("nearby");
                              setSelectedAssetId(a.id);
                              clearError();
                            }}
                          >
                            <div className="row between" style={{ width: "100%" }}>
                              <b>{a.name}</b>
                              <Pill tone="Info">{formatDistanceMeters(a.distance_m)}</Pill>
                            </div>
                            <span className="muted" style={{ fontSize: 12 }}>
                              {a.id} · {a.type} · {a.place}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  ) : (
                    <div className="advice" role="status">
                      <b>No registered asset found near this location</b>
                      <p className="muted" style={{ marginTop: 4, fontSize: 12.5 }}>
                        No municipal asset is registered within {locInfo?.radius_m || radiusM} m of ({where.lat.toFixed(4)}, {where.lng.toFixed(4)}).
                        You can submit this as an unlisted location issue with your exact GPS and resolved address.
                      </p>
                    </div>
                  )}

                  <button
                    type="button"
                    className={`nearby-asset-btn ${assetMode === "unmatched" ? "selected" : ""}`}
                    aria-pressed={assetMode === "unmatched"}
                    onClick={() => {
                      setAssetMode("unmatched");
                      setSelectedAssetId("__UNMATCHED__");
                      clearError();
                    }}
                  >
                    <b>No registered asset found near this location — report unlisted issue here</b>
                  </button>

                  {assetMode === "unmatched" && (
                    <Field label="Infrastructure Issue Category">
                      <select
                        name="issue_category"
                        value={issueCategory}
                        onChange={(e) => {
                          setIssueCategory(e.target.value);
                          clearError();
                        }}
                      >
                        {ISSUE_CATEGORIES.map((cat) => <option key={cat} value={cat}>{cat}</option>)}
                      </select>
                    </Field>
                  )}

                  {list.length > 0 && (
                    <div>
                      <button
                        type="button"
                        className="link"
                        style={{ fontSize: 12 }}
                        onClick={() => {
                          setAssetMode("manual");
                          if (!selectedAssetId || selectedAssetId === "__UNMATCHED__") {
                            setSelectedAssetId(list[0].id);
                          }
                        }}
                      >
                        Or manually select from all {list.length} registered ward assets
                      </button>
                      {assetMode === "manual" && (
                        <Field label="Registered Ward Asset">
                          <select
                            value={selectedAssetId}
                            onChange={(e) => {
                              setSelectedAssetId(e.target.value);
                              clearError();
                            }}
                          >
                            {list.map((a) => <option key={a.id} value={a.id}>{a.name} · {a.place}</option>)}
                          </select>
                        </Field>
                      )}
                    </div>
                  )}
                </div>
              ) : (
                <Field label="What is broken (or pin on map to match nearby assets)">
                  <select
                    name="asset_id"
                    value={selectedAssetId || list[0]?.id || ""}
                    onChange={(e) => {
                      setSelectedAssetId(e.target.value);
                      clearError();
                    }}
                  >
                    {list.map((a) => <option key={a.id} value={a.id}>{a.name} · {a.place}</option>)}
                  </select>
                </Field>
              )}

              <Field label="What is wrong (any language)">
                <textarea name="text" rows="3" required maxLength="500" placeholder="Describe the issue..." onChange={clearError} />
              </Field>
              <Field label="Photo (optional)">
                <input type="file" name="photo" accept="image/*" />
              </Field>
              <button type="submit" className="primary" disabled={busy || geoStatus === "loading"}>Submit Complaint →</button>
            </Form>
          );
        }}</Loading>
      </div>

      <div className="panel">
        <h2>Pin Location on Map</h2>
        <p className="muted" style={{ marginBottom: 10 }}>Click anywhere on the OpenStreetMap street view to attach GPS coordinates and detect location details.</p>
        <LeafletMapWidget
          mode="picker"
          points={mapPoints}
          selectedId={mapPoints.length ? "PIN" : null}
          height={360}
          provenanceNotice={where ? (reportedAddress || "Captured complaint pin (GPS)") : "Click map to drop exact complaint GPS pin"}
          onMapClick={(coords) => applyPinnedCoords(coords)}
        />
      </div>
    </div>
  );
}

function hasValidCoords(c) {
  return isValidCoordPair(c?.lat, c?.lng);
}

function inferAssetType(assetId = "", complaint = null) {
  const prefix = String(assetId || "").split("-")[0].toUpperCase();
  const map = {
    SL: "Streetlight",
    WP: "Water pump",
    DR: "Drain",
    RD: "Road segment",
    PT: "Public toilet",
    CC: "CCTV camera",
    PK: "Park equipment",
    FX: "Fire extinguisher",
  };
  return map[prefix] || complaint?.issue_category || complaint?.ai_category || "Unlisted infrastructure";
}

function complaintMarkerStyle(c) {
  let markerColor = "#f59e0b"; // Received / pending
  if (c.status === "Resolved") markerColor = "#22c55e";
  else if (c.status === "Work done, being checked") markerColor = "#8b5cf6";
  else if (c.status === "Team assigned") markerColor = "#3b82f6";
  const isUrgent = c.ai_urgency === "high" && c.status !== "Resolved";
  return {
    markerColor,
    markerRingColor: isUrgent ? "#ef4444" : undefined,
    isUrgent,
  };
}

function ComplaintModeBar({ mode, go }) {
  if (!go) return null;
  return (
    <div className="tabs" role="tablist" aria-label="Complaint view mode">
      <button
        type="button"
        role="tab"
        aria-selected={mode === "list"}
        className={`tab-btn ${mode === "list" ? "active" : ""}`}
        onClick={() => go("track")}
      >
        Complaint List
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={mode === "map"}
        className={`tab-btn ${mode === "map" ? "active" : ""}`}
        onClick={() => go("complaint_map")}
      >
        Complaint Map
      </button>
    </div>
  );
}

export function Complaints({ go, openOnMap }) {
  const state = useData("complaints");
  const [openLocId, setOpenLocId] = useState(null);

  return (
    <div className="stack">
      <div className="row between">
        <div>
          <h1>Complaints</h1>
          <p className="muted">Track reported issues and view captured GPS locations.</p>
        </div>
        <ComplaintModeBar mode="list" go={go} />
      </div>

      <Loading state={state} empty="No complaints yet.">{(list) => (
        <div className="cards">{list.map((c) => {
          const hasGps = hasValidCoords(c);
          const lat = hasGps ? Number(c.lat) : null;
          const lng = hasGps ? Number(c.lng) : null;
          const isOpen = openLocId === c.id;
          const crit = getComplaintCriticalityMeta(c);

          return (
            <article className="panel" key={c.id}>
              <div className="row between">
                <b>C-{c.id} · {c.asset_name}</b>
                <div className="row" style={{ gap: 8 }}>
                  {hasGps && openOnMap && (
                    <button type="button" className="btn-sm" onClick={() => openOnMap(c.id)}>
                      <Icon name="map" size={14} /> Open on Complaint Map
                    </button>
                  )}
                  {hasGps && (
                    <button
                      type="button"
                      className={isOpen ? "btn-sm primary" : "btn-sm"}
                      onClick={() => setOpenLocId(isOpen ? null : c.id)}
                    >
                      <Icon name="pin" size={14} /> {isOpen ? "Close Location" : "View Location"}
                    </button>
                  )}
                  {c.match_review_required && (
                    <Pill tone="Info">Needs asset match</Pill>
                  )}
                  {crit && crit.isCritical && (
                    <Pill tone="Critical">Critical · {crit.score}/{crit.threshold}</Pill>
                  )}
                  <Pill tone={statusTone(c.status)}>{c.status}</Pill>
                </div>
              </div>
              <p style={{ marginTop: 6 }}>{c.text}</p>
              <p className="muted">
                {c.reported_address || c.place} · {c.created_on}
                {c.ai_category && ` · AI triage: ${c.ai_category} (${c.ai_urgency} urgency)`}
                {crit && ` · Criticality ${crit.score}/${crit.threshold}`}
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

                  <LeafletMapWidget
                    mode="complaints"
                    height={250}
                    selectedId={`C-${c.id}`}
                    provenanceNotice="Source: Citizen complaint GPS"
                    points={[
                      {
                        id: `C-${c.id}`,
                        name: `C-${c.id} · ${c.asset_name}`,
                        place: `${c.place} (${lat.toFixed(5)}, ${lng.toFixed(5)})`,
                        statusLabel: c.status,
                        markerLabel: String(c.id),
                        provenance: "complaint_gps",
                        ...complaintMarkerStyle(c),
                        lat,
                        lng,
                      },
                    ]}
                  />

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
    </div>
  );
}

export function ComplaintMapView({ go, selectedComplaintId, selectComplaint }) {
  // Poll every 20 seconds while Complaint Map is open + instant reload via ward-refresh event
  const state = useData("complaints", 20000);
  const [filter, setFilter] = useState("all");
  const [localPicked, setLocalPicked] = useState(selectedComplaintId ?? null);

  const pickedId = selectedComplaintId ?? localPicked;
  const pick = (id) => {
    setLocalPicked(id);
    selectComplaint?.(id);
  };

  return (
    <div className="stack">
      <div className="row between">
        <div>
          <h1>Complaint Map</h1>
          <p className="muted">Interactive OpenStreetMap view of registered complaints (auto-refreshes every 20s).</p>
        </div>
        <ComplaintModeBar mode="map" go={go} />
      </div>

      <Loading state={state} empty="No complaints recorded yet.">{(list) => {
        const gpsList = list.filter(hasValidCoords);
        const noGpsCount = list.length - gpsList.length;
        const visibleList = list.filter((c) => {
          if (filter === "gps") return hasValidCoords(c);
          if (filter === "nogps") return !hasValidCoords(c);
          if (filter === "urgent") return c.ai_urgency === "high";
          return true;
        });

        const selected =
          visibleList.find((c) => c.id === pickedId) ||
          visibleList.find(hasValidCoords) ||
          visibleList[0] ||
          list.find((c) => c.id === pickedId) ||
          null;
        const selectedHasGps = Boolean(selected && hasValidCoords(selected));

        const points = visibleList.filter(hasValidCoords).map((c) => ({
          id: `C-${c.id}`,
          complaintId: c.id,
          name: `C-${c.id} · ${c.asset_name}`,
          place: c.place,
          statusLabel: c.status,
          markerLabel: String(c.id),
          provenance: "complaint_gps",
          ...complaintMarkerStyle(c),
          lat: Number(c.lat),
          lng: Number(c.lng),
        }));

        return (
          <div className="stack">
            <div className="row between">
              <div className="tabs" style={{ marginBottom: 0 }}>
                <button type="button" className={`tab-btn ${filter === "all" ? "active" : ""}`} onClick={() => setFilter("all")}>All ({list.length})</button>
                <button type="button" className={`tab-btn ${filter === "gps" ? "active" : ""}`} onClick={() => setFilter("gps")}>With GPS ({gpsList.length})</button>
                <button type="button" className={`tab-btn ${filter === "nogps" ? "active" : ""}`} onClick={() => setFilter("nogps")}>No GPS ({noGpsCount})</button>
                <button type="button" className={`tab-btn ${filter === "urgent" ? "active" : ""}`} onClick={() => setFilter("urgent")}>High Urgency</button>
              </div>
              <button type="button" className="btn-sm" onClick={state.reload}>Refresh Now</button>
            </div>

            <div className="complaint-map-layout">
              <div className="panel complaint-list-pane">
                <div className="row between" style={{ marginBottom: 10 }}>
                  <h2>Complaints ({visibleList.length})</h2>
                  <span className="muted" style={{ fontSize: 12 }}>Select to focus</span>
                </div>
                <div className="complaint-scroll">
                  {visibleList.length === 0 ? (
                    <p className="muted">No complaints match this filter.</p>
                  ) : visibleList.map((c) => {
                    const hasGps = hasValidCoords(c);
                    const isSelected = selected?.id === c.id;
                    return (
                      <button
                        type="button"
                        key={c.id}
                        className="complaint-list-item"
                        aria-current={isSelected ? "true" : undefined}
                        onClick={() => pick(c.id)}
                      >
                        <div className="row between" style={{ width: "100%" }}>
                          <b>C-{c.id} · {c.asset_name}</b>
                          <Pill tone={statusTone(c.status)}>{c.status}</Pill>
                        </div>
                        <div className="muted" style={{ fontSize: 12, textAlign: "left" }}>{c.text}</div>
                        <div className="row between" style={{ width: "100%", fontSize: 11.5 }}>
                          <span className="muted">
                            {hasGps ? `📍 ${Number(c.lat).toFixed(4)}, ${Number(c.lng).toFixed(4)}` : "No GPS captured"}
                          </span>
                          {c.ai_urgency && <Pill tone={c.ai_urgency === "high" ? "High" : c.ai_urgency === "low" ? "Low" : "Medium"}>{c.ai_urgency}</Pill>}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="stack">
                <div className="panel stack">
                  <div className="row between">
                    <h2>Live Geographical Map</h2>
                    <div className="row map-legend muted">
                      <span><span className="dot" style={{ background: "#f59e0b" }} />Pending</span>
                      <span><span className="dot" style={{ background: "#3b82f6" }} />Assigned</span>
                      <span><span className="dot" style={{ background: "#8b5cf6" }} />Verification</span>
                      <span><span className="dot" style={{ background: "#22c55e" }} />Resolved</span>
                      <span><span className="dot" style={{ background: "#ef4444" }} />High Urgency Ring</span>
                    </div>
                  </div>

                  <LeafletMapWidget
                    mode="complaints"
                    points={points}
                    selectedId={selectedHasGps ? `C-${selected.id}` : null}
                    onSelect={(pt) => pick(pt.complaintId)}
                    height={430}
                    tall
                    provenanceNotice={`Circular pins show Citizen Complaint GPS (${points.length} plotted). ${OSM_TILE_POLICY_NOTE}`}
                  />
                </div>

                {selected && (
                  <div className="panel stack" aria-label="Selected complaint details">
                    <div className="row between">
                      <div>
                        <h2>C-{selected.id} · {selected.asset_name}</h2>
                        <p className="muted">{inferAssetType(selected.asset_id, selected)} ({selected.asset_id || "Unlisted"}) · Reported {selected.created_on}</p>
                      </div>
                      <div className="row" style={{ gap: 8 }}>
                        {selected.ai_urgency && (
                          <Pill tone={selected.ai_urgency === "high" ? "High" : selected.ai_urgency === "low" ? "Low" : "Medium"}>
                            Urgency: {selected.ai_urgency}
                          </Pill>
                        )}
                        <Pill tone={statusTone(selected.status)}>{selected.status}</Pill>
                      </div>
                    </div>

                    <p>{selected.text}</p>

                    <div className="row between">
                      <span className="muted">
                        Location: <b>{selected.reported_address || selected.place}</b>
                        {selected.ai_category && ` · Category: ${selected.ai_category}`}
                      </span>
                    </div>

                    {selectedHasGps ? (
                      <>
                        <div className="muted">
                          Exact Coordinates: <b>{Number(selected.lat).toFixed(6)}, {Number(selected.lng).toFixed(6)}</b>
                        </div>
                        <div className="row location-actions">
                          <a
                            className="btn-link primary"
                            href={`https://www.google.com/maps/search/?api=1&query=${Number(selected.lat)},${Number(selected.lng)}`}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            Show on Google Maps ↗
                          </a>
                          <a
                            className="btn-link"
                            href={`https://www.google.com/maps/dir/?api=1&destination=${Number(selected.lat)},${Number(selected.lng)}`}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            Get Directions ↗
                          </a>
                        </div>
                      </>
                    ) : (
                      <div className="advice">
                        <b>GPS location was not captured for this complaint.</b>
                        <p className="muted" style={{ marginTop: 4 }}>
                          No coordinates were recorded when this complaint was lodged, so no marker is fabricated on the map.
                        </p>
                      </div>
                    )}

                    <Photo name={selected.photo} label={`Photo for complaint ${selected.id}`} />
                  </div>
                )}
              </div>
            </div>
          </div>
        );
      }}</Loading>
    </div>
  );
}

export function Profile({ user }) {
  const toast = useContext(Toast);
  const [busy, setBusy] = useState(false);
  const [actErr, setActErr] = useState("");
  const [pw, setPw] = useState({ current_password: "", new_password: "", confirm_password: "" });

  async function act(fn) {
    setBusy(true);
    setActErr("");
    try {
      return await fn();
    } catch (e) {
      setActErr(e?.message || "Password update failed.");
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function submitPw(e) {
    e.preventDefault();
    if (pw.new_password !== pw.confirm_password) {
      toast("New passwords do not match.");
      return;
    }
    const res = await act(() =>
      api("account/password", {
        current_password: pw.current_password,
        new_password: pw.new_password,
      })
    );
    if (res?.ok) {
      setPw({ current_password: "", new_password: "", confirm_password: "" });
      toast("Password updated.");
    }
  }

  return (
    <div className="panel narrow">
      <h2>Account Profile</h2>
      <div className="stack" style={{ marginTop: 14 }}>
        <div className="row between"><span className="muted">Name</span><b>{user.name}</b></div>
        <div className="row between"><span className="muted">Username</span><b>{user.username}</b></div>
        <div className="row between"><span className="muted">Role</span><Pill tone="Info">{user.role}</Pill></div>
        {user.team && <div className="row between"><span className="muted">Assigned Team</span><b>{user.team}</b></div>}
      </div>
      <div className="stack" style={{ marginTop: 18, paddingTop: 14, borderTop: "1px solid var(--line)" }}>
        <b>Appearance</b>
        <p className="muted" style={{ fontSize: 12.5 }}>
          Choose Light (default), Dark, or System display mode across this browser.
        </p>
        <ThemeControl />
      </div>
      <form className="stack" style={{ marginTop: 18, paddingTop: 14, borderTop: "1px solid var(--line)" }} onSubmit={submitPw}>
        <b>Change Password</b>
        {actErr && <div role="alert" className="form-error">{actErr}</div>}
        <Field label="Current Password">
          <PasswordInput
            name="current_password"
            autoComplete="current-password"
            required
            value={pw.current_password}
            onChange={(e) => setPw({ ...pw, current_password: e.target.value })}
          />
        </Field>
        <Field label="New Password (min 8 chars)">
          <PasswordInput
            name="new_password"
            autoComplete="new-password"
            minLength={8}
            required
            value={pw.new_password}
            onChange={(e) => setPw({ ...pw, new_password: e.target.value })}
          />
        </Field>
        <Field label="Confirm New Password">
          <PasswordInput
            name="confirm_password"
            autoComplete="new-password"
            minLength={8}
            required
            value={pw.confirm_password}
            onChange={(e) => setPw({ ...pw, confirm_password: e.target.value })}
          />
        </Field>
        <div className="row">
          <button className="btn primary" type="submit">Update Password</button>
        </div>
      </form>
    </div>
  );
}

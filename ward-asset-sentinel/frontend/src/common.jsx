import React, { createContext, useContext, useEffect, useRef, useState } from "react";
import { api } from "./api";

export const Toast = createContext(() => {});

/** Runs a request, shows the outcome, and blocks double submits. */
export function useAction() {
  const toast = useContext(Toast);
  const [busy, setBusy] = useState(false);
  const run = async (path, body, message, after) => {
    setBusy(true);
    try {
      const result = await api(path, body);
      if (message) toast(typeof message === "function" ? message(result) : message);
      after?.(result);
      return result;
    } catch (e) {
      toast(e.message);
    } finally {
      setBusy(false);
    }
  };
  return [busy, run];
}

export const Pill = ({ tone, children }) => <span className={`pill ${tone}`}>{children}</span>;

export const Photo = ({ name, label }) =>
  name ? (
    <a href={`/api/photos/${name}`} target="_blank" rel="noreferrer">
      <img className="proof" src={`/api/photos/${name}`} alt={label} />
    </a>
  ) : null;

export function Loading({ state, empty, children }) {
  if (state.error && !state.data) return <div className="panel">{state.error}</div>;
  if (!state.data) return <div className="panel muted">Loading…</div>;
  if (empty && Array.isArray(state.data) && !state.data.length) return <div className="panel muted">{empty}</div>;
  return children(state.data);
}

export function Form({ onSubmit, children, className = "stack" }) {
  return (
    <form
      className={className}
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit(new FormData(e.currentTarget), e.currentTarget);
      }}
    >
      {children}
    </form>
  );
}

export const values = (formData) => Object.fromEntries(formData);
export const Field = ({ label, children }) => (
  <label className="field">
    <span>{label}</span>
    {children}
  </label>
);

export function Icon({ name, size = 18 }) {
  const paths = {
    logo: <><path d="M4 20V8l5-3v15M9 20V4l6-2v18M15 20V9l5 2v9M2 20h20" /></>,
    dashboard: <><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></>,
    complaints: <><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /></>,
    report: <><path d="M12 9v4M12 17h.01" /><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" /></>,
    profile: <><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" /><circle cx="12" cy="7" r="4" /></>,
    logout: <><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9" /></>,
    assets: <><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z" /></>,
    orders: <><path d="M9 11l3 3L22 4" /><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" /></>,
    map: <><polygon points="1 6 1 22 8 18 16 22 23 18 23 2 16 6 8 2 1 6" /><line x1="8" y1="2" x2="8" y2="18" /><line x1="16" y1="6" x2="16" y2="22" /></>,
    analytics: <><line x1="18" y1="20" x2="18" y2="10" /><line x1="12" y1="20" x2="12" y2="4" /><line x1="6" y1="20" x2="6" y2="14" /></>,
    users: <><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" /><circle cx="9" cy="7" r="4" /><path d="M23 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75" /></>,
    ai: <><rect x="4" y="8" width="16" height="12" rx="3" /><path d="M12 2v6M9 14h.01M15 14h.01M2 13h2M20 13h2" /></>,
    settings: <><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" /></>,
    bell: <><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9M13.73 21a2 2 0 0 1-3.46 0" /></>,
    check: <><polyline points="20 6 9 17 4 12" /></>,
    clock: <><circle cx="12" cy="12" r="10" /><polyline points="12 6 12 12 16 14" /></>,
    trend: <><polyline points="23 6 13.5 15.5 8.5 10.5 1 18" /><polyline points="17 6 23 6 23 12" /></>,
    shield: <><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" /></>,
    send: <><line x1="22" y1="2" x2="11" y2="13" /><polygon points="22 2 15 22 11 13 2 9 22 2" /></>,
    upload: <><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="17 8 12 3 7 8" /><line x1="12" y1="3" x2="12" y2="15" /></>,
    trash: <><polyline points="3 6 5 6 21 6" /><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6M10 11v6M14 11v6M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" /></>,
    chevronRight: <><polyline points="9 18 15 12 9 6" /></>,
    paperclip: <><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48" /></>,
    pin: <><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z" /><circle cx="12" cy="10" r="3" /></>,
  };
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {paths[name] || paths.assets}
    </svg>
  );
}

export function KpiCard({ tone = "blue", icon, label, value }) {
  return (
    <div className={`kpi-card ${tone}`}>
      <div className="kpi-icon"><Icon name={icon} size={20} /></div>
      <div>
        <div className="kpi-label">{label}</div>
        <div className="kpi-val">{value}</div>
      </div>
    </div>
  );
}

const DARK_MAP_STYLES = [
  { elementType: "geometry", stylers: [{ color: "#0b1730" }] },
  { elementType: "labels.text.stroke", stylers: [{ color: "#071022" }] },
  { elementType: "labels.text.fill", stylers: [{ color: "#7f96c4" }] },
  { featureType: "road", elementType: "geometry", stylers: [{ color: "#192d55" }] },
  { featureType: "road.highway", elementType: "geometry", stylers: [{ color: "#264680" }] },
  { featureType: "water", elementType: "geometry", stylers: [{ color: "#050d1d" }] },
  { featureType: "poi.park", elementType: "geometry", stylers: [{ color: "#0e223d" }] },
];

let gmapsPromise = null;
let gmapsAuthFailed = false;
const authListeners = new Set();

if (typeof window !== "undefined") {
  window.gm_authFailure = () => {
    gmapsAuthFailed = true;
    authListeners.forEach((fn) => fn());
  };
}

function loadGoogleMaps(apiKey) {
  if (!apiKey || gmapsAuthFailed) return Promise.reject(new Error("Google Maps unavailable"));
  if (window.google?.maps?.Map) return Promise.resolve(window.google.maps);
  if (gmapsPromise) return gmapsPromise;
  gmapsPromise = new Promise((resolve, reject) => {
    const cb = "__wardGMapsReady";
    window[cb] = async () => {
      try {
        if (window.google?.maps?.importLibrary) {
          await window.google.maps.importLibrary("maps");
        }
        if (gmapsAuthFailed || !window.google?.maps?.Map) {
          reject(new Error("Google Maps auth failed"));
        } else {
          resolve(window.google.maps);
        }
      } catch (e) {
        reject(e);
      }
    };
    const script = document.createElement("script");
    script.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(apiKey)}&loading=async&callback=${cb}`;
    script.async = true;
    script.onerror = () => reject(new Error("Failed to load Google Maps"));
    document.head.appendChild(script);
  });
  return gmapsPromise;
}

function bandColor(band) {
  if (band === "Critical" || band === "High") return "#ef4444";
  if (band === "Medium") return "#f59e0b";
  return "#22c55e";
}

function geoToSvg(lat, lng, centerOutOfBounds = false) {
  const nLat = Number(lat);
  const nLng = Number(lng);
  const inWardBounds = nLat >= 12.958 && nLat <= 12.984 && nLng >= 77.578 && nLng <= 77.614;
  if (centerOutOfBounds && !inWardBounds) {
    return { x: 400, y: 240 };
  }
  const x = Math.max(30, Math.min(770, ((nLng - 77.5800) / 0.0320) * 800));
  const y = Math.max(30, Math.min(450, ((12.9820 - nLat) / 0.0220) * 480));
  return { x, y };
}

function svgToGeo(x, y) {
  const lat = Number((12.9820 - (y / 480) * 0.0220).toFixed(6));
  const lng = Number((77.5800 + (x / 800) * 0.0320).toFixed(6));
  return { lat, lng };
}

/** Real interactive Google Map with status/risk markers, live tile error reporting, and Asset Map fallback. */
export function GoogleMapWidget({
  mapsKey,
  points = [],
  selectedId,
  onSelect,
  onMapClick,
  height = 300,
  tall = false,
  requireLiveMap = false,
}) {
  const hostRef = useRef(null);
  const [fallback, setFallback] = useState(!mapsKey || gmapsAuthFailed);
  const [authNote, setAuthNote] = useState(
    gmapsAuthFailed
      ? "Google Maps JavaScript API authentication failed (check API key, billing, and HTTP referrer restrictions)."
      : !mapsKey
        ? "GOOGLE_MAPS_API_KEY is not configured on the server. Live Google Maps tiles cannot load."
        : "",
  );
  const mapRef = useRef(null);
  const markersRef = useRef([]);
  const infoRef = useRef(null);

  useEffect(() => {
    return () => {
      markersRef.current.forEach((m) => m.setMap(null));
      markersRef.current = [];
      mapRef.current = null;
      infoRef.current = null;
    };
  }, []);

  useEffect(() => {
    const onAuthFail = () => {
      setAuthNote("Google Maps JavaScript API authentication failed (enable Maps JavaScript API & allow localhost referrer).");
      setFallback(true);
    };
    authListeners.add(onAuthFail);
    return () => authListeners.delete(onAuthFail);
  }, []);

  useEffect(() => {
    if (!mapsKey || gmapsAuthFailed) {
      setFallback(true);
      setAuthNote(
        gmapsAuthFailed
          ? "Google Maps JavaScript API authentication failed (check API key, billing, and HTTP referrer restrictions)."
          : "GOOGLE_MAPS_API_KEY is not configured on the server. Live Google Maps tiles cannot load.",
      );
      return;
    }
    setFallback(false);
    setAuthNote("");
    let cancelled = false;
    loadGoogleMaps(mapsKey)
      .then((maps) => {
        if (cancelled || gmapsAuthFailed || !hostRef.current) {
          if (gmapsAuthFailed) setFallback(true);
          return;
        }
        const validPoints = points.filter((p) => p.lat != null && p.lng != null && Number.isFinite(Number(p.lat)) && Number.isFinite(Number(p.lng)));
        const center = validPoints[0]
          ? { lat: Number(validPoints[0].lat), lng: Number(validPoints[0].lng) }
          : { lat: 12.9716, lng: 77.5946 };

        if (!mapRef.current) {
          mapRef.current = new maps.Map(hostRef.current, {
            center,
            zoom: 14,
            styles: DARK_MAP_STYLES,
            disableDefaultUI: false,
            zoomControl: true,
            mapTypeControl: true,
            mapTypeControlOptions: {
              mapTypeIds: ["roadmap", "satellite", "hybrid"],
            },
            streetViewControl: false,
            fullscreenControl: true,
            gestureHandling: "greedy",
          });
        }
        const map = mapRef.current;

        markersRef.current.forEach((m) => m.setMap(null));
        markersRef.current = [];

        const bounds = new maps.LatLngBounds();
        if (!infoRef.current) infoRef.current = new maps.InfoWindow();
        const info = infoRef.current;

        let selectedMarker = null;
        let selectedPos = null;

        validPoints.forEach((p) => {
          const pos = { lat: Number(p.lat), lng: Number(p.lng) };
          bounds.extend(pos);
          const color = p.markerColor || bandColor(p.risk?.band);
          const isSelected = selectedId === p.id;
          const strokeColor = isSelected ? "#ffffff" : (p.markerRingColor || "#ffffff");
          const strokeWeight = isSelected ? 3.5 : (p.markerRingColor ? 2.5 : 1.5);
          const marker = new maps.Marker({
            position: pos,
            map,
            title: `${p.name} (${p.statusLabel || p.risk?.band || "Info"})`,
            label: p.markerLabel != null
              ? { text: String(p.markerLabel), color: "#fff", fontSize: "11px", fontWeight: "700" }
              : p.risk?.score != null
                ? { text: String(p.risk.score), color: "#fff", fontSize: "11px", fontWeight: "700" }
                : undefined,
            zIndex: isSelected ? 999 : (p.isUrgent ? 500 : 100),
            icon: {
              path: maps.SymbolPath.CIRCLE,
              scale: isSelected ? 16 : (p.isUrgent ? 14 : 12),
              fillColor: color,
              fillOpacity: 0.95,
              strokeColor,
              strokeWeight,
            },
          });
          const buildInfoHtml = () => (
            `<div style="color:#0f172a;font-family:system-ui;padding:2px 4px;max-width:240px">
              <b>${p.name}</b><br/>
              <span style="font-size:12px">${p.place ?? ""}</span><br/>
              ${p.statusLabel ? `<span style="font-size:12px;font-weight:600">Status: ${p.statusLabel}</span><br/>` : ""}
              ${p.risk && !p.statusLabel ? `<span style="font-size:12px;font-weight:600">Risk: ${p.risk.score}/100 (${p.risk.band})</span>` : ""}
              <span style="font-size:11px;color:#475569">${pos.lat.toFixed(5)}, ${pos.lng.toFixed(5)}</span>
            </div>`
          );
          marker.addListener("click", () => {
            info.setContent(buildInfoHtml());
            info.open(map, marker);
            onSelect?.(p);
          });
          if (isSelected) {
            selectedMarker = marker;
            selectedPos = pos;
            info.setContent(buildInfoHtml());
            info.open(map, marker);
          }
          markersRef.current.push(marker);
        });

        if (selectedPos) {
          map.panTo(selectedPos);
          if ((map.getZoom() || 0) < 15) map.setZoom(16);
        } else if (validPoints.length > 1 && !bounds.isEmpty()) {
          map.fitBounds(bounds, 48);
        } else if (validPoints.length === 1) {
          map.setCenter({ lat: Number(validPoints[0].lat), lng: Number(validPoints[0].lng) });
          map.setZoom(15);
        }

        if (onMapClick) {
          maps.event.clearListeners(map, "click");
          map.addListener("click", (e) => {
            onMapClick({ lat: e.latLng.lat(), lng: e.latLng.lng() });
          });
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setAuthNote(err?.message ? `Google Maps JavaScript API unavailable: ${err.message}` : "Google Maps JavaScript API unavailable.");
          setFallback(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [mapsKey, fallback, JSON.stringify(points.map((p) => [p.id, p.lat, p.lng, p.markerColor, p.markerRingColor, p.risk?.score, p.risk?.band])), selectedId]);

  if (fallback && requireLiveMap) {
    return (
      <div className={`gmap-box map-error-box ${tall ? "tall" : ""}`} style={{ minHeight: height }}>
        <div className="map-error-inner">
          <div className="feature-icon" style={{ margin: "0 auto" }}><Icon name="report" size={22} /></div>
          <h3>Live Google Maps Unavailable</h3>
          <p className="muted" style={{ maxWidth: 480, margin: "0 auto" }}>
            {authNote || "Google Maps JavaScript API could not load live geographical tiles."}
          </p>
          <p className="muted" style={{ fontSize: 12, maxWidth: 480, margin: "0 auto" }}>
            Configure a valid browser-restricted <code>GOOGLE_MAPS_API_KEY</code> with Maps JavaScript API enabled and HTTP referrer rules for this origin. Complaint records and external Google Maps actions remain accessible in the list and details panel.
          </p>
        </div>
      </div>
    );
  }

  if (fallback) {
    const handleSvgClick = (e) => {
      if (!onMapClick) return;
      const rect = e.currentTarget.getBoundingClientRect();
      const x = ((e.clientX - rect.left) / rect.width) * 800;
      const y = ((e.clientY - rect.top) / rect.height) * 480;
      onMapClick(svgToGeo(x, y));
    };

    return (
      <div className={`gmap-box ${tall ? "tall" : ""}`} style={{ height }}>
        <svg className="svg-map" viewBox="0 0 800 480" preserveAspectRatio="xMidYMid slice" onClick={handleSvgClick}>
          <defs>
            <pattern id="wardGrid" width="40" height="40" patternUnits="userSpaceOnUse">
              <path d="M 40 0 L 0 0 0 40" fill="none" stroke="rgba(96,165,250,0.07)" strokeWidth="1" />
            </pattern>
            <radialGradient id="hotspotRed" cx="50%" cy="50%" r="50%">
              <stop offset="0%" stopColor="rgba(239,68,68,0.28)" />
              <stop offset="100%" stopColor="rgba(239,68,68,0)" />
            </radialGradient>
            <radialGradient id="hotspotAmber" cx="50%" cy="50%" r="50%">
              <stop offset="0%" stopColor="rgba(245,158,11,0.22)" />
              <stop offset="100%" stopColor="rgba(245,158,11,0)" />
            </radialGradient>
          </defs>
          <rect width="800" height="480" fill="url(#wardGrid)" />
          {/* Ward sectors */}
          <polygon points="40,40 280,40 290,210 40,210" fill="rgba(59,130,246,0.08)" stroke="rgba(96,165,250,0.18)" />
          <polygon points="295,40 550,40 540,220 300,210" fill="rgba(239,68,68,0.08)" stroke="rgba(239,68,68,0.22)" />
          <polygon points="560,40 760,40 760,240 555,220" fill="rgba(245,158,11,0.07)" stroke="rgba(245,158,11,0.2)" />
          <polygon points="40,225 290,225 280,440 40,440" fill="rgba(34,197,94,0.07)" stroke="rgba(34,197,94,0.18)" />
          <polygon points="300,225 550,235 580,440 295,440" fill="rgba(245,158,11,0.07)" stroke="rgba(245,158,11,0.18)" />
          <polygon points="565,245 760,250 760,440 595,440" fill="rgba(59,130,246,0.07)" stroke="rgba(96,165,250,0.18)" />
          {/* Park & River */}
          <rect x="65" y="220" width="110" height="80" rx="12" fill="rgba(34,197,94,0.14)" stroke="rgba(34,197,94,0.3)" />
          <text x="120" y="264" fill="#6ee7b7" fontSize="11" textAnchor="middle" opacity="0.8">Children's Park</text>
          <path d="M 10 455 Q 240 390 480 430 T 795 370" fill="none" stroke="rgba(14,165,233,0.25)" strokeWidth="22" strokeLinecap="round" />
          {/* Streets */}
          {["M20 160H780", "M20 360H780", "M300 20V460", "M560 20C560 200 640 260 640 460", "M40 75L760 110"].map((d) => (
            <path key={d} d={d} fill="none" stroke="#1b315b" strokeWidth="10" strokeLinecap="round" />
          ))}
          {["M20 160H780", "M20 360H780", "M300 20V460", "M560 20C560 200 640 260 640 460"].map((d) => (
            <path key={`c-${d}`} d={d} fill="none" stroke="rgba(147,197,253,0.2)" strokeWidth="1.5" strokeDasharray="6 6" />
          ))}
          <text x="165" y="150" fill="#7f96c4" fontSize="11">School Road</text>
          <text x="455" y="225" fill="#7f96c4" fontSize="11">Market Junction</text>
          <text x="645" y="285" fill="#7f96c4" fontSize="11">Hospital Road</text>
          {/* Asset markers */}
          {points.map((q) => {
            const pos = q.x != null && q.y != null ? { x: q.x, y: q.y } : geoToSvg(q.lat ?? 12.9716, q.lng ?? 77.5946, points.length === 1);
            const band = q.risk?.band ?? "Low";
            const color = bandColor(band);
            const isSelected = selectedId === q.id;
            return (
              <g
                key={q.key ?? q.id}
                className={`${band} marker`}
                role="button"
                tabIndex="0"
                onClick={(e) => {
                  e.stopPropagation();
                  onSelect?.(q);
                }}
                onKeyDown={(e) => e.key === "Enter" && onSelect?.(q)}
              >
                {(band === "Critical" || band === "High") && <circle cx={pos.x} cy={pos.y} r="44" fill="url(#hotspotRed)" />}
                {band === "Medium" && <circle cx={pos.x} cy={pos.y} r="36" fill="url(#hotspotAmber)" />}
                <circle
                  cx={pos.x}
                  cy={pos.y}
                  r={isSelected ? 21 : 17}
                  style={{ fill: color, stroke: isSelected ? "#fff" : "#071226", strokeWidth: isSelected ? 3 : 2 }}
                />
                <text className="inside" x={pos.x} y={pos.y + 4}>{q.risk?.score ?? "•"}</text>
                <text x={pos.x} y={pos.y + 32}>{q.id}</text>
              </g>
            );
          })}
        </svg>
        {authNote && <div className="map-note">{authNote}</div>}
      </div>
    );
  }

  return <div ref={hostRef} className={`gmap-box ${tall ? "tall" : ""}`} style={{ height }} />;
}

const ROLE_CHAT_META = {
  public: {
    title: "WardSense AI Assistant",
    intro: (u) => `Hi ${u.name}! I will guide you step-by-step through lodging complaints or checking status.`,
    chips: ["File a Complaint", "My Complaint Status", "List Ward Assets"],
    placeholder: "Type a message or pick an option above...",
    welcomeOptions: [
      { label: "File a Complaint", kind: "wizard_complaint" },
      { label: "My Complaint Status", kind: "ask", query: "What is the status of my complaints?" },
      { label: "Browse Ward Assets", kind: "ask", query: "List all ward assets and their locations." },
    ],
  },
  employee: {
    title: "WardSense Officer AI",
    intro: (u) => `Hi ${u.name}! I can guide you step-by-step through filing complaints, inspections, and verifications.`,
    chips: ["File a Complaint", "Record Inspection", "Verify Work Order", "High-Risk Assets"],
    placeholder: "Type a message or pick an action...",
    welcomeOptions: [
      { label: "File a Complaint", kind: "wizard_complaint" },
      { label: "Record Inspection", kind: "wizard_inspect" },
      { label: "Verify Work Order", kind: "wizard_verify" },
      { label: "High-Risk Assets", kind: "ask", query: "Which assets are high risk or overdue right now?" },
    ],
  },
  technician: {
    title: "WardSense Crew AI",
    intro: (u) => `Hi ${u.name}! Manage your ${u.team || "team"} work orders or file a complaint step-by-step right here.`,
    chips: ["Complete Work Order", "File a Complaint", "My Pending Jobs"],
    placeholder: "Type a message or pick a task...",
    welcomeOptions: [
      { label: "Complete Work Order", kind: "wizard_complete" },
      { label: "File a Complaint", kind: "wizard_complaint" },
      { label: "My Pending Jobs", kind: "ask", query: "List my pending work orders and due dates." },
    ],
  },
  admin: {
    title: "WardSense AI Assistant",
    intro: (u) => `Hi ${u.name}! Run all operations step-by-step: complaints, inspections, verifications, team dispatch, or AI analysis.`,
    chips: ["File a Complaint", "Record Inspection", "Verify Work Order", "Assign Team", "Run Planning Cycle"],
    placeholder: "Type a question or pick a guided workflow...",
    welcomeOptions: [
      { label: "File a Complaint", kind: "wizard_complaint" },
      { label: "Record Inspection", kind: "wizard_inspect" },
      { label: "Verify Work Order", kind: "wizard_verify" },
      { label: "Assign Team", kind: "wizard_assign" },
      { label: "Run Planning Cycle", kind: "action", tool: "run_planning_cycle", args: {}, labelText: "Run Planning Cycle" },
    ],
  },
};

const DEPARTMENTS = [
  { label: "Electrical (Streetlight / CCTV)", types: ["Streetlight", "CCTV camera"] },
  { label: "Water & Drainage (Pump / Drain)", types: ["Water pump", "Drain"] },
  { label: "Roads & Parks", types: ["Road segment", "Park equipment"] },
  { label: "Sanitation & Fire Safety", types: ["Public toilet", "Fire extinguisher"] },
];

function nowLabel() {
  return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** Docked right-hand AI Assistant chatbot panel with step-by-step guided workflows for all roles. */
export function AssistantPanel({ user, ai, open, onClose }) {
  const toast = useContext(Toast);
  const meta = ROLE_CHAT_META[user.role] || ROLE_CHAT_META.public;
  const makeWelcome = () => [{
    role: "ai",
    text: meta.intro(user),
    stepTitle: "Quick Workflows",
    prompt: "How would you like to proceed?",
    bullets: meta.welcomeOptions.map((o) => o.label),
    options: meta.welcomeOptions,
    time: nowLabel(),
    actions: [],
  }];
  const [messages, setMessages] = useState(makeWelcome);
  const [input, setInput] = useState("");
  const [photo, setPhoto] = useState(null);
  const [gps, setGps] = useState(null);
  const [wizard, setWizard] = useState(null);
  const [busy, setBusy] = useState(false);
  const endRef = useRef(null);
  const fileRef = useRef(null);
  const inputRef = useRef(null);

  useEffect(() => {
    setMessages(makeWelcome());
    setWizard(null);
    setInput("");
    setPhoto(null);
    setGps(null);
  }, [user.id, user.role]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, busy, open]);

  useEffect(() => {
    const onPrompt = (e) => {
      const { text, startWizard } = e.detail || {};
      if (startWizard === "complaint") {
        startComplaintWizard();
      } else if (text) {
        setInput(text);
        setTimeout(() => inputRef.current?.focus(), 60);
      }
    };
    window.addEventListener("ward-chat-prompt", onPrompt);
    return () => window.removeEventListener("ward-chat-prompt", onPrompt);
  });

  if (!open) return null;

  const pushAi = (msg) => setMessages((prev) => [...prev, { role: "ai", time: nowLabel(), actions: [], ...msg }]);
  const pushUser = (text) => setMessages((prev) => [...prev, { role: "user", text, time: nowLabel() }]);

  const runServerAction = async (userLabel, tool, args, attachPhoto, attachGps) => {
    setBusy(true);
    try {
      let body;
      if (attachPhoto || attachGps) {
        body = new FormData();
        body.set("action", JSON.stringify({ tool, args }));
        if (attachPhoto) body.set("photo", attachPhoto);
        if (attachGps) {
          body.set("lat", String(attachGps.lat));
          body.set("lng", String(attachGps.lng));
        }
      } else {
        body = { action: { tool, args } };
      }
      const res = await api("agent/chat", body);
      setPhoto(null);
      setGps(null);
      if (fileRef.current) fileRef.current.value = "";
      setWizard(null);
      pushAi({
        text: res.reply,
        actions: res.actions || [],
        options: meta.welcomeOptions.slice(0, 2),
      });
      if (res.actions?.length) window.dispatchEvent(new Event("ward-refresh"));
    } catch (e) {
      pushAi({ text: `Could not complete: ${e.message}` });
    } finally {
      setBusy(false);
    }
  };

  const startComplaintWizard = () => {
    setWizard({ flow: "complaint", step: "dept" });
    pushAi({
      intro: "I will guide you through lodging your official infrastructure complaint step-by-step.",
      stepTitle: "Step 1 of 5: Target Infrastructure Department",
      prompt: "Which department or asset category does this complaint concern?",
      bullets: DEPARTMENTS.map((d) => d.label),
      options: [
        ...DEPARTMENTS.map((d) => ({ label: d.label, kind: "complaint_dept", dept: d })),
        { label: "Cancel", kind: "cancel" },
      ],
    });
  };

  const startInspectWizard = async () => {
    setBusy(true);
    try {
      const places = await api("places");
      setWizard({ flow: "inspect", step: "asset" });
      pushAi({
        intro: "I will guide you through recording an infrastructure inspection step-by-step.",
        stepTitle: "Step 1 of 3: Select Asset",
        prompt: "Which ward asset did you inspect?",
        bullets: places.slice(0, 8).map((a) => `${a.id} · ${a.name}`),
        options: [
          ...places.map((a) => ({ label: `${a.id} · ${a.name}`, kind: "inspect_asset", asset: a })),
          { label: "Cancel", kind: "cancel" },
        ],
      });
    } catch (e) {
      pushAi({ text: `Could not load assets: ${e.message}` });
    } finally {
      setBusy(false);
    }
  };

  const startVerifyWizard = async () => {
    setBusy(true);
    try {
      const orders = (await api("orders")).filter((o) => o.status === "review");
      if (!orders.length) {
        pushAi({ text: "No work orders are currently waiting in review.", options: meta.welcomeOptions.slice(0, 2) });
        return;
      }
      setWizard({ flow: "verify", step: "order" });
      pushAi({
        intro: "Let's verify completed field work step-by-step.",
        stepTitle: "Step 1 of 2: Select Work Order in Review",
        prompt: "Which work order would you like to review?",
        bullets: orders.map((o) => `WO-${o.id} · ${o.asset_name} (${o.team || "Inspection"})`),
        options: [
          ...orders.map((o) => ({ label: `WO-${o.id} · ${o.asset_name}`, kind: "verify_order", order: o })),
          { label: "Cancel", kind: "cancel" },
        ],
      });
    } catch (e) {
      pushAi({ text: `Could not load orders: ${e.message}` });
    } finally {
      setBusy(false);
    }
  };

  const startCompleteWizard = async () => {
    setBusy(true);
    try {
      const orders = (await api("orders")).filter((o) => o.status === "assigned");
      if (!orders.length) {
        pushAi({ text: "You have no pending assigned work orders right now.", options: meta.welcomeOptions.slice(0, 2) });
        return;
      }
      setWizard({ flow: "complete", step: "order" });
      pushAi({
        intro: "I will guide you through marking a work order done step-by-step.",
        stepTitle: "Step 1 of 3: Select Assigned Work Order",
        prompt: "Which work order did you finish?",
        bullets: orders.map((o) => `WO-${o.id} · ${o.asset_name} (due ${o.due_on})`),
        options: [
          ...orders.map((o) => ({ label: `WO-${o.id} · ${o.asset_name}`, kind: "complete_order", order: o })),
          { label: "Cancel", kind: "cancel" },
        ],
      });
    } catch (e) {
      pushAi({ text: `Could not load work orders: ${e.message}` });
    } finally {
      setBusy(false);
    }
  };

  const startAssignWizard = async () => {
    setBusy(true);
    try {
      const [orders, ov] = await Promise.all([api("orders"), api("overview")]);
      const open = orders.filter((o) => o.status === "queued" || o.status === "assigned");
      if (!open.length) {
        pushAi({ text: "No queued or assignable work orders found.", options: meta.welcomeOptions.slice(0, 2) });
        return;
      }
      setWizard({ flow: "assign", step: "order", teams: ov.teams || [] });
      pushAi({
        intro: "Let's assign a maintenance crew step-by-step.",
        stepTitle: "Step 1 of 2: Select Work Order",
        prompt: "Which work order do you want to assign?",
        bullets: open.slice(0, 8).map((o) => `WO-${o.id} · ${o.asset_name} (${o.team || "unassigned"})`),
        options: [
          ...open.slice(0, 8).map((o) => ({ label: `WO-${o.id} · ${o.asset_name}`, kind: "assign_order", order: o, teams: ov.teams || [] })),
          { label: "Cancel", kind: "cancel" },
        ],
      });
    } catch (e) {
      pushAi({ text: `Could not load orders: ${e.message}` });
    } finally {
      setBusy(false);
    }
  };

  const handleOption = async (opt) => {
    if (busy) return;
    if (opt.kind === "cancel") {
      pushUser("Cancel");
      setWizard(null);
      pushAi({ text: "Cancelled. Pick an option below or ask a question anytime.", options: meta.welcomeOptions });
      return;
    }
    if (opt.kind === "wizard_complaint") { pushUser("File a Complaint"); return startComplaintWizard(); }
    if (opt.kind === "wizard_inspect") { pushUser("Record Inspection"); return startInspectWizard(); }
    if (opt.kind === "wizard_verify") { pushUser("Verify Work Order"); return startVerifyWizard(); }
    if (opt.kind === "wizard_complete") { pushUser("Complete Work Order"); return startCompleteWizard(); }
    if (opt.kind === "wizard_assign") { pushUser("Assign Team"); return startAssignWizard(); }
    if (opt.kind === "ask") return send(opt.query);
    if (opt.kind === "action") {
      pushUser(opt.labelText || opt.label);
      return runServerAction(opt.label, opt.tool, opt.args, null, null);
    }

    // Complaint wizard transitions
    if (opt.kind === "complaint_dept") {
      pushUser(opt.dept.label);
      setBusy(true);
      try {
        const places = await api("places");
        const matched = places.filter((a) => opt.dept.types.includes(a.type));
        setWizard({ flow: "complaint", step: "asset", dept: opt.dept.label });
        pushAi({
          stepTitle: "Step 2 of 5: Select Specific Asset",
          prompt: `Which ${opt.dept.label} asset has the problem?`,
          bullets: matched.map((a) => `${a.id} · ${a.name} (${a.place})`),
          options: [
            ...matched.map((a) => ({ label: `${a.id} · ${a.name}`, kind: "complaint_asset", asset: a })),
            { label: "Cancel", kind: "cancel" },
          ],
        });
      } finally {
        setBusy(false);
      }
      return;
    }

    if (opt.kind === "complaint_asset") {
      pushUser(`${opt.asset.id} · ${opt.asset.name}`);
      setWizard({ flow: "complaint", step: "text", asset: opt.asset });
      pushAi({
        stepTitle: "Step 3 of 5: Describe the Problem",
        prompt: `Type what is wrong with ${opt.asset.name} in the box below (any language), or pick a common issue:`,
        options: [
          { label: "Not working / Outage", kind: "complaint_text", text: "Not working / Outage", asset: opt.asset },
          { label: "Damaged / Broken", kind: "complaint_text", text: "Damaged / Broken", asset: opt.asset },
          { label: "Blocked / Leakage", kind: "complaint_text", text: "Blocked / Leakage", asset: opt.asset },
          { label: "Safety hazard", kind: "complaint_text", text: "Urgent safety hazard", asset: opt.asset },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      setTimeout(() => inputRef.current?.focus(), 60);
      return;
    }

    if (opt.kind === "complaint_text") {
      pushUser(opt.text);
      setWizard({ flow: "complaint", step: "attach", asset: opt.asset, text: opt.text });
      pushAi({
        stepTitle: "Step 4 of 5: Attach Photo & GPS (Optional)",
        prompt: "You can attach a photo or pin your GPS location, then continue to review:",
        options: [
          { label: "Attach Photo (📷)", kind: "pick_photo" },
          { label: "Pin My GPS (📍)", kind: "pick_gps" },
          { label: "Continue to Review", kind: "complaint_review", asset: opt.asset, text: opt.text },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }

    if (opt.kind === "pick_photo") {
      fileRef.current?.click();
      return;
    }
    if (opt.kind === "pick_gps") {
      pinGps();
      return;
    }

    if (opt.kind === "complaint_review") {
      pushUser("Continue to Review");
      setWizard({ flow: "complaint", step: "confirm", asset: opt.asset, text: opt.text });
      pushAi({
        stepTitle: "Step 5 of 5: Confirm & Submit Complaint",
        prompt: "Please review your complaint details:",
        bullets: [
          `Asset: ${opt.asset.id} · ${opt.asset.name}`,
          `Issue: ${opt.text}`,
          `Photo: ${photo ? photo.name : "None"}`,
          `GPS: ${gps ? `${gps.lat.toFixed(4)}, ${gps.lng.toFixed(4)}` : "None"}`,
        ],
        options: [
          { label: "Confirm & Submit Complaint", kind: "complaint_submit", asset: opt.asset, text: opt.text },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }

    if (opt.kind === "complaint_submit") {
      pushUser("Confirm & Submit Complaint");
      return runServerAction("Submit complaint", "submit_complaint", { asset_id: opt.asset.id, text: opt.text }, photo, gps);
    }

    // Inspection wizard transitions
    if (opt.kind === "inspect_asset") {
      pushUser(`${opt.asset.id} · ${opt.asset.name}`);
      setWizard({ flow: "inspect", step: "condition", asset: opt.asset });
      pushAi({
        stepTitle: "Step 2 of 3: Condition Rating",
        prompt: `Rate the physical condition of ${opt.asset.name}:`,
        options: [
          { label: "1 · Unsafe", kind: "inspect_cond", asset: opt.asset, cond: 1 },
          { label: "2 · Poor", kind: "inspect_cond", asset: opt.asset, cond: 2 },
          { label: "3 · Worn", kind: "inspect_cond", asset: opt.asset, cond: 3 },
          { label: "4 · Fair", kind: "inspect_cond", asset: opt.asset, cond: 4 },
          { label: "5 · Good", kind: "inspect_cond", asset: opt.asset, cond: 5 },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }

    if (opt.kind === "inspect_cond") {
      pushUser(`${opt.cond} / 5`);
      setWizard({ flow: "inspect", step: "findings", asset: opt.asset, cond: opt.cond });
      pushAi({
        stepTitle: "Step 3 of 3: Inspection Findings",
        prompt: "Type your inspection findings below or pick a quick note:",
        options: [
          { label: "Routine check completed", kind: "inspect_submit", asset: opt.asset, cond: opt.cond, findings: "Routine check completed" },
          { label: "Needs immediate repair", kind: "inspect_submit", asset: opt.asset, cond: opt.cond, findings: "Needs immediate repair" },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      setTimeout(() => inputRef.current?.focus(), 60);
      return;
    }

    if (opt.kind === "inspect_submit") {
      pushUser(opt.findings);
      return runServerAction("Record inspection", "record_inspection", { asset_id: opt.asset.id, condition: opt.cond, findings: opt.findings }, null, null);
    }

    // Verify wizard transitions
    if (opt.kind === "verify_order") {
      pushUser(`WO-${opt.order.id} · ${opt.order.asset_name}`);
      setWizard({ flow: "verify", step: "decision", order: opt.order });
      pushAi({
        stepTitle: "Step 2 of 2: Verification Decision",
        prompt: `Work note: "${opt.order.note || "No note"}". Choose verification outcome:`,
        options: [
          { label: "Approve & Close", kind: "verify_submit", order: opt.order, approved: true, replaced: false },
          { label: "Approve (Asset Replaced)", kind: "verify_submit", order: opt.order, approved: true, replaced: true },
          { label: "Send Back for Rework", kind: "verify_submit", order: opt.order, approved: false, replaced: false },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }

    if (opt.kind === "verify_submit") {
      pushUser(opt.label);
      return runServerAction(opt.label, "verify_work_order", {
        order_id: opt.order.id,
        approved: opt.approved,
        replaced: opt.replaced,
        comment: opt.approved ? "Verified via chatbot" : "Reopened via chatbot",
      }, null, null);
    }

    // Technician complete work order transitions
    if (opt.kind === "complete_order") {
      pushUser(`WO-${opt.order.id} · ${opt.order.asset_name}`);
      setWizard({ flow: "complete", step: "photo", order: opt.order });
      pushAi({
        stepTitle: "Step 2 of 3: Attach Required Proof Photo",
        prompt: "Attach a photo of the finished work using the button below, then continue:",
        options: [
          { label: "Attach Proof Photo (📷)", kind: "pick_photo" },
          { label: "Continue to Work Note", kind: "complete_note", order: opt.order },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }

    if (opt.kind === "complete_note") {
      if (!photo) {
        toast("Please attach a proof photo first.");
        fileRef.current?.click();
        return;
      }
      pushUser("Proof photo attached");
      setWizard({ flow: "complete", step: "note", order: opt.order });
      pushAi({
        stepTitle: "Step 3 of 3: Work Done Note",
        prompt: "Type what you repaired or choose a quick summary:",
        options: [
          { label: "Repair completed & tested", kind: "complete_submit", order: opt.order, note: "Repair completed & tested" },
          { label: "Replaced faulty component", kind: "complete_submit", order: opt.order, note: "Replaced faulty component" },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      setTimeout(() => inputRef.current?.focus(), 60);
      return;
    }

    if (opt.kind === "complete_submit") {
      pushUser(opt.note);
      return runServerAction(opt.note, "complete_work_order", { order_id: opt.order.id, note: opt.note }, photo, null);
    }

    // Admin assign team transitions
    if (opt.kind === "assign_order") {
      pushUser(`WO-${opt.order.id} · ${opt.order.asset_name}`);
      setWizard({ flow: "assign", step: "team", order: opt.order });
      pushAi({
        stepTitle: "Step 2 of 2: Choose Maintenance Team",
        prompt: `Assign WO-${opt.order.id} (${opt.order.asset_name}) to which team?`,
        bullets: opt.teams.map((t) => `${t.name} (${t.skill} · ${t.load}/${t.capacity})`),
        options: [
          ...opt.teams.map((t) => ({ label: t.name, kind: "assign_submit", order: opt.order, team: t.name })),
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }

    if (opt.kind === "assign_submit") {
      pushUser(opt.team);
      return runServerAction(opt.team, "assign_team", { order_id: opt.order.id, team: opt.team }, null, null);
    }
  };

  const pinGps = () => {
    if (!navigator.geolocation) return toast("This browser cannot share a location.");
    navigator.geolocation.getCurrentPosition(
      (p) => {
        setGps({ lat: p.coords.latitude, lng: p.coords.longitude });
        toast("GPS location attached to chat.");
      },
      () => toast("Could not get GPS location."),
    );
  };

  const send = async (preset) => {
    const text = (preset ?? input).trim();
    if (!text || busy) return;
    if (preset === "File a Complaint") return handleOption({ kind: "wizard_complaint" });
    if (preset === "Record Inspection") return handleOption({ kind: "wizard_inspect" });
    if (preset === "Verify Work Order") return handleOption({ kind: "wizard_verify" });
    if (preset === "Complete Work Order") return handleOption({ kind: "wizard_complete" });
    if (preset === "Assign Team") return handleOption({ kind: "wizard_assign" });
    if (preset === "Run Planning Cycle") return handleOption({ kind: "action", tool: "run_planning_cycle", args: {}, labelText: "Run Planning Cycle" });

    if (!preset) setInput("");

    // Capture typed text if inside a free-text wizard step
    if (!preset && wizard?.flow === "complaint" && wizard.step === "text") {
      return handleOption({ kind: "complaint_text", text, asset: wizard.asset });
    }
    if (!preset && wizard?.flow === "inspect" && wizard.step === "findings") {
      return handleOption({ kind: "inspect_submit", asset: wizard.asset, cond: wizard.cond, findings: text });
    }
    if (!preset && wizard?.flow === "complete" && wizard.step === "note") {
      return handleOption({ kind: "complete_submit", order: wizard.order, note: text });
    }

    const attachTags = [
      photo ? `📷 ${photo.name}` : null,
      gps ? `📍 ${gps.lat.toFixed(4)}, ${gps.lng.toFixed(4)}` : null,
    ].filter(Boolean);
    const displayUser = attachTags.length ? `${text}\n[${attachTags.join(" · ")}]` : text;

    const next = [...messages, { role: "user", text: displayUser, time: nowLabel() }];
    setMessages(next);
    setBusy(true);

    try {
      let body;
      if (photo || gps) {
        body = new FormData();
        body.set("message", text);
        body.set("history", JSON.stringify(next.slice(-6).map((m) => ({ role: m.role, text: m.text }))));
        if (photo) body.set("photo", photo);
        if (gps) {
          body.set("lat", String(gps.lat));
          body.set("lng", String(gps.lng));
        }
      } else {
        body = { message: text, history: next.slice(-6).map((m) => ({ role: m.role, text: m.text })) };
      }

      const res = await api("agent/chat", body);
      setPhoto(null);
      setGps(null);
      if (fileRef.current) fileRef.current.value = "";
      pushAi({ text: res.reply, actions: res.actions || [] });
      if (res.actions?.length) {
        window.dispatchEvent(new Event("ward-refresh"));
      }
    } catch (e) {
      pushAi({ text: `Error: ${e.message}` });
    } finally {
      setBusy(false);
    }
  };

  return (
    <aside className="assistant-dock" aria-label="WardSense AI Assistant">
      <div className="assistant-head">
        <div className="row" style={{ gap: 10, flexWrap: "nowrap" }}>
          <div className="assistant-avatar"><Icon name="ai" size={18} /></div>
          <div style={{ minWidth: 0 }}>
            <div className="assistant-title">{meta.title}</div>
            <div className="assistant-status">
              <span className={`status-dot ${ai ? "live" : "rule"}`} />
              <span>{ai ? "Gemini AI Live" : "Rule Assistant"}</span>
            </div>
          </div>
        </div>
        <div className="row" style={{ gap: 4 }}>
          <button
            type="button"
            className="icon-btn-sm"
            title="Clear conversation"
            aria-label="Clear conversation"
            onClick={() => { setWizard(null); setMessages(makeWelcome()); }}
          >
            <Icon name="trash" size={15} />
          </button>
          <button
            type="button"
            className="icon-btn-sm"
            title="Collapse assistant"
            aria-label="Collapse assistant"
            onClick={onClose}
          >
            <Icon name="chevronRight" size={16} />
          </button>
        </div>
      </div>

      <div className="assistant-body">
        {messages.map((m, i) => {
          const isLastAi = m.role === "ai" && i === messages.length - 1;
          return (
            <div key={i} className={`assistant-msg-wrap ${m.role}`}>
              <div className={`assistant-bubble ${m.role}`}>
                {m.intro && <p className="wiz-intro">{m.intro}</p>}
                {m.stepTitle && <div className="wiz-step">{m.stepTitle}</div>}
                {m.prompt && <p className="wiz-prompt">{m.prompt}</p>}
                {m.text && <div style={{ whiteSpace: "pre-wrap" }}>{m.text}</div>}
                {m.bullets?.length > 0 && (
                  <ul className="wiz-bullets">
                    {m.bullets.map((b, idx) => <li key={idx}>{b}</li>)}
                  </ul>
                )}
                {m.actions?.length > 0 && (
                  <div className="action-badges">
                    {m.actions.map((act, idx) => (
                      <span key={idx} className="action-badge">✓ {act}</span>
                    ))}
                  </div>
                )}
                {m.options?.length > 0 && isLastAi && (
                  <div className="wiz-options">
                    {m.options.map((opt, idx) => (
                      <button
                        key={idx}
                        type="button"
                        className={`wiz-pill ${opt.kind === "cancel" ? "cancel" : ""}`}
                        disabled={busy}
                        onClick={() => handleOption(opt)}
                      >
                        {opt.label} {opt.kind === "cancel" ? "" : "→"}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <span className="assistant-time">{m.time}</span>
            </div>
          );
        })}
        {busy && (
          <div className="assistant-msg-wrap ai">
            <div className="assistant-bubble ai muted">Working on it…</div>
          </div>
        )}
        <div ref={endRef} />
      </div>

      <div className="assistant-foot">
        <div className="assistant-chips">
          {meta.chips.map((c) => (
            <button key={c} type="button" className="assistant-chip" disabled={busy} onClick={() => send(c)}>
              {c}
            </button>
          ))}
        </div>

        {(photo || gps) && (
          <div className="row" style={{ gap: 6 }}>
            {photo && (
              <span className="attach-pill">
                📷 {photo.name.slice(0, 18)}
                <button type="button" onClick={() => { setPhoto(null); if (fileRef.current) fileRef.current.value = ""; }}>×</button>
              </span>
            )}
            {gps && (
              <span className="attach-pill">
                📍 {gps.lat.toFixed(3)}, {gps.lng.toFixed(3)}
                <button type="button" onClick={() => setGps(null)}>×</button>
              </span>
            )}
          </div>
        )}

        <form
          className="assistant-input"
          onSubmit={(e) => {
            e.preventDefault();
            send();
          }}
        >
          <input
            ref={fileRef}
            type="file"
            accept="image/*"
            style={{ display: "none" }}
            onChange={(e) => {
              const file = e.target.files?.[0] || null;
              setPhoto(file);
              if (file) toast(`Attached ${file.name}`);
            }}
          />
          <button
            type="button"
            className="icon-btn-sm"
            title="Attach photo"
            aria-label="Attach photo"
            disabled={busy}
            onClick={() => fileRef.current?.click()}
          >
            <Icon name="paperclip" size={16} />
          </button>
          <button
            type="button"
            className="icon-btn-sm"
            title="Attach GPS location"
            aria-label="Attach GPS location"
            disabled={busy}
            onClick={pinGps}
          >
            <Icon name="pin" size={16} />
          </button>
          <input
            ref={inputRef}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={meta.placeholder}
            disabled={busy}
          />
          <button type="submit" className="primary btn-send" disabled={busy || !input.trim()} aria-label="Send message">
            <Icon name="send" size={15} />
          </button>
        </form>
      </div>
    </aside>
  );
}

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

function geoToSvg(lat, lng) {
  const x = Math.max(30, Math.min(770, ((Number(lng) - 77.5800) / 0.0320) * 800));
  const y = Math.max(30, Math.min(450, ((12.9820 - Number(lat)) / 0.0220) * 480));
  return { x, y };
}

function svgToGeo(x, y) {
  const lat = Number((12.9820 - (y / 480) * 0.0220).toFixed(6));
  const lng = Number((77.5800 + (x / 800) * 0.0320).toFixed(6));
  return { lat, lng };
}

/** Real interactive Google Map with risk-colored markers and rich GIS Ward Map fallback. */
export function GoogleMapWidget({ mapsKey, points = [], selectedId, onSelect, onMapClick, height = 300, tall = false }) {
  const hostRef = useRef(null);
  const [fallback, setFallback] = useState(!mapsKey || gmapsAuthFailed);
  const [authNote, setAuthNote] = useState(gmapsAuthFailed ? "Enable Maps JavaScript API on key for live Google tiles" : "");
  const mapRef = useRef(null);
  const markersRef = useRef([]);

  useEffect(() => {
    const onAuthFail = () => {
      setAuthNote("Enable Maps JavaScript API on key for live Google tiles");
      setFallback(true);
    };
    authListeners.add(onAuthFail);
    return () => authListeners.delete(onAuthFail);
  }, []);

  useEffect(() => {
    if (!mapsKey || gmapsAuthFailed) {
      setFallback(true);
      return;
    }
    let cancelled = false;
    loadGoogleMaps(mapsKey)
      .then((maps) => {
        if (cancelled || gmapsAuthFailed || !hostRef.current) {
          if (gmapsAuthFailed) setFallback(true);
          return;
        }
        const center = points[0]?.lat != null
          ? { lat: points[0].lat, lng: points[0].lng }
          : { lat: 12.9716, lng: 77.5946 };

        if (!mapRef.current) {
          mapRef.current = new maps.Map(hostRef.current, {
            center,
            zoom: 14,
            styles: DARK_MAP_STYLES,
            disableDefaultUI: false,
            mapTypeControl: true,
            streetViewControl: false,
            fullscreenControl: true,
          });
        }
        const map = mapRef.current;

        markersRef.current.forEach((m) => m.setMap(null));
        markersRef.current = [];

        const bounds = new maps.LatLngBounds();
        const info = new maps.InfoWindow();

        points.forEach((p) => {
          if (p.lat == null || p.lng == null) return;
          const pos = { lat: Number(p.lat), lng: Number(p.lng) };
          bounds.extend(pos);
          const color = bandColor(p.risk?.band);
          const marker = new maps.Marker({
            position: pos,
            map,
            title: `${p.name} (${p.risk?.band ?? "Info"})`,
            label: p.risk?.score != null ? { text: String(p.risk.score), color: "#fff", fontSize: "11px", fontWeight: "700" } : undefined,
            icon: {
              path: maps.SymbolPath.CIRCLE,
              scale: selectedId === p.id ? 15 : 12,
              fillColor: color,
              fillOpacity: 0.95,
              strokeColor: "#ffffff",
              strokeWeight: selectedId === p.id ? 2.5 : 1.5,
            },
          });
          marker.addListener("click", () => {
            info.setContent(
              `<div style="color:#0f172a;font-family:system-ui;padding:2px 4px">
                <b>${p.name}</b><br/>
                <span style="font-size:12px">${p.place ?? ""}</span><br/>
                ${p.risk ? `<span style="font-size:12px;font-weight:600">Risk: ${p.risk.score}/100 (${p.risk.band})</span>` : ""}
              </div>`,
            );
            info.open(map, marker);
            onSelect?.(p);
          });
          markersRef.current.push(marker);
        });

        if (points.length > 1 && !bounds.isEmpty()) {
          map.fitBounds(bounds, 48);
        } else if (points.length === 1 && points[0].lat != null) {
          map.setCenter({ lat: Number(points[0].lat), lng: Number(points[0].lng) });
          map.setZoom(15);
        }

        if (onMapClick) {
          maps.event.clearListeners(map, "click");
          map.addListener("click", (e) => {
            onMapClick({ lat: e.latLng.lat(), lng: e.latLng.lng() });
          });
        }
      })
      .catch(() => {
        if (!cancelled) setFallback(true);
      });
    return () => {
      cancelled = true;
    };
  }, [mapsKey, fallback, JSON.stringify(points.map((p) => [p.id, p.lat, p.lng, p.risk?.score, p.risk?.band])), selectedId]);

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
            const pos = q.x != null && q.y != null ? { x: q.x, y: q.y } : geoToSvg(q.lat ?? 12.9716, q.lng ?? 77.5946);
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

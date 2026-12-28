import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { api } from "./api";
import {
  DEFAULT_OSM_ATTRIBUTION,
  DEFAULT_OSM_TILE_URL,
  DEFAULT_PROJECT_VIEWPORT,
  buildSafePopupNode,
  chooseInitialViewport,
  computeAllBounds,
  getCoordinateProvenance,
  isLeafletMapReady,
  normalizeCoordPair,
  reduceTileState,
  safeInvalidateMapSize,
  safeTeardownLeafletMap,
} from "./geo";
import { formatChatTime } from "./phaseEUtils";
import { getThemePreference, resolveEffectiveTheme, setThemePreference } from "./theme";

export const Toast = createContext(() => {});

/** Runs a request, shows the outcome, and blocks double submits. */
export function useAction() {
  const toast = useContext(Toast);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const clearError = () => setError("");
  const run = async (path, body, message, after, method) => {
    setBusy(true);
    setError("");
    try {
      const result = await api(path, body, method);
      if (message) toast(typeof message === "function" ? message(result) : message, "info");
      after?.(result);
      return result;
    } catch (e) {
      const msg = e?.message || "Action failed.";
      setError(msg);
      toast(msg, "error");
    } finally {
      setBusy(false);
    }
  };
  return [busy, run, error, clearError, setError];
}

export const Pill = ({ tone, children }) => <span className={`pill ${tone}`}>{children}</span>;

export function formatOrderId(id) {
  const s = String(id ?? "").trim();
  if (!s) return "WO-?";
  return /^WO-/i.test(s) ? s : `WO-${s}`;
}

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

export function Form({ onSubmit, onValidationError, children, className = "stack" }) {
  return (
    <form
      className={className}
      onInvalidCapture={(e) => {
        const el = e.target;
        if (el && typeof el.setAttribute === "function") {
          el.setAttribute("aria-invalid", "true");
        }
        onValidationError?.(el?.validationMessage || "Please check highlighted fields.");
      }}
      onInputCapture={(e) => {
        const el = e.target;
        if (el && typeof el.removeAttribute === "function" && el.validity?.valid) {
          el.removeAttribute("aria-invalid");
        }
      }}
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

export function PasswordInput({ className = "", ...props }) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="pw-wrap">
      <input
        {...props}
        className={className ? `pw-input ${className}` : "pw-input"}
        type={visible ? "text" : "password"}
      />
      <button
        type="button"
        className="pw-toggle"
        aria-label={visible ? "Hide password" : "Show password"}
        aria-pressed={visible}
        onClick={() => setVisible((v) => !v)}
      >
        <Icon name={visible ? "eyeOff" : "eye"} size={17} />
      </button>
    </div>
  );
}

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
    menu: <><line x1="3" y1="6" x2="21" y2="6" /><line x1="3" y1="12" x2="21" y2="12" /><line x1="3" y1="18" x2="21" y2="18" /></>,
    close: <><line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" /></>,
    eye: <><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" /><circle cx="12" cy="12" r="3" /></>,
    eyeOff: <><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24" /><line x1="1" y1="1" x2="23" y2="23" /></>,
    paperclip: <><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48" /></>,
    pin: <><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z" /><circle cx="12" cy="10" r="3" /></>,
    sun: <><circle cx="12" cy="12" r="5" /><line x1="12" y1="1" x2="12" y2="3" /><line x1="12" y1="21" x2="12" y2="23" /><line x1="4.22" y1="4.22" x2="5.64" y2="5.64" /><line x1="18.36" y1="18.36" x2="19.78" y2="19.78" /><line x1="1" y1="12" x2="3" y2="12" /><line x1="21" y1="12" x2="23" y2="12" /><line x1="4.22" y1="19.78" x2="5.64" y2="18.36" /><line x1="18.36" y1="5.64" x2="19.78" y2="4.22" /></>,
    moon: <><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" /></>,
    monitor: <><rect x="2" y="3" width="20" height="14" rx="2" /><line x1="8" y1="21" x2="16" y2="21" /><line x1="12" y1="17" x2="12" y2="21" /></>,
  };
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {paths[name] || paths.assets}
    </svg>
  );
}

export function ThemeControl({ compact = false }) {
  const [pref, setPref] = useState(() => getThemePreference());
  const [effective, setEffective] = useState(() => resolveEffectiveTheme(getThemePreference()));

  useEffect(() => {
    const onThemeChange = (e) => {
      setPref(e.detail?.preference || getThemePreference());
      setEffective(e.detail?.effective || resolveEffectiveTheme(getThemePreference()));
    };
    window.addEventListener("ward-theme-change", onThemeChange);
    return () => window.removeEventListener("ward-theme-change", onThemeChange);
  }, []);

  const choose = (next) => {
    const out = setThemePreference(next);
    setPref(out.preference);
    setEffective(out.effective);
  };

  const options = [
    { key: "light", label: "Light", icon: "sun" },
    { key: "dark", label: "Dark", icon: "moon" },
    { key: "system", label: "System", icon: "monitor" },
  ];

  return (
    <div className={`theme-control ${compact ? "is-compact" : ""}`}>
      {!compact && (
        <div className="row between" style={{ marginBottom: 6 }}>
          <span className="muted" style={{ fontSize: 12 }}>
            Active appearance: <b>{effective === "dark" ? "Dark" : "Light"}</b>
            {pref === "system" ? " (following system setting)" : ""}
          </span>
        </div>
      )}
      <div className="theme-segmented" role="radiogroup" aria-label="Appearance">
        {options.map((opt) => {
          const active = pref === opt.key;
          return (
            <button
              key={opt.key}
              type="button"
              role="radio"
              aria-checked={active}
              className={`theme-seg-btn ${active ? "active" : ""}`}
              onClick={() => choose(opt.key)}
            >
              <Icon name={opt.icon} size={compact ? 13 : 14} />
              <span>{opt.label}</span>
            </button>
          );
        })}
      </div>
    </div>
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

function bandColor(band) {
  if (band === "Critical" || band === "High") return "#ef4444";
  if (band === "Medium") return "#f59e0b";
  return "#22c55e";
}

function buildMarkerElement(point, isSelected, color, provenanceCode) {
  const badge = document.createElement("div");
  const isComplaint = provenanceCode === "complaint_gps" || provenanceCode === "picked_pin";
  badge.className = [
    "ward-marker",
    isComplaint ? "ward-marker-complaint" : "ward-marker-asset",
    point.isUrgent ? "is-urgent" : "",
    isSelected ? "is-selected" : "",
  ]
    .filter(Boolean)
    .join(" ");
  badge.style.backgroundColor = color;
  if (point.markerRingColor && !isSelected) {
    badge.style.boxShadow = `0 0 0 3px ${point.markerRingColor}, 0 3px 10px rgba(0, 0, 0, 0.45)`;
  }

  const label = document.createElement("span");
  label.className = "ward-marker-label";
  if (point.markerLabel != null) {
    label.textContent = String(point.markerLabel);
  } else if (point.risk?.score != null) {
    label.textContent = String(point.risk.score);
  } else {
    label.textContent = isComplaint ? "!" : "•";
  }
  badge.appendChild(label);
  return badge;
}

/**
 * Reusable interactive Leaflet + OpenStreetMap map widget.
 * Supports complaint GPS markers, synthetic asset risk markers, click-to-pin, Fit All,
 * fullscreen expansion, ResizeObserver layout adaptation, and non-blocking tile error recovery.
 */
export function LeafletMapWidget({
  points = [],
  selectedId = null,
  onSelect,
  onMapClick,
  height = 300,
  tall = false,
  mode = "assets",
  center = DEFAULT_PROJECT_VIEWPORT.center,
  zoom = DEFAULT_PROJECT_VIEWPORT.zoom,
  tileUrl = DEFAULT_OSM_TILE_URL,
  tileAttribution = DEFAULT_OSM_ATTRIBUTION,
  showScale = true,
  showFitAll = true,
  showFullscreen = true,
  provenanceNotice = "",
}) {
  const wrapRef = useRef(null);
  const hostRef = useRef(null);
  const mapRef = useRef(null);
  const tileLayerRef = useRef(null);
  const markersLayerRef = useRef(null);
  const onSelectRef = useRef(onSelect);
  const onMapClickRef = useRef(onMapClick);
  const didInitViewportRef = useRef(false);
  const lastSelectedIdRef = useRef(null);
  const fullscreenRafRef = useRef(null);

  const [expanded, setExpanded] = useState(false);
  const [tileState, setTileState] = useState({ loading: true, errors: 0, hasError: false });

  useEffect(() => {
    onSelectRef.current = onSelect;
  }, [onSelect]);

  useEffect(() => {
    onMapClickRef.current = onMapClick;
  }, [onMapClick]);

  const validPoints = useMemo(() => {
    const out = [];
    for (const raw of points || []) {
      const coords = normalizeCoordPair(raw?.lat, raw?.lng);
      if (!coords) continue;
      out.push({
        ...raw,
        lat: coords.lat,
        lng: coords.lng,
        provenance: raw.provenance || (mode === "complaints" ? "complaint_gps" : "synthetic_asset"),
      });
    }
    return out;
  }, [points, mode]);

  const viewportInfo = useMemo(
    () => chooseInitialViewport(validPoints, { center, zoom }),
    [validPoints, center[0], center[1], zoom],
  );

  // Initialize Leaflet map instance once on mount and clean up completely on unmount
  useEffect(() => {
    const hostEl = hostRef.current;
    if (!hostEl) return undefined;

    let disposed = false;
    const map = L.map(hostEl, {
      center,
      zoom,
      zoomControl: true,
      attributionControl: true,
      scrollWheelZoom: true,
    });
    mapRef.current = map;

    if (showScale) {
      L.control.scale({ metric: true, imperial: false }).addTo(map);
    }

    const tileLayer = L.tileLayer(tileUrl, {
      maxZoom: 19,
      attribution: tileAttribution,
    });
    tileLayer.on("loading", () => {
      if (!disposed && !map._wardRemoved) setTileState((s) => reduceTileState(s, "loading"));
    });
    tileLayer.on("tileload", () => {
      if (!disposed && !map._wardRemoved) setTileState((s) => reduceTileState(s, "tileload"));
    });
    tileLayer.on("load", () => {
      if (!disposed && !map._wardRemoved) setTileState((s) => reduceTileState(s, "load"));
    });
    tileLayer.on("tileerror", () => {
      if (!disposed && !map._wardRemoved) setTileState((s) => reduceTileState(s, "tileerror"));
    });
    tileLayer.addTo(map);
    tileLayerRef.current = tileLayer;

    const layerGroup = L.layerGroup().addTo(map);
    markersLayerRef.current = layerGroup;

    const handleClick = (e) => {
      if (!disposed && !map._wardRemoved && onMapClickRef.current) {
        onMapClickRef.current({ lat: e.latlng.lat, lng: e.latlng.lng });
      }
    };
    map.on("click", handleClick);

    let resizeRaf = null;
    const ro = typeof ResizeObserver !== "undefined"
      ? new ResizeObserver(() => {
          if (disposed || map._wardRemoved) return;
          if (resizeRaf) cancelAnimationFrame(resizeRaf);
          resizeRaf = requestAnimationFrame(() => {
            resizeRaf = null;
            if (!disposed) {
              safeInvalidateMapSize(mapRef.current, hostRef.current);
            }
          });
        })
      : null;
    if (ro && wrapRef.current) ro.observe(wrapRef.current);

    return () => {
      disposed = true;
      safeTeardownLeafletMap({
        map,
        tileLayer,
        markersLayer: layerGroup,
        resizeObserver: ro,
        rafIds: [resizeRaf, fullscreenRafRef.current],
      });
      resizeRaf = null;
      fullscreenRafRef.current = null;
      mapRef.current = null;
      tileLayerRef.current = null;
      markersLayerRef.current = null;
      didInitViewportRef.current = false;
    };
  }, [tileUrl, tileAttribution]);

  // Synchronize markers efficiently without rebuilding the map on polls
  useEffect(() => {
    const map = mapRef.current;
    const group = markersLayerRef.current;
    if (!isLeafletMapReady(map, hostRef.current) || !group) return;

    group.clearLayers();
    let selectedEntry = null;

    validPoints.forEach((p) => {
      const isSelected = selectedId != null && selectedId === p.id;
      const color = p.markerColor || bandColor(p.risk?.band);
      const prov = getCoordinateProvenance(p, mode === "complaints" ? "complaint_gps" : "synthetic_asset");
      const size = isSelected ? 36 : p.isUrgent ? 32 : 28;
      const iconEl = buildMarkerElement(p, isSelected, color, prov.code);
      const icon = L.divIcon({
        html: iconEl,
        className: "ward-div-icon-wrap",
        iconSize: [size, size],
        iconAnchor: [size / 2, size / 2],
        popupAnchor: [0, -(size / 2 + 2)],
      });

      const marker = L.marker([p.lat, p.lng], {
        icon,
        zIndexOffset: isSelected ? 1000 : p.isUrgent ? 500 : 100,
        title: `${p.name || p.id} (${prov.label})`,
      });

      const popupNode = buildSafePopupNode(p);
      if (popupNode) {
        marker.bindPopup(popupNode, { maxWidth: 270, autoPan: true });
      }

      marker.on("click", (e) => {
        L.DomEvent.stopPropagation(e);
        onSelectRef.current?.(p);
      });

      marker.addTo(group);
      if (isSelected) {
        selectedEntry = { marker, point: p };
      }
    });

    const selectionChanged = selectedId !== lastSelectedIdRef.current;
    lastSelectedIdRef.current = selectedId;

    if (selectedEntry && (selectionChanged || !didInitViewportRef.current)) {
      const curCenter = map.getCenter();
      const jumpDist = Math.hypot(curCenter.lat - selectedEntry.point.lat, curCenter.lng - selectedEntry.point.lng);
      const targetZoom = Math.max(map.getZoom() || 14, 16);
      if (jumpDist > 0.5) {
        map.setView([selectedEntry.point.lat, selectedEntry.point.lng], targetZoom, { animate: false });
      } else {
        map.flyTo([selectedEntry.point.lat, selectedEntry.point.lng], targetZoom, { duration: 0.35 });
      }
      selectedEntry.marker.openPopup();
      didInitViewportRef.current = true;
    } else if (!didInitViewportRef.current && validPoints.length > 0) {
      if (viewportInfo.mode === "single") {
        map.setView(viewportInfo.center, viewportInfo.zoom, { animate: false });
      } else if (viewportInfo.bounds) {
        map.fitBounds(viewportInfo.bounds, { padding: [44, 44], maxZoom: 16 });
      }
      didInitViewportRef.current = true;
    }
  }, [validPoints, selectedId, mode, viewportInfo]);

  // Allow Reset / Fit All / Fullscreen / Retry actions cleanly
  const fitAll = () => {
    const map = mapRef.current;
    if (!isLeafletMapReady(map, hostRef.current)) return;
    const allBounds = computeAllBounds(validPoints);
    if (!allBounds) {
      map.setView(center, zoom);
      return;
    }
    if (validPoints.length === 1) {
      map.setView([validPoints[0].lat, validPoints[0].lng], 15);
    } else {
      map.fitBounds(allBounds, { padding: [44, 44], maxZoom: 16 });
    }
  };

  const resetView = () => {
    const map = mapRef.current;
    if (!isLeafletMapReady(map, hostRef.current)) return;
    if (viewportInfo.mode === "bounds" && viewportInfo.bounds) {
      map.fitBounds(viewportInfo.bounds, { padding: [44, 44], maxZoom: 16 });
    } else {
      map.setView(viewportInfo.center, viewportInfo.zoom);
    }
  };

  const toggleFullscreen = () => {
    setExpanded((prev) => {
      const next = !prev;
      if (fullscreenRafRef.current) cancelAnimationFrame(fullscreenRafRef.current);
      fullscreenRafRef.current = requestAnimationFrame(() => {
        fullscreenRafRef.current = null;
        safeInvalidateMapSize(mapRef.current, hostRef.current);
      });
      return next;
    });
  };

  const retryTiles = () => {
    setTileState((s) => reduceTileState(s, "retry"));
    tileLayerRef.current?.redraw();
  };

  const effectiveHeight = expanded ? "100%" : height;

  return (
    <div
      ref={wrapRef}
      className={`leaflet-wrap gmap-box ${tall ? "tall" : ""} ${expanded ? "leaflet-expanded" : ""} ${onMapClick ? "is-clickable" : ""}`}
      style={expanded ? undefined : { height: effectiveHeight }}
    >
      <div
        ref={hostRef}
        className="leaflet-canvas"
        style={{ width: "100%", height: "100%" }}
        aria-label="Interactive OpenStreetMap geographic map"
      />

      <div className="leaflet-toolbar">
        {showFitAll && validPoints.length > 0 && (
          <>
            <button type="button" className="btn-sm map-ctrl-btn" onClick={fitAll} title="Fit all plotted markers">
              Fit All ({validPoints.length})
            </button>
            {viewportInfo.hasRegionalSplit && (
              <button type="button" className="btn-sm map-ctrl-btn" onClick={resetView} title="Focus primary cluster">
                Primary Cluster
              </button>
            )}
          </>
        )}
        {showFullscreen && (
          <button
            type="button"
            className="btn-sm map-ctrl-btn"
            onClick={toggleFullscreen}
            title={expanded ? "Exit expanded map" : "Expand map"}
          >
            {expanded ? "Exit Fullscreen" : "Fullscreen"}
          </button>
        )}
      </div>

      {tileState.hasError && (
        <div className="tile-error-banner" role="alert">
          <span>
            OpenStreetMap tiles failed to load ({tileState.errors}). Markers and details remain available.
          </span>
          <button type="button" className="btn-sm primary" onClick={retryTiles}>
            Retry Tiles
          </button>
        </div>
      )}

      {!tileState.hasError && (viewportInfo.hasRegionalSplit || provenanceNotice) && (
        <div className="map-note">
          {viewportInfo.hasRegionalSplit
            ? "Multi-region GPS spread detected — focused on primary cluster. Select any item or click Fit All."
            : provenanceNotice}
        </div>
      )}
    </div>
  );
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
    intro: (u) => `Hi ${u.name}! I can guide you step-by-step through complaints, inspections, work orders, progress updates, and verifications.`,
    chips: ["File a Complaint", "Record Inspection", "Create Work Order", "Update Work Progress", "Verify Work Order", "High-Risk Assets"],
    placeholder: "Type a message or pick an action...",
    welcomeOptions: [
      { label: "File a Complaint", kind: "wizard_complaint" },
      { label: "Record Inspection", kind: "wizard_inspect" },
      { label: "Create Work Order", kind: "wizard_create_order" },
      { label: "Update Work Progress", kind: "wizard_progress" },
      { label: "Verify Work Order", kind: "wizard_verify" },
      { label: "High-Risk Assets", kind: "ask", query: "Which assets are high risk or overdue right now?" },
    ],
  },
  technician: {
    title: "WardSense Crew AI",
    intro: (u) => `Hi ${u.name}! Manage your ${u.team || "team"} work orders step-by-step: log progress, submit proof, or file a complaint.`,
    chips: ["Update Work Progress", "Complete Work Order", "File a Complaint", "My Pending Jobs"],
    placeholder: "Type a message or pick a task...",
    welcomeOptions: [
      { label: "Update Work Progress", kind: "wizard_progress" },
      { label: "Complete Work Order", kind: "wizard_complete" },
      { label: "File a Complaint", kind: "wizard_complaint" },
      { label: "My Pending Jobs", kind: "ask", query: "List my pending work orders and due dates." },
    ],
  },
  admin: {
    title: "WardSense AI Assistant",
    intro: (u) => `Hi ${u.name}! Run all operations from one assistant: complaints, inspections, work orders, assets, teams, and planning.`,
    chips: ["File a Complaint", "Record Inspection", "Create Work Order", "Update Work Progress", "Verify Work Order", "Assign Team", "Register Asset", "Update Team Capacity", "Run Planning Cycle"],
    placeholder: "Type a question or pick a guided workflow...",
    welcomeOptions: [
      { label: "File a Complaint", kind: "wizard_complaint" },
      { label: "Record Inspection", kind: "wizard_inspect" },
      { label: "Create Work Order", kind: "wizard_create_order" },
      { label: "Update Work Progress", kind: "wizard_progress" },
      { label: "Verify Work Order", kind: "wizard_verify" },
      { label: "Assign Team", kind: "wizard_assign" },
      { label: "Register Asset", kind: "wizard_register_asset" },
      { label: "Update Team Capacity", kind: "wizard_team_cap" },
      {
        label: "Run Planning Cycle",
        kind: "confirm_action",
        title: "Confirm Planning Cycle",
        prompt: "Run an autonomous maintenance planning cycle across high-risk assets now?",
        tool: "run_planning_cycle",
        args: {},
        labelText: "Run Planning Cycle",
      },
    ],
  },
};
ROLE_CHAT_META.super_admin = {
  ...ROLE_CHAT_META.admin,
  title: "WardSense Super Admin AI",
  intro: (u) => `Hi ${u.name}! Full governance assistant: work orders, assets, teams, analytics, planning, and Risk Policy threshold management.`,
  chips: [...ROLE_CHAT_META.admin.chips, "Manage Risk Policy"],
  welcomeOptions: [
    ...ROLE_CHAT_META.admin.welcomeOptions,
    { label: "Manage Risk Policy", kind: "wizard_policy" },
  ],
};

const DEPARTMENTS = [
  { label: "Electrical (Streetlight / CCTV)", types: ["Streetlight", "CCTV camera"] },
  { label: "Water & Drainage (Pump / Drain)", types: ["Water pump", "Drain"] },
  { label: "Roads & Parks", types: ["Road segment", "Park equipment"] },
  { label: "Sanitation & Fire Safety", types: ["Public toilet", "Fire extinguisher"] },
];

function nowLabel() {
  return formatChatTime(new Date());
}

/** Docked right-hand AI Assistant chatbot panel with step-by-step guided workflows for all roles. */
export function AssistantPanel({ user, ai, open, onClose, onOpen, isOverlay = false }) {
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
  const closeBtnRef = useRef(null);
  const panelRef = useRef(null);
  const pendingPromptRef = useRef(null);
  const wizardActiveRef = useRef(false);
  wizardActiveRef.current = Boolean(wizard);

  useEffect(() => {
    let cancelled = false;
    setMessages(makeWelcome());
    setWizard(null);
    setInput("");
    setPhoto(null);
    setGps(null);
    api("agent/history")
      .then((hist) => {
        if (cancelled || !Array.isArray(hist) || !hist.length) return;
        const restored = hist.map((h) => ({
          role: h.role === "user" ? "user" : "ai",
          text: h.text || "",
          actions: Array.isArray(h.actions) ? h.actions : [],
          time: formatChatTime(h.time),
        }));
        setMessages((prev) => (wizardActiveRef.current ? [...restored, ...prev] : [...restored, ...makeWelcome()]));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [user.id, user.role]);

  useEffect(() => {
    if (!open) return;
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, busy, open]);

  useEffect(() => {
    const onPrompt = (e) => {
      const detail = e.detail || {};
      if (!detail.startWizard && !detail.text) return;
      onOpen?.();
      if (detail.startWizard === "complaint") {
        pendingPromptRef.current = { startWizard: "complaint" };
        startComplaintWizard();
      } else if (detail.text) {
        pendingPromptRef.current = { text: detail.text };
        setInput(detail.text);
      }
      setTimeout(() => inputRef.current?.focus(), 60);
    };
    window.addEventListener("ward-chat-prompt", onPrompt);
    return () => window.removeEventListener("ward-chat-prompt", onPrompt);
  });

  useEffect(() => {
    if (!open) return;
    const queued = pendingPromptRef.current;
    pendingPromptRef.current = null;
    if (queued?.text) {
      setInput(queued.text);
    }
    const focusTimer = setTimeout(() => {
      if (inputRef.current) {
        inputRef.current.focus();
      } else {
        closeBtnRef.current?.focus();
      }
      endRef.current?.scrollIntoView({ behavior: "smooth" });
    }, 40);
    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose?.();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      clearTimeout(focusTimer);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [open, onClose]);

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
        bullets: orders.map((o) => `${formatOrderId(o.id)} · ${o.asset_name} (${o.team || "Inspection"})`),
        options: [
          ...orders.map((o) => ({ label: `${formatOrderId(o.id)} · ${o.asset_name}`, kind: "verify_order", order: o })),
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
      const orders = (await api("orders")).filter((o) => o.status === "assigned" || o.status === "in_progress");
      if (!orders.length) {
        pushAi({ text: "You have no pending assigned work orders right now.", options: meta.welcomeOptions.slice(0, 2) });
        return;
      }
      setWizard({ flow: "complete", step: "order" });
      pushAi({
        intro: "I will guide you through marking a work order done step-by-step.",
        stepTitle: "Step 1 of 3: Select Assigned Work Order",
        prompt: "Which work order did you finish?",
        bullets: orders.map((o) => `${formatOrderId(o.id)} · ${o.asset_name} (due ${o.due_on})`),
        options: [
          ...orders.map((o) => ({ label: `${formatOrderId(o.id)} · ${o.asset_name}`, kind: "complete_order", order: o })),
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
      const [orders, teams] = await Promise.all([api("orders"), api("work-order-teams")]);
      const open = orders.filter((o) => o.status === "queued" || o.status === "assigned" || o.status === "in_progress");
      if (!open.length) {
        pushAi({ text: "No queued or assignable work orders found.", options: meta.welcomeOptions.slice(0, 2) });
        return;
      }
      setWizard({ flow: "assign", step: "order", teams: teams || [] });
      pushAi({
        intro: "Let's assign a maintenance crew step-by-step.",
        stepTitle: "Step 1 of 2: Select Work Order",
        prompt: "Which work order do you want to assign?",
        bullets: open.slice(0, 8).map((o) => `${formatOrderId(o.id)} · ${o.asset_name} (${o.team || "unassigned"})`),
        options: [
          ...open.slice(0, 8).map((o) => ({ label: `${formatOrderId(o.id)} · ${o.asset_name}`, kind: "assign_order", order: o, teams: teams || [] })),
          { label: "Cancel", kind: "cancel" },
        ],
      });
    } catch (e) {
      pushAi({ text: `Could not load orders: ${e.message}` });
    } finally {
      setBusy(false);
    }
  };

  const startProgressWizard = async () => {
    setBusy(true);
    try {
      const orders = (await api("orders")).filter((o) =>
        user.role === "technician"
          ? o.status === "assigned" || o.status === "in_progress"
          : ["queued", "assigned", "in_progress"].includes(o.status)
      );
      if (!orders.length) {
        pushAi({ text: "No open work orders are currently available for progress updates.", options: meta.welcomeOptions.slice(0, 3) });
        return;
      }
      setWizard({ flow: "progress", step: "order" });
      pushAi({
        intro: "Log an interim maintenance progress update on a work order.",
        stepTitle: "Step 1 of 2: Select Work Order",
        prompt: "Which work order do you want to update?",
        bullets: orders.slice(0, 8).map((o) => `${formatOrderId(o.id)} · ${o.asset_name} (${o.status})`),
        options: [
          ...orders.slice(0, 8).map((o) => ({ label: `${formatOrderId(o.id)} · ${o.asset_name}`, kind: "progress_order", order: o })),
          { label: "Cancel", kind: "cancel" },
        ],
      });
    } catch (e) {
      pushAi({ text: `Could not load orders: ${e.message}` });
    } finally {
      setBusy(false);
    }
  };

  const startRegisterAssetWizard = () => {
    const types = DEPARTMENTS.flatMap((d) => d.types);
    setWizard({ flow: "register_asset", step: "type" });
    pushAi({
      intro: "Register a new ward infrastructure asset step-by-step.",
      stepTitle: "Step 1 of 3: Select Asset Type",
      prompt: "What type of infrastructure asset would you like to register?",
      options: [
        ...types.map((t) => ({ label: t, kind: "reg_asset_type", assetType: t })),
        { label: "Cancel", kind: "cancel" },
      ],
    });
  };

  const startTeamCapWizard = async () => {
    setBusy(true);
    try {
      const teams = await api("work-order-teams");
      if (!Array.isArray(teams) || !teams.length) {
        pushAi({ text: "No maintenance teams configured.", options: meta.welcomeOptions.slice(0, 3) });
        return;
      }
      setWizard({ flow: "team_cap", step: "team" });
      pushAi({
        intro: "Update a maintenance team's active capacity limit (requires confirmation).",
        stepTitle: "Step 1 of 3: Select Maintenance Team",
        prompt: "Which team's capacity do you want to update?",
        bullets: teams.map((t) => `${t.name}: current ${t.load}/${t.capacity}`),
        options: [
          ...teams.map((t) => ({ label: `${t.name} (cap ${t.capacity})`, kind: "team_cap_pick", team: t })),
          { label: "Cancel", kind: "cancel" },
        ],
      });
    } catch (e) {
      pushAi({ text: `Could not load teams: ${e.message}` });
    } finally {
      setBusy(false);
    }
  };

  const startPolicyWizard = async () => {
    setBusy(true);
    try {
      const pol = await api("admin/risk-policy");
      setWizard({ flow: "policy", step: "threshold", current: pol });
      pushAi({
        intro: `Active Risk Policy ${pol.policy_id} v${pol.version}: threshold is ${pol.complaint_criticality_threshold}/100.`,
        stepTitle: "Step 1 of 2: Choose New Criticality Threshold (1–100)",
        prompt: "Pick a preset threshold below or type any integer 1–100:",
        options: [40, 50, 60, 75, 85]
          .filter((n) => n !== pol.complaint_criticality_threshold)
          .map((n) => ({ label: `Set threshold to ${n}/100`, kind: "policy_pick", threshold: n, current: pol }))
          .concat([{ label: "Cancel", kind: "cancel" }]),
      });
      setTimeout(() => inputRef.current?.focus(), 60);
    } catch (e) {
      pushAi({ text: `Could not load Risk Policy: ${e.message}` });
    } finally {
      setBusy(false);
    }
  };

  const startCreateOrderWizard = async () => {
    setBusy(true);
    try {
      const places = await api("places");
      if (!Array.isArray(places) || !places.length) {
        pushAi({ text: "No assets available for work order creation.", options: meta.welcomeOptions.slice(0, 3) });
        return;
      }
      setWizard({ flow: "create_order", step: "asset" });
      pushAi({
        intro: "Create or tighten an asset work order step-by-step via the deterministic planner.",
        stepTitle: "Step 1 of 3: Select Target Asset",
        prompt: "Which infrastructure asset needs a work order?",
        bullets: places.slice(0, 8).map((a) => `${a.id} · ${a.name} (${a.place})`),
        options: [
          ...places.slice(0, 10).map((a) => ({ label: `${a.id} · ${a.name}`, kind: "create_wo_asset", asset: a })),
          { label: "Cancel", kind: "cancel" },
        ],
      });
    } catch (e) {
      pushAi({ text: `Could not load assets: ${e.message}` });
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
    if (opt.kind === "wizard_create_order") { pushUser("Create Work Order"); return startCreateOrderWizard(); }
    if (opt.kind === "wizard_verify") { pushUser("Verify Work Order"); return startVerifyWizard(); }
    if (opt.kind === "wizard_complete") { pushUser("Complete Work Order"); return startCompleteWizard(); }
    if (opt.kind === "wizard_assign") { pushUser("Assign Team"); return startAssignWizard(); }
    if (opt.kind === "wizard_progress") { pushUser("Update Work Progress"); return startProgressWizard(); }
    if (opt.kind === "wizard_register_asset") { pushUser("Register Asset"); return startRegisterAssetWizard(); }
    if (opt.kind === "wizard_team_cap") { pushUser("Update Team Capacity"); return startTeamCapWizard(); }
    if (opt.kind === "wizard_policy") { pushUser("Manage Risk Policy"); return startPolicyWizard(); }
    if (opt.kind === "ask") return send(opt.query);
    if (opt.kind === "confirm_action") {
      pushUser(opt.labelText || opt.label);
      pushAi({
        stepTitle: opt.title || "Confirm Action",
        prompt: opt.prompt || `Confirm executing "${opt.labelText || opt.label}"?`,
        options: [
          { label: `Confirm: ${opt.labelText || opt.label}`, kind: "action", tool: opt.tool, args: opt.args, labelText: opt.labelText || opt.label },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }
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
      pushUser(`${formatOrderId(opt.order.id)} · ${opt.order.asset_name}`);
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
      setWizard({ flow: "verify", step: "confirm", order: opt.order });
      pushAi({
        stepTitle: "Confirm Verification Decision",
        prompt: `Confirm "${opt.label}" on ${formatOrderId(opt.order.id)} (${opt.order.asset_name})?`,
        options: [
          {
            label: `Confirm: ${opt.label}`,
            kind: "action",
            tool: "verify_work_order",
            args: {
              order_id: opt.order.id,
              approved: opt.approved,
              replaced: opt.replaced,
              comment: opt.approved ? "Verified via chatbot" : "Reopened via chatbot",
            },
            labelText: opt.label,
          },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }

    // Progress update transitions
    if (opt.kind === "progress_order") {
      pushUser(`${formatOrderId(opt.order.id)} · ${opt.order.asset_name}`);
      setWizard({ flow: "progress", step: "note", order: opt.order });
      pushAi({
        stepTitle: "Step 2 of 2: Progress Update Note",
        prompt: `Type the progress note for ${formatOrderId(opt.order.id)} or choose a quick update:`,
        options: [
          { label: "Crew arrived on site", kind: "progress_submit", order: opt.order, note: "Crew arrived on site; diagnosis started." },
          { label: "Parts sourced, repair underway", kind: "progress_submit", order: opt.order, note: "Replacement parts sourced; active repair underway." },
          { label: "Testing completed, awaiting proof photo", kind: "progress_submit", order: opt.order, note: "Functional test passed; preparing final proof photo." },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      setTimeout(() => inputRef.current?.focus(), 60);
      return;
    }
    if (opt.kind === "progress_submit") {
      pushUser(opt.note);
      return runServerAction(opt.note, "update_work_order_progress", { order_id: opt.order.id, note: opt.note }, null, null);
    }

    // Register asset transitions
    if (opt.kind === "reg_asset_type") {
      pushUser(opt.assetType);
      setWizard({ flow: "register_asset", step: "crit", assetType: opt.assetType });
      pushAi({
        stepTitle: "Step 2 of 3: Criticality Level (1–5)",
        prompt: `Choose criticality rating for this ${opt.assetType}:`,
        options: [2, 3, 4, 5]
          .map((c) => ({ label: `Criticality ${c}/5`, kind: "reg_asset_crit", assetType: opt.assetType, criticality: c }))
          .concat([{ label: "Cancel", kind: "cancel" }]),
      });
      return;
    }
    if (opt.kind === "reg_asset_crit") {
      pushUser(`Criticality ${opt.criticality}/5`);
      setWizard({ flow: "register_asset", step: "details", assetType: opt.assetType, criticality: opt.criticality });
      pushAi({
        stepTitle: "Step 3 of 3: Asset Name & Location",
        prompt: `Type "Name | Place" (e.g., "Pump North 4 | Ward 12 Market") in the box below to review and create.`,
        options: [{ label: "Cancel", kind: "cancel" }],
      });
      setTimeout(() => inputRef.current?.focus(), 60);
      return;
    }

    // Update team capacity transitions
    if (opt.kind === "team_cap_pick") {
      pushUser(opt.team.name);
      setWizard({ flow: "team_cap", step: "value", team: opt.team });
      pushAi({
        stepTitle: "Step 2 of 3: Choose New Capacity (1–50)",
        prompt: `${opt.team.name} currently has capacity ${opt.team.capacity}. Pick a new capacity or type a number:`,
        options: [2, 3, 5, 8, 10]
          .filter((c) => c !== opt.team.capacity)
          .map((c) => ({ label: `Set capacity to ${c}`, kind: "team_cap_confirm", team: opt.team, capacity: c }))
          .concat([{ label: "Cancel", kind: "cancel" }]),
      });
      setTimeout(() => inputRef.current?.focus(), 60);
      return;
    }
    if (opt.kind === "team_cap_confirm") {
      pushUser(`Capacity ${opt.capacity}`);
      setWizard({ flow: "team_cap", step: "confirm", team: opt.team, capacity: opt.capacity });
      pushAi({
        stepTitle: "Step 3 of 3: Confirm Team Capacity Change",
        prompt: `Change "${opt.team.name}" active capacity from ${opt.team.capacity} to ${opt.capacity}?`,
        options: [
          {
            label: `Confirm: Set ${opt.team.name} to ${opt.capacity}`,
            kind: "action",
            tool: "update_team_capacity",
            args: { team_name: opt.team.name, capacity: opt.capacity, confirm: true },
            labelText: `Update ${opt.team.name} capacity`,
          },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }

    // Super Admin Risk Policy wizard transitions
    if (opt.kind === "create_wo_asset") {
      pushUser(`${opt.asset.id} · ${opt.asset.name}`);
      setWizard({ flow: "create_order", step: "kind", asset: opt.asset });
      pushAi({
        stepTitle: "Step 2 of 3: Work Order Type & Priority",
        prompt: `Select the maintenance intervention kind for ${opt.asset.id}:`,
        options: [
          { label: "Corrective repair (due 3d)", kind: "create_wo_kind", asset: opt.asset, woKind: "Corrective repair", days: 3 },
          { label: "Preventive maintenance (due 7d)", kind: "create_wo_kind", asset: opt.asset, woKind: "Preventive maintenance", days: 7 },
          { label: "Preventive inspection (due 14d)", kind: "create_wo_kind", asset: opt.asset, woKind: "Preventive inspection", days: 14 },
          { label: "Replacement (due 5d)", kind: "create_wo_kind", asset: opt.asset, woKind: "Replacement", days: 5 },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }
    if (opt.kind === "create_wo_kind") {
      pushUser(`${opt.woKind} (${opt.days}d)`);
      setWizard({ flow: "create_order", step: "reason", asset: opt.asset, woKind: opt.woKind, days: opt.days });
      pushAi({
        stepTitle: "Step 3 of 3: Justification & Confirm",
        prompt: `Type a justification reason for ${opt.asset.id} or choose a quick option:`,
        options: [
          {
            label: `Confirm: ${opt.woKind} on ${opt.asset.id}`,
            kind: "action",
            tool: "create_or_update_work_order",
            args: {
              asset_id: opt.asset.id,
              kind: opt.woKind,
              days: opt.days,
              reason: `${opt.woKind} requested via unified assistant`,
            },
            labelText: `Create ${opt.woKind} on ${opt.asset.id}`,
          },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      setTimeout(() => inputRef.current?.focus(), 60);
      return;
    }

    if (opt.kind === "policy_pick") {
      pushUser(`${opt.threshold}/100`);
      setWizard({ flow: "policy", step: "confirm", current: opt.current, threshold: opt.threshold });
      pushAi({
        stepTitle: "Step 2 of 2: Confirm Risk Policy Change",
        prompt: `Update ${opt.current.policy_id} (v${opt.current.version}) complaint criticality threshold from ${opt.current.complaint_criticality_threshold}/100 to ${opt.threshold}/100?`,
        options: [
          {
            label: `Confirm: Update Threshold to ${opt.threshold}/100`,
            kind: "action",
            tool: "update_risk_policy",
            args: {
              complaint_criticality_threshold: opt.threshold,
              reason: `Updated threshold to ${opt.threshold} via unified assistant`,
              confirm: true,
            },
            labelText: `Update Risk Policy to ${opt.threshold}/100`,
          },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
    }

    // Technician complete work order transitions
    if (opt.kind === "complete_order") {
      pushUser(`${formatOrderId(opt.order.id)} · ${opt.order.asset_name}`);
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
      pushUser(`${formatOrderId(opt.order.id)} · ${opt.order.asset_name}`);
      setWizard({ flow: "assign", step: "team", order: opt.order });
      pushAi({
        stepTitle: "Step 2 of 2: Choose Maintenance Team",
        prompt: `Assign ${formatOrderId(opt.order.id)} (${opt.order.asset_name}) to which team?`,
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
      setWizard({ flow: "assign", step: "confirm", order: opt.order });
      pushAi({
        stepTitle: "Confirm Team Assignment",
        prompt: `Assign ${formatOrderId(opt.order.id)} (${opt.order.asset_name}) to "${opt.team}"?`,
        options: [
          {
            label: `Confirm: Assign ${opt.team}`,
            kind: "action",
            tool: "assign_team",
            args: { order_id: opt.order.id, team: opt.team },
            labelText: `Assign ${opt.team}`,
          },
          { label: "Cancel", kind: "cancel" },
        ],
      });
      return;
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
    if (preset === "Create Work Order") return handleOption({ kind: "wizard_create_order" });
    if (preset === "Verify Work Order") return handleOption({ kind: "wizard_verify" });
    if (preset === "Complete Work Order") return handleOption({ kind: "wizard_complete" });
    if (preset === "Assign Team") return handleOption({ kind: "wizard_assign" });
    if (preset === "Update Work Progress") return handleOption({ kind: "wizard_progress" });
    if (preset === "Register Asset") return handleOption({ kind: "wizard_register_asset" });
    if (preset === "Update Team Capacity") return handleOption({ kind: "wizard_team_cap" });
    if (preset === "Manage Risk Policy") return handleOption({ kind: "wizard_policy" });
    if (preset === "Run Planning Cycle") {
      return handleOption({
        kind: "confirm_action",
        title: "Confirm Planning Cycle",
        prompt: "Run an autonomous maintenance planning cycle across high-risk assets now?",
        tool: "run_planning_cycle",
        args: {},
        labelText: "Run Planning Cycle",
      });
    }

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
    if (!preset && wizard?.flow === "progress" && wizard.step === "note") {
      return handleOption({ kind: "progress_submit", order: wizard.order, note: text });
    }
    if (!preset && wizard?.flow === "create_order" && wizard.step === "reason") {
      pushUser(text);
      return handleOption({
        kind: "confirm_action",
        title: "Confirm Work Order Creation",
        prompt: `Create ${wizard.woKind} on ${wizard.asset.id} (due ${wizard.days}d): "${text}"?`,
        tool: "create_or_update_work_order",
        args: { asset_id: wizard.asset.id, kind: wizard.woKind, days: wizard.days, reason: text },
        labelText: `Create ${wizard.woKind} on ${wizard.asset.id}`,
      });
    }
    if (!preset && wizard?.flow === "register_asset" && wizard.step === "details") {
      const [rawName, rawPlace] = text.split("|").map((s) => s.trim());
      if (!rawName || !rawPlace) {
        pushAi({ text: `Please enter "Name | Place" (for example: North Lamp 9 | Station Road).` });
        return;
      }
      pushUser(text);
      return handleOption({
        kind: "confirm_action",
        title: "Confirm Asset Registration",
        prompt: `Register ${wizard.assetType} "${rawName}" at "${rawPlace}" (criticality ${wizard.criticality}/5)?`,
        tool: "register_asset",
        args: { type: wizard.assetType, name: rawName, place: rawPlace, criticality: wizard.criticality, exposed: false },
        labelText: `Register ${rawName}`,
      });
    }
    if (!preset && wizard?.flow === "team_cap" && wizard.step === "value") {
      const num = parseInt(text, 10);
      if (Number.isNaN(num) || num < 1 || num > 50) {
        pushAi({ text: "Please enter a valid capacity integer between 1 and 50." });
        return;
      }
      return handleOption({ kind: "team_cap_confirm", team: wizard.team, capacity: num });
    }
    if (!preset && wizard?.flow === "policy" && wizard.step === "threshold") {
      const num = parseInt(text, 10);
      if (Number.isNaN(num) || num < 1 || num > 100) {
        pushAi({ text: "Please enter a valid threshold integer between 1 and 100." });
        return;
      }
      return handleOption({ kind: "policy_pick", threshold: num, current: wizard.current });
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

  if (!open) return null;

  return (
    <>
      {isOverlay && (
        <div
          className="assistant-backdrop"
          aria-hidden="true"
          onClick={onClose}
        />
      )}
      <aside
        ref={panelRef}
        className={`assistant-dock ${isOverlay ? "is-overlay" : ""}`}
        aria-label="WardSense AI Assistant"
        role={isOverlay ? "dialog" : undefined}
        aria-modal={isOverlay ? "true" : undefined}
      >
        <div className="assistant-head">
          <div className="row" style={{ gap: 10, flexWrap: "nowrap", minWidth: 0 }}>
            <div className="assistant-avatar"><Icon name="ai" size={18} /></div>
            <div style={{ minWidth: 0 }}>
              <div className="assistant-title">{meta.title}</div>
              <div className="assistant-status">
                <span className={`status-dot ${ai ? "live" : "rule"}`} />
                <span>{ai ? "Gemini AI Live" : "Rule Assistant"}</span>
              </div>
            </div>
          </div>
          <div className="row" style={{ gap: 4, flexWrap: "nowrap" }}>
            <button
              type="button"
              className="icon-btn-sm"
              title="Clear conversation"
              aria-label="Clear conversation"
              onClick={() => {
                setWizard(null);
                setMessages(makeWelcome());
                api("agent/history", null, "DELETE").catch(() => {});
              }}
            >
              <Icon name="trash" size={15} />
            </button>
            <button
              ref={closeBtnRef}
              type="button"
              className="icon-btn-sm"
              title="Collapse assistant"
              aria-label="Collapse assistant"
              onClick={onClose}
            >
              <Icon name={isOverlay ? "close" : "chevronRight"} size={16} />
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
              {m.time && <span className="assistant-time">{m.time}</span>}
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
            aria-label="Select photo attachment"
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
            aria-label="Message AI Assistant"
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
    </>
  );
}

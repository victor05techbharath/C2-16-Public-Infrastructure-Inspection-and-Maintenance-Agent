/** Shared geographic coordinate validation, provenance metadata, and Leaflet helpers. */

export const DEFAULT_OSM_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
export const DEFAULT_OSM_ATTRIBUTION = "© OpenStreetMap contributors";
export const OSM_TILE_POLICY_NOTE =
  "Community OpenStreetMap tiles are best-effort for demo/PoC use and do not carry a production SLA.";

/** Default project viewport derived from ward/service.py to_geo() ward grid bounds (Bengaluru). */
export const DEFAULT_PROJECT_VIEWPORT = {
  center: [12.9716, 77.5946],
  zoom: 14,
};

const COMPACT_SPAN_DEGREES = 0.25;

/**
 * Validates one coordinate value strictly without rounding.
 * Rejects null, undefined, booleans, objects, empty/whitespace strings, NaN/Infinity, and out-of-range values.
 */
export function parseValidCoord(value, maxAbs) {
  if (value === null || value === undefined || typeof value === "boolean" || typeof value === "object") {
    return null;
  }
  const str = typeof value === "string" ? value.trim() : String(value);
  if (str === "") return null;
  const num = Number(str);
  if (!Number.isFinite(num) || num < -maxAbs || num > maxAbs) {
    return null;
  }
  return num;
}

/**
 * Validates a (lat, lng) coordinate pair strictly.
 * Rejects missing values, non-finite values, out-of-range coordinates, and the (0, 0) missing-GPS sentinel.
 */
export function isValidCoordPair(lat, lng) {
  const nLat = parseValidCoord(lat, 90);
  const nLng = parseValidCoord(lng, 180);
  if (nLat === null || nLng === null) return false;
  if (nLat === 0 && nLng === 0) return false;
  return true;
}

/**
 * Returns exact numeric { lat, lng } for a valid pair, or null without fabricating/rounding values.
 */
export function normalizeCoordPair(lat, lng) {
  if (!isValidCoordPair(lat, lng)) return null;
  return { lat: Number(lat), lng: Number(lng) };
}

export const PROVENANCE_META = {
  complaint_gps: {
    code: "complaint_gps",
    label: "Complaint GPS",
    detail: "Citizen/reporter-provided GPS coordinates",
    isSynthetic: false,
  },
  picked_pin: {
    code: "picked_pin",
    label: "Map Pin (GPS)",
    detail: "Coordinates selected directly on the map",
    isSynthetic: false,
  },
  synthetic_asset: {
    code: "synthetic_asset",
    label: "Synthetic Demo Position",
    detail: "Illustrative asset coordinate projected from abstract ward layout (map_x/map_y)",
    isSynthetic: true,
  },
  inherited_asset: {
    code: "inherited_asset",
    label: "Synthetic Asset Position (Inherited)",
    detail: "Illustrative position inherited from parent asset ward layout",
    isSynthetic: true,
  },
};

/**
 * Resolves explicit coordinate provenance metadata for markers and popups.
 */
export function getCoordinateProvenance(point = {}, defaultKind = "synthetic_asset") {
  const kind = point.provenance || defaultKind;
  return PROVENANCE_META[kind] || PROVENANCE_META.synthetic_asset;
}

/**
 * Computes an intelligent viewport from valid points without collapsing into a multi-city overview
 * when outliers across distant regions (e.g., Bengaluru and Visakhapatnam) coexist.
 */
export function chooseInitialViewport(validPoints, fallback = DEFAULT_PROJECT_VIEWPORT) {
  if (!Array.isArray(validPoints) || validPoints.length === 0) {
    return {
      mode: "default",
      center: [...fallback.center],
      zoom: fallback.zoom,
      hasRegionalSplit: false,
      bounds: null,
    };
  }

  if (validPoints.length === 1) {
    return {
      mode: "single",
      center: [validPoints[0].lat, validPoints[0].lng],
      zoom: 15,
      hasRegionalSplit: false,
      bounds: [[validPoints[0].lat, validPoints[0].lng], [validPoints[0].lat, validPoints[0].lng]],
    };
  }

  const lats = validPoints.map((p) => p.lat);
  const lngs = validPoints.map((p) => p.lng);
  const minLat = Math.min(...lats);
  const maxLat = Math.max(...lats);
  const minLng = Math.min(...lngs);
  const maxLng = Math.max(...lngs);

  const latSpan = maxLat - minLat;
  const lngSpan = maxLng - minLng;

  if (latSpan <= COMPACT_SPAN_DEGREES && lngSpan <= COMPACT_SPAN_DEGREES) {
    return {
      mode: "bounds",
      center: [(minLat + maxLat) / 2, (minLng + maxLng) / 2],
      zoom: fallback.zoom,
      hasRegionalSplit: false,
      bounds: [[minLat, minLng], [maxLat, maxLng]],
    };
  }

  // Group into coarse 0.25-deg clusters; focus the largest cluster (tie-breaking to points closest to fallback)
  const clusters = [];
  for (const pt of validPoints) {
    const found = clusters.find(
      (c) => Math.abs(c.anchorLat - pt.lat) <= COMPACT_SPAN_DEGREES && Math.abs(c.anchorLng - pt.lng) <= COMPACT_SPAN_DEGREES,
    );
    if (found) {
      found.points.push(pt);
    } else {
      clusters.push({ anchorLat: pt.lat, anchorLng: pt.lng, points: [pt] });
    }
  }
  clusters.sort((a, b) => {
    if (b.points.length !== a.points.length) return b.points.length - a.points.length;
    const distA = Math.hypot(a.anchorLat - fallback.center[0], a.anchorLng - fallback.center[1]);
    const distB = Math.hypot(b.anchorLat - fallback.center[0], b.anchorLng - fallback.center[1]);
    return distA - distB;
  });

  const primary = clusters[0].points;
  const pLats = primary.map((p) => p.lat);
  const pLngs = primary.map((p) => p.lng);
  const pBounds = [[Math.min(...pLats), Math.min(...pLngs)], [Math.max(...pLats), Math.max(...pLngs)]];

  return {
    mode: primary.length === 1 ? "single" : "bounds",
    center: [
      (pBounds[0][0] + pBounds[1][0]) / 2,
      (pBounds[0][1] + pBounds[1][1]) / 2,
    ],
    zoom: primary.length === 1 ? 15 : fallback.zoom,
    hasRegionalSplit: true,
    clusterCount: clusters.length,
    bounds: pBounds,
  };
}

/**
 * Computes full LatLng bounds across all valid points for the explicit Fit All action.
 */
export function computeAllBounds(validPoints) {
  if (!Array.isArray(validPoints) || validPoints.length === 0) return null;
  const lats = validPoints.map((p) => p.lat);
  const lngs = validPoints.map((p) => p.lng);
  return [
    [Math.min(...lats), Math.min(...lngs)],
    [Math.max(...lats), Math.max(...lngs)],
  ];
}

/**
 * Pure reducer for tile loading & retry banner state.
 */
export function reduceTileState(state, action) {
  if (action === "loading") return { ...state, loading: true };
  if (action === "tileload") return { loading: false, errors: 0, hasError: false };
  if (action === "tileerror") {
    const errors = (state.errors || 0) + 1;
    return { ...state, errors, hasError: true };
  }
  if (action === "load") return { ...state, loading: false };
  if (action === "retry") return { loading: true, errors: 0, hasError: false };
  return state;
}

/**
 * Builds an XSS-safe DOM node for Leaflet marker popups using textContent only.
 */
export function buildSafePopupNode(point, doc = typeof document !== "undefined" ? document : null) {
  if (!doc) return null;
  const wrap = doc.createElement("div");
  wrap.className = "ward-popup";

  const title = doc.createElement("div");
  title.className = "ward-popup-title";
  title.textContent = String(point.name || point.id || "Location");
  wrap.appendChild(title);

  if (point.place) {
    const place = doc.createElement("div");
    place.className = "ward-popup-sub";
    place.textContent = String(point.place);
    wrap.appendChild(place);
  }

  if (point.statusLabel) {
    const st = doc.createElement("div");
    st.className = "ward-popup-meta";
    st.textContent = `Status: ${point.statusLabel}${point.isUrgent ? " · High Urgency" : ""}`;
    wrap.appendChild(st);
  } else if (point.risk) {
    const rk = doc.createElement("div");
    rk.className = "ward-popup-meta";
    rk.textContent = `Risk: ${point.risk.score}/100 (${point.risk.band})${point.risk.recurring ? " · Recurring" : ""}`;
    wrap.appendChild(rk);
  }

  const coords = doc.createElement("div");
  coords.className = "ward-popup-coords";
  coords.textContent = `${Number(point.lat).toFixed(6)}, ${Number(point.lng).toFixed(6)}`;
  wrap.appendChild(coords);

  const prov = getCoordinateProvenance(point);
  const provEl = doc.createElement("div");
  provEl.className = `ward-popup-prov ${prov.isSynthetic ? "synthetic" : "gps"}`;
  provEl.textContent = `Source: ${prov.label}`;
  wrap.appendChild(provEl);

  return wrap;
}

/**
 * Checks whether a Leaflet map instance and its host DOM element remain mounted and renderable.
 */
export function isLeafletMapReady(map, hostEl) {
  if (!map || map._wardRemoved) return false;
  if (!map._loaded || !map._mapPane || !map._container) return false;
  if (!hostEl || hostEl.isConnected === false) return false;
  return true;
}

/**
 * Safely calls `invalidateSize` only when the map pane is intact and the host has non-zero layout bounds.
 */
export function safeInvalidateMapSize(map, hostEl) {
  if (!isLeafletMapReady(map, hostEl)) return false;
  const w = Number(hostEl.clientWidth ?? hostEl.offsetWidth ?? 0);
  const h = Number(hostEl.clientHeight ?? hostEl.offsetHeight ?? 0);
  if (!(w > 0 && h > 0)) return false;
  map.invalidateSize({ animate: false });
  return true;
}

/**
 * Idempotently halts pending Leaflet animations, cancels animation frames, disconnects observers,
 * clears layers/listeners, and removes the map so late callbacks cannot touch `_mapPane._leaflet_pos`.
 */
export function safeTeardownLeafletMap({
  map,
  tileLayer = null,
  markersLayer = null,
  resizeObserver = null,
  rafIds = [],
  cancelFrame = typeof cancelAnimationFrame === "function" ? cancelAnimationFrame : () => {},
} = {}) {
  for (const id of rafIds || []) {
    if (id != null) {
      try {
        cancelFrame(id);
      } catch {
        // Ignore already-cancelled frame handles
      }
    }
  }
  try {
    resizeObserver?.disconnect?.();
  } catch {
    // Ignore observer teardown errors
  }

  if (!map || map._wardRemoved) return false;
  map._wardRemoved = true;

  if (map._resizeRequest != null) {
    try {
      cancelFrame(map._resizeRequest);
    } catch {
      // Ignore
    }
    map._resizeRequest = null;
  }

  try {
    map._animatingZoom = false;
    map._panAnim?.stop?.();
    map.stop?.();
    map.closePopup?.();
  } catch {
    // Ignore partial animation state during rapid unmount
  }

  try {
    tileLayer?.off?.();
    markersLayer?.clearLayers?.();
    map.off?.();
    map.remove?.();
  } catch {
    // Swallow idempotent cleanup edge errors if container already detached
  }
  return true;
}

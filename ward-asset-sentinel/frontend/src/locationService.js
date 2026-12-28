/** Dynamic GPS reverse-geocoding & nearby registered asset resolver client helper. */

import { isValidCoordPair } from "./geo.js";

const _cache = new Map();
const MAX_CACHE = 128;

export function clearLocationResolveCache() {
  _cache.clear();
}

export function formatDistanceMeters(distanceM) {
  const n = Number(distanceM);
  if (!Number.isFinite(n) || n < 0) return "";
  if (n < 1000) return `${Math.round(n)} m away`;
  return `${(n / 1000).toFixed(2)} km away`;
}

export function makeLocationCacheKey(lat, lng, radiusM = 500, skipGeocode = false) {
  return `${Number(lat).toFixed(5)},${Number(lng).toFixed(5)},${Math.round(Number(radiusM) || 500)},${skipGeocode ? "skip" : "geo"}`;
}

/**
 * Resolves real address components + nearby registered DB assets from backend `/api/location/resolve`.
 * Uses spatial caching and passes `signal` for latest-request-wins race cancellation.
 */
export async function resolveLocationContext(lat, lng, { radiusM = 500, skipGeocode = false, signal, fetcher } = {}) {
  if (!isValidCoordPair(lat, lng)) {
    throw new Error("Invalid GPS coordinates.");
  }
  const numLat = Number(lat);
  const numLng = Number(lng);
  const key = makeLocationCacheKey(numLat, numLng, radiusM, Boolean(skipGeocode));
  if (_cache.has(key)) {
    return { ..._cache.get(key), clientCached: true };
  }

  const params = new URLSearchParams({
    lat: numLat.toFixed(6),
    lng: numLng.toFixed(6),
    radius_m: String(Math.round(Number(radiusM) || 500)),
  });
  if (skipGeocode) {
    params.set("skip_geocode", "1");
  }
  const doFetch = fetcher || ((url, opts) => fetch(url, opts));
  const res = await doFetch(`/api/location/resolve?${params.toString()}`, {
    method: "GET",
    credentials: "same-origin",
    headers: { Accept: "application/json" },
    signal,
  });

  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(body?.error || "Could not resolve location.");
  }
  _cache.set(key, body);
  if (_cache.size > MAX_CACHE) {
    const firstKey = _cache.keys().next().value;
    _cache.delete(firstKey);
  }
  return body;
}

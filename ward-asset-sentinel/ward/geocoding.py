"""Dynamic reverse geocoding and spatial asset proximity helpers.

Respects Nominatim usage etiquette (explicit User-Agent, spatial rounding cache,
minimum outbound request interval, short timeout, and zero PII/payload forwarding).
"""
from __future__ import annotations

from collections import OrderedDict
import json
import math
import os
import threading
import time
from typing import Any, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
DEFAULT_USER_AGENT = "WardSense-CivicGIS/1.0 (+https://github.com/victor05techbharath/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent)"
DEFAULT_TIMEOUT_SECONDS = 5.0
DEFAULT_RADIUS_METERS = 500.0
MIN_RADIUS_METERS = 50.0
MAX_RADIUS_METERS = 5000.0
CACHE_TTL_SECONDS = 1800.0
CACHE_MAX_ENTRIES = 512
MIN_OUTBOUND_INTERVAL_SECONDS = 1.05
FALLBACK_ADDRESS_TEXT = "Address unavailable — coordinates saved"

_CACHE_LOCK = threading.Lock()
_CACHE: OrderedDict[tuple[float, float], tuple[float, dict[str, Any]]] = OrderedDict()
_RATE_LOCK = threading.Lock()
_LAST_OUTBOUND_MONOTONIC = 0.0


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two WGS-84 coordinates in meters."""
    r = 6_371_000.0
    p1 = math.radians(float(lat1))
    p2 = math.radians(float(lat2))
    dp = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lng2) - float(lng1))
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return r * c


def validate_lat_lng(raw_lat: Any, raw_lng: Any) -> tuple[float, float]:
    """Strict numeric WGS-84 validation rejecting booleans, NaN, out-of-range, and (0, 0)."""
    if isinstance(raw_lat, bool) or isinstance(raw_lng, bool):
        raise ValueError("Invalid coordinates.")
    try:
        lat = float(str(raw_lat).strip())
        lng = float(str(raw_lng).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid coordinates.") from exc
    if not (math.isfinite(lat) and math.isfinite(lng)):
        raise ValueError("Invalid coordinates.")
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        raise ValueError("Coordinates out of bounds.")
    if lat == 0.0 and lng == 0.0:
        raise ValueError("Coordinates cannot be (0, 0).")
    return lat, lng


def parse_radius_meters(raw_radius: Any = None) -> float:
    """Resolves configurable asset proximity threshold clamped within safe bounds."""
    env_default = os.environ.get("NEARBY_ASSET_RADIUS_METERS", str(DEFAULT_RADIUS_METERS))
    chosen = raw_radius if raw_radius not in (None, "") else env_default
    try:
        val = float(str(chosen).strip())
    except (TypeError, ValueError):
        return DEFAULT_RADIUS_METERS
    if not math.isfinite(val):
        return DEFAULT_RADIUS_METERS
    return max(MIN_RADIUS_METERS, min(MAX_RADIUS_METERS, val))


def clear_reverse_geocode_cache() -> None:
    """Clears in-process reverse geocode cache (intended for tests)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _extract_address_components(payload: Mapping[str, Any]) -> dict[str, Any]:
    addr = payload.get("address") if isinstance(payload.get("address"), Mapping) else {}
    road = next(
        (str(addr[k]).strip() for k in ("road", "pedestrian", "footway", "cycleway", "path", "highway") if addr.get(k)),
        "",
    )
    house_number = str(addr.get("house_number") or "").strip()
    road_full = f"{house_number} {road}".strip() if house_number and road else road

    neighbourhood = next(
        (
            str(addr[k]).strip()
            for k in ("neighbourhood", "suburb", "residential", "quarter", "city_district", "hamlet")
            if addr.get(k)
        ),
        "",
    )
    landmark = next(
        (
            str(addr[k]).strip()
            for k in ("amenity", "building", "shop", "leisure", "tourism", "historic", "public_building")
            if addr.get(k)
        ),
        "",
    )
    city = next(
        (
            str(addr[k]).strip()
            for k in ("city", "town", "village", "municipality", "state_district", "county")
            if addr.get(k)
        ),
        "",
    )
    state = str(addr.get("state") or "").strip()
    postcode = str(addr.get("postcode") or "").strip()
    country_code = str(addr.get("country_code") or "").strip().upper()
    display_name = str(payload.get("display_name") or "").strip()

    parts: list[str] = []
    for candidate in (landmark, road_full, neighbourhood, city, state):
        if candidate and candidate.lower() not in {p.lower() for p in parts}:
            parts.append(candidate)

    if not parts and display_name:
        parts = [seg.strip() for seg in display_name.split(",") if seg.strip()][:4]

    formatted_address = ", ".join(parts) if parts else None
    return {
        "formatted_address": formatted_address,
        "display_name": display_name or formatted_address,
        "components": {
            "landmark": landmark or None,
            "road": road_full or None,
            "neighbourhood": neighbourhood or None,
            "city": city or None,
            "state": state or None,
            "postcode": postcode or None,
            "country_code": country_code or None,
        },
    }


def _fetch_nominatim_json(lat: float, lng: float, *, url: str, user_agent: str, timeout: float) -> Mapping[str, Any]:
    global _LAST_OUTBOUND_MONOTONIC
    qs = urlencode(
        {
            "format": "jsonv2",
            "lat": f"{lat:.6f}",
            "lon": f"{lng:.6f}",
            "addressdetails": 1,
            "zoom": 18,
        }
    )
    req = Request(
        f"{url}?{qs}",
        headers={
            "User-Agent": user_agent,
            "Accept": "application/json",
            "Accept-Language": "en",
        },
        method="GET",
    )
    is_default_public = url.startswith("https://nominatim.openstreetmap.org")
    with _RATE_LOCK:
        if is_default_public:
            elapsed = time.monotonic() - _LAST_OUTBOUND_MONOTONIC
            if elapsed < MIN_OUTBOUND_INTERVAL_SECONDS:
                time.sleep(MIN_OUTBOUND_INTERVAL_SECONDS - elapsed)
        _LAST_OUTBOUND_MONOTONIC = time.monotonic()
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    parsed = json.loads(raw)
    if not isinstance(parsed, Mapping):
        raise ValueError("Reverse geocoder returned non-object response.")
    return parsed


def reverse_geocode(
    lat: float,
    lng: float,
    *,
    fetcher: Any = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Reverse geocodes WGS-84 coordinates via backend proxy with caching and graceful fallback.

    Sends ONLY latitude and longitude upstream; never forwards complaints, photos, or user data.
    """
    lat_val, lng_val = validate_lat_lng(lat, lng)
    if os.environ.get("GEO_REVERSE_DISABLED", "").strip() in ("1", "true", "yes"):
        return {
            "ok": False,
            "address_available": False,
            "formatted_address": None,
            "display_name": None,
            "fallback_text": FALLBACK_ADDRESS_TEXT,
            "components": {},
            "source": "disabled",
            "cached": False,
        }

    cache_key = (round(lat_val, 5), round(lng_val, 5))
    now_mono = time.monotonic()
    if use_cache:
        with _CACHE_LOCK:
            hit = _CACHE.get(cache_key)
            if hit is not None:
                ts, cached_val = hit
                if (now_mono - ts) <= CACHE_TTL_SECONDS:
                    _CACHE.move_to_end(cache_key)
                    return {**cached_val, "cached": True}
                _CACHE.pop(cache_key, None)

    url = (os.environ.get("NOMINATIM_URL") or DEFAULT_NOMINATIM_URL).strip()
    ua = (os.environ.get("NOMINATIM_USER_AGENT") or DEFAULT_USER_AGENT).strip()
    try:
        timeout = max(1.0, min(10.0, float(os.environ.get("NOMINATIM_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)))))
    except ValueError:
        timeout = DEFAULT_TIMEOUT_SECONDS

    try:
        payload = (fetcher or _fetch_nominatim_json)(lat_val, lng_val, url=url, user_agent=ua, timeout=timeout)
        if payload.get("error"):
            raise ValueError(str(payload.get("error")))
        extracted = _extract_address_components(payload)
        if not extracted.get("formatted_address"):
            raise ValueError("No address components returned.")
        res = {
            "ok": True,
            "address_available": True,
            "formatted_address": extracted["formatted_address"],
            "display_name": extracted["display_name"],
            "fallback_text": None,
            "components": extracted["components"],
            "source": "nominatim",
            "cached": False,
        }
        if use_cache:
            with _CACHE_LOCK:
                _CACHE[cache_key] = (now_mono, res)
                _CACHE.move_to_end(cache_key)
                while len(_CACHE) > CACHE_MAX_ENTRIES:
                    _CACHE.popitem(last=False)
        return res
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return {
            "ok": False,
            "address_available": False,
            "formatted_address": None,
            "display_name": None,
            "fallback_text": FALLBACK_ADDRESS_TEXT,
            "components": {},
            "source": "fallback",
            "error": type(exc).__name__,
            "cached": False,
        }


def find_nearby_assets(
    assets: Sequence[Mapping[str, Any]],
    lat: float,
    lng: float,
    *,
    radius_m: float = DEFAULT_RADIUS_METERS,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Returns active registered assets within `radius_m` meters sorted nearest-first."""
    lat_val, lng_val = validate_lat_lng(lat, lng)
    threshold = max(1.0, float(radius_m))
    matches: list[dict[str, Any]] = []
    for raw in assets or ():
        a_lat = raw.get("lat")
        a_lng = raw.get("lng")
        if a_lat is None or a_lng is None:
            continue
        try:
            a_lat_f = float(a_lat)
            a_lng_f = float(a_lng)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(a_lat_f) and math.isfinite(a_lng_f)) or (a_lat_f == 0.0 and a_lng_f == 0.0):
            continue
        dist = haversine_meters(lat_val, lng_val, a_lat_f, a_lng_f)
        if dist <= threshold:
            matches.append(
                {
                    "id": raw.get("id") or raw.get("asset_id"),
                    "name": raw.get("name") or raw.get("asset_name"),
                    "type": raw.get("type") or raw.get("asset_type"),
                    "place": raw.get("place") or raw.get("location_name") or "",
                    "lat": round(a_lat_f, 6),
                    "lng": round(a_lng_f, 6),
                    "distance_m": int(round(dist)),
                    "provenance": raw.get("provenance") or raw.get("coordinate_provenance") or "registered",
                }
            )
    matches.sort(key=lambda item: (item["distance_m"], str(item.get("name") or "")))
    return matches[: max(1, int(limit))]

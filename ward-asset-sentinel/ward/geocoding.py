"""Dynamic reverse geocoding and spatial asset proximity helpers.

Compliant with OpenStreetMap Nominatim Usage Policy:
- Descriptive custom User-Agent
- Global shared rate limit (<= 1 request / 1.1s across instances/workers) when using public OSM Nominatim
- Shared persistent + in-process LRU spatial caching
- Configurable provider switching (`GEO_PROVIDER`, `GEO_REVERSE_URL` / `NOMINATIM_URL`, `GEO_API_KEY`)
- Explicit user privacy opt-out (`skip_geocode`) and minimal coordinate-only transmission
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
DEFAULT_USER_AGENT = (
    "WardSense-CivicGIS/1.0 "
    "(+https://github.com/victor05techbharath/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent)"
)
DEFAULT_TIMEOUT_SECONDS = 5.0
DEFAULT_RADIUS_METERS = 500.0
MIN_RADIUS_METERS = 50.0
MAX_RADIUS_METERS = 5000.0
CACHE_TTL_SECONDS = 1800.0
SHARED_CACHE_TTL_SECONDS = 86400
CACHE_MAX_ENTRIES = 512
MIN_OUTBOUND_INTERVAL_MS = 1100
MAX_BURST_WAIT_MS = 2200
FALLBACK_ADDRESS_TEXT = "Address unavailable — coordinates saved"
OPTED_OUT_TEXT = "Address lookup skipped by privacy choice — coordinates saved"
OSM_ATTRIBUTION_TEXT = "© OpenStreetMap contributors (Nominatim) — best-effort reverse geocoding, no SLA"

_CACHE_LOCK = threading.Lock()
_CACHE: OrderedDict[tuple[str, float, float], tuple[float, dict[str, Any]]] = OrderedDict()
_RATE_LOCK = threading.Lock()
_LAST_OUTBOUND_MS = 0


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
    """Clears in-process reverse geocode cache & process-local rate state (intended for tests)."""
    global _LAST_OUTBOUND_MS
    with _CACHE_LOCK:
        _CACHE.clear()
    with _RATE_LOCK:
        _LAST_OUTBOUND_MS = 0


def _resolve_provider_config() -> dict[str, str]:
    disabled_flag = os.environ.get("GEO_REVERSE_DISABLED", "").strip().lower() in ("1", "true", "yes")
    provider = os.environ.get("GEO_PROVIDER", "nominatim").strip().lower() or "nominatim"
    if disabled_flag or provider == "disabled":
        return {"provider": "disabled", "url": "", "api_key": "", "is_public_osm": "0"}
    url = (
        os.environ.get("GEO_REVERSE_URL")
        or os.environ.get("NOMINATIM_URL")
        or DEFAULT_NOMINATIM_URL
    ).strip()
    api_key = os.environ.get("GEO_API_KEY", "").strip()
    is_public_osm = "1" if url.startswith("https://nominatim.openstreetmap.org") else "0"
    return {"provider": provider, "url": url, "api_key": api_key, "is_public_osm": is_public_osm}


class SqliteGeoStore:
    """Cross-worker SQLite cache and serialized slot gate for reverse geocoding."""

    def __init__(self, con: Any):
        self.con = con

    def get_cached(self, coord_key: str, *, now_epoch: int) -> dict[str, Any] | None:
        try:
            row = self.con.execute(
                "SELECT payload_json, expires_at FROM geo_reverse_cache WHERE coord_key=?",
                (coord_key,),
            ).fetchone()
            if not row or int(row["expires_at"]) < now_epoch:
                return None
            data = json.loads(row["payload_json"])
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def put_cached(self, coord_key: str, payload: Mapping[str, Any], *, expires_at: int) -> None:
        try:
            self.con.execute(
                "INSERT INTO geo_reverse_cache(coord_key, payload_json, expires_at) VALUES(?,?,?) "
                "ON CONFLICT(coord_key) DO UPDATE SET payload_json=excluded.payload_json, expires_at=excluded.expires_at",
                (coord_key, json.dumps(dict(payload)), int(expires_at)),
            )
            self.con.commit()
        except Exception:
            pass

    def acquire_rate_slot(
        self,
        *,
        now_ms: int,
        min_interval_ms: int = MIN_OUTBOUND_INTERVAL_MS,
        max_wait_ms: int = MAX_BURST_WAIT_MS,
    ) -> int | None:
        """Returns wait time in ms (>= 0) if slot granted, or None if burst limit exceeded."""
        try:
            self.con.execute("BEGIN IMMEDIATE")
            row = self.con.execute(
                "SELECT next_allowed_ms FROM geo_rate_limits WHERE name='nominatim_global'"
            ).fetchone()
            cur_next = int(row["next_allowed_ms"]) if row else 0
            if cur_next > now_ms + max_wait_ms:
                self.con.rollback()
                return None
            slot_ms = max(now_ms, cur_next)
            new_next = slot_ms + min_interval_ms
            self.con.execute(
                "INSERT INTO geo_rate_limits(name, next_allowed_ms) VALUES('nominatim_global', ?) "
                "ON CONFLICT(name) DO UPDATE SET next_allowed_ms=excluded.next_allowed_ms",
                (new_next,),
            )
            self.con.commit()
            return max(0, slot_ms - now_ms)
        except Exception:
            try:
                self.con.rollback()
            except Exception:
                pass
            return 0


class MongoGeoStore:
    """Multi-instance MongoDB cache (`geo_reverse_cache`) & global atomic throttle (`counters`)."""

    RATE_COUNTER_ID = "GEO_NOMINATIM_NEXT_MS"

    def __init__(self, db: Any):
        self.db = db

    def get_cached(self, coord_key: str, *, now_epoch: int) -> dict[str, Any] | None:
        try:
            doc = self.db["geo_reverse_cache"].find_one({"_id": coord_key})
            if not doc or int(doc.get("expires_at") or 0) < now_epoch:
                return None
            payload = doc.get("payload")
            return dict(payload) if isinstance(payload, Mapping) else None
        except Exception:
            return None

    def put_cached(self, coord_key: str, payload: Mapping[str, Any], *, expires_at: int) -> None:
        try:
            col = self.db["geo_reverse_cache"]
            updated = col.update_one(
                {"_id": coord_key},
                {"$set": {"payload": dict(payload), "expires_at": int(expires_at)}},
            )
            if getattr(updated, "modified_count", 0) == 0 and col.find_one({"_id": coord_key}) is None:
                col.insert_one({"_id": coord_key, "payload": dict(payload), "expires_at": int(expires_at)})
        except Exception:
            pass

    def acquire_rate_slot(
        self,
        *,
        now_ms: int,
        min_interval_ms: int = MIN_OUTBOUND_INTERVAL_MS,
        max_wait_ms: int = MAX_BURST_WAIT_MS,
    ) -> int | None:
        """Atomically leases next global Nominatim slot on `counters` (compliant with strict schema)."""
        from pymongo import ReturnDocument

        try:
            counters = self.db["counters"]
            for _ in range(5):
                doc = counters.find_one({"_id": self.RATE_COUNTER_ID})
                if doc is None:
                    try:
                        counters.insert_one({"_id": self.RATE_COUNTER_ID, "seq": 0})
                    except Exception:
                        pass
                    doc = counters.find_one({"_id": self.RATE_COUNTER_ID}) or {"seq": 0}
                cur_next = int(doc.get("seq") or 0)
                if cur_next > now_ms + max_wait_ms:
                    return None
                slot_ms = max(now_ms, cur_next)
                new_next = slot_ms + min_interval_ms
                swapped = counters.find_one_and_update(
                    {"_id": self.RATE_COUNTER_ID, "seq": cur_next},
                    {"$set": {"seq": new_next}},
                    return_document=ReturnDocument.AFTER,
                )
                if swapped is not None:
                    return max(0, slot_ms - now_ms)
            return None
        except Exception:
            return None


def _acquire_process_slot(*, now_ms: int, min_interval_ms: int, max_wait_ms: int) -> int | None:
    global _LAST_OUTBOUND_MS
    with _RATE_LOCK:
        if _LAST_OUTBOUND_MS > now_ms + max_wait_ms:
            return None
        slot_ms = max(now_ms, _LAST_OUTBOUND_MS)
        _LAST_OUTBOUND_MS = slot_ms + min_interval_ms
        return max(0, slot_ms - now_ms)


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


def _fetch_nominatim_json(
    lat: float,
    lng: float,
    *,
    url: str,
    user_agent: str,
    timeout: float,
    api_key: str = "",
) -> Mapping[str, Any]:
    qs = urlencode(
        {
            "format": "jsonv2",
            "lat": f"{lat:.6f}",
            "lon": f"{lng:.6f}",
            "addressdetails": 1,
            "zoom": 18,
        }
    )
    headers = {
        "User-Agent": user_agent,
        "Accept": "application/json",
        "Accept-Language": "en",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = Request(f"{url}?{qs}", headers=headers, method="GET")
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
    skip_geocode: bool = False,
    shared_store: Any = None,
    sleep_fn: Any = None,
    now_ms_fn: Any = None,
) -> dict[str, Any]:
    """Reverse geocodes WGS-84 coordinates via backend proxy with global throttling & privacy controls.

    Sends ONLY latitude and longitude upstream; never forwards complaints, photos, or user data.
    """
    lat_val, lng_val = validate_lat_lng(lat, lng)
    if skip_geocode:
        return {
            "ok": False,
            "opted_out": True,
            "address_available": False,
            "formatted_address": None,
            "display_name": None,
            "fallback_text": OPTED_OUT_TEXT,
            "components": {},
            "source": "opted_out",
            "provider": "opted_out",
            "attribution": "Local coordinates & registered ward assets only",
            "cached": False,
        }

    cfg = _resolve_provider_config()
    if cfg["provider"] == "disabled":
        return {
            "ok": False,
            "opted_out": False,
            "address_available": False,
            "formatted_address": None,
            "display_name": None,
            "fallback_text": FALLBACK_ADDRESS_TEXT,
            "components": {},
            "source": "disabled",
            "provider": "disabled",
            "attribution": "External reverse geocoding disabled",
            "cached": False,
        }

    url = cfg["url"]
    provider_name = cfg["provider"]
    is_public_osm = cfg["is_public_osm"] == "1"
    attribution = OSM_ATTRIBUTION_TEXT if "nominatim" in provider_name or is_public_osm else f"Reverse geocoding ({provider_name})"

    rounded_lat = round(lat_val, 5)
    rounded_lng = round(lng_val, 5)
    coord_key = f"{rounded_lat:.5f},{rounded_lng:.5f}"
    mem_key = (provider_name, rounded_lat, rounded_lng)
    now_mono = time.monotonic()
    now_epoch = int(time.time())

    if use_cache:
        with _CACHE_LOCK:
            hit = _CACHE.get(mem_key)
            if hit is not None:
                ts, cached_val = hit
                if (now_mono - ts) <= CACHE_TTL_SECONDS:
                    _CACHE.move_to_end(mem_key)
                    return {**cached_val, "cached": True}
                _CACHE.pop(mem_key, None)

        if shared_store is not None:
            shared_hit = shared_store.get_cached(f"{provider_name}:{coord_key}", now_epoch=now_epoch)
            if shared_hit is not None:
                with _CACHE_LOCK:
                    _CACHE[mem_key] = (now_mono, shared_hit)
                    _CACHE.move_to_end(mem_key)
                    while len(_CACHE) > CACHE_MAX_ENTRIES:
                        _CACHE.popitem(last=False)
                return {**shared_hit, "cached": True, "shared_cache": True}

    ua = (os.environ.get("NOMINATIM_USER_AGENT") or DEFAULT_USER_AGENT).strip()
    try:
        timeout = max(1.0, min(10.0, float(os.environ.get("NOMINATIM_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)))))
    except ValueError:
        timeout = DEFAULT_TIMEOUT_SECONDS

    if is_public_osm:
        cur_ms = int((now_ms_fn or (lambda: int(time.time() * 1000)))())
        wait_ms = (
            shared_store.acquire_rate_slot(now_ms=cur_ms)
            if shared_store is not None
            else _acquire_process_slot(
                now_ms=cur_ms,
                min_interval_ms=MIN_OUTBOUND_INTERVAL_MS,
                max_wait_ms=MAX_BURST_WAIT_MS,
            )
        )
        if wait_ms is None:
            return {
                "ok": False,
                "opted_out": False,
                "address_available": False,
                "formatted_address": None,
                "display_name": None,
                "fallback_text": FALLBACK_ADDRESS_TEXT,
                "components": {},
                "source": "rate_limited",
                "provider": provider_name,
                "attribution": attribution,
                "cached": False,
            }
        if wait_ms > 0:
            (sleep_fn or time.sleep)(wait_ms / 1000.0)

    try:
        if fetcher is not None:
            try:
                payload = fetcher(lat_val, lng_val, url=url, user_agent=ua, timeout=timeout, api_key=cfg["api_key"])
            except TypeError:
                payload = fetcher(lat_val, lng_val, url=url, user_agent=ua, timeout=timeout)
        else:
            payload = _fetch_nominatim_json(
                lat_val, lng_val, url=url, user_agent=ua, timeout=timeout, api_key=cfg["api_key"]
            )
        if payload.get("error"):
            raise ValueError(str(payload.get("error")))
        extracted = _extract_address_components(payload)
        if not extracted.get("formatted_address"):
            raise ValueError("No address components returned.")
        res = {
            "ok": True,
            "opted_out": False,
            "address_available": True,
            "formatted_address": extracted["formatted_address"],
            "display_name": extracted["display_name"],
            "fallback_text": None,
            "components": extracted["components"],
            "source": provider_name,
            "provider": provider_name,
            "attribution": attribution,
            "cached": False,
        }
        if use_cache:
            with _CACHE_LOCK:
                _CACHE[mem_key] = (now_mono, res)
                _CACHE.move_to_end(mem_key)
                while len(_CACHE) > CACHE_MAX_ENTRIES:
                    _CACHE.popitem(last=False)
            if shared_store is not None:
                shared_store.put_cached(
                    f"{provider_name}:{coord_key}",
                    res,
                    expires_at=now_epoch + SHARED_CACHE_TTL_SECONDS,
                )
        return res
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return {
            "ok": False,
            "opted_out": False,
            "address_available": False,
            "formatted_address": None,
            "display_name": None,
            "fallback_text": FALLBACK_ADDRESS_TEXT,
            "components": {},
            "source": "fallback",
            "provider": provider_name,
            "attribution": attribution,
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

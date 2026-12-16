"""Idempotent SQLite-to-MongoDB migration utility and dry-run validator for WardSense (C2-16 Phase 2A).

Supports dry-run verification against live SQLite runtime data, strict offline $jsonSchema
validation matching ward/mongo.py, coordinate/GeoJSON verification, bidirectional condition-scale
normalization verification, risk-score parity verification, GridFS SHA-256 attachment transfer,
atomic counter initialization, and SQLite online backup generation.

Synthetic CSV import (`--source csv`) is intentionally blocked from the operational database in
Phase 2A and reserved for a future isolated staging workflow.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
from typing import Any, Mapping

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from ward import mongo, risk, service  # noqa: E402

DEFAULT_SQLITE_PATH = APP_ROOT / "data" / "ward.db"
DEFAULT_UPLOADS_DIR = APP_ROOT / "data" / "uploads"
DEFAULT_ENV_PATH = APP_ROOT / ".env"
DEFAULT_AREA_ID = "AREA-WARD-DEMO"
DEFAULT_WARD_LABEL = "Ward Demo"
VERIFICATION_USERNAMES = frozenset({"cit_verify_1796905867841", "reg_demo_1796906769880"})
VERIFICATION_PREFIXES = ("cit_verify_", "reg_demo_")

_ROLE_MAP = {
    "public": "citizen",
    "citizen": "citizen",
    "employee": "employee",
    "technician": "technician",
    "admin": "admin",
    "super_admin": "super_admin",
}

_WORK_ORDER_KIND_MAP = {
    "Preventive inspection": "preventive_maintenance",
    "Complaint check": "complaint_check",
    "Corrective repair": "repair",
    "Detailed inspection / replacement": "replacement_assessment",
    "Make-safe task": "make_safe",
}

_ORDER_STATUS_MAP = {
    "queued": "queued",
    "assigned": "assigned",
    "in_progress": "in_progress",
    "partial_blocked": "partial_blocked",
    "review": "review",
    "closed": "closed",
}

_COND_RE = re.compile(r"Condition\s+([1-5])\s+of\s+5", re.IGNORECASE)
_WO_REF_RE = re.compile(r"\bWO-(\d+)\b")


class MigrationError(RuntimeError):
    """Base error for migration execution or configuration failures."""


class MigrationValidationError(MigrationError):
    """Raised when pre-flight schema, reference, coordinate, or uniqueness validation fails."""


def format_business_id(prefix: str, numeric_id: int, width: int = 5) -> str:
    """Formats deterministic zero-padded business identifiers (e.g., WO-00001)."""
    if isinstance(numeric_id, bool) or not isinstance(numeric_id, int) or numeric_id <= 0:
        raise MigrationValidationError(f"Invalid positive integer ID for {prefix}: {numeric_id!r}")
    return f"{prefix}-{numeric_id:0{width}d}"


def parse_utc_datetime(value: Any, *, default: datetime | None = None) -> datetime:
    """Parses ISO date/datetime strings or date objects into timezone-aware UTC datetimes."""
    if value is None or value == "":
        if default is not None:
            return default
        raise MigrationValidationError("Required date/datetime value is missing.")
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    text = str(value).strip()
    if "T" in text or " " in text or text.endswith("Z"):
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(normalized)
        dt = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    parsed_d = date.fromisoformat(text)
    return datetime(parsed_d.year, parsed_d.month, parsed_d.day, tzinfo=timezone.utc)


def build_geojson_point(lng: Any, lat: Any) -> dict[str, Any]:
    """Builds and strictly validates a GeoJSON Point [longitude, latitude]."""
    if isinstance(lng, bool) or isinstance(lat, bool):
        raise MigrationValidationError(f"Boolean value cannot be a coordinate: ({lat!r}, {lng!r})")
    try:
        lng_f = float(lng)
        lat_f = float(lat)
    except (TypeError, ValueError) as exc:
        raise MigrationValidationError(f"Non-numeric coordinates: ({lat!r}, {lng!r})") from exc
    if not (math.isfinite(lng_f) and math.isfinite(lat_f)):
        raise MigrationValidationError(f"Non-finite coordinates: ({lat!r}, {lng!r})")
    if not (-180.0 <= lng_f <= 180.0 and -90.0 <= lat_f <= 90.0):
        raise MigrationValidationError(f"Coordinates out of WGS84 bounds: lat={lat_f}, lng={lng_f}")
    if lat_f == 0.0 and lng_f == 0.0:
        raise MigrationValidationError("Coordinates (0, 0) represent the missing-GPS sentinel and cannot be plotted.")
    return {"type": "Point", "coordinates": [lng_f, lat_f]}


def validate_geojson_point(point: Any) -> None:
    """Validates an existing GeoJSON Point object."""
    if not isinstance(point, Mapping) or point.get("type") != "Point":
        raise MigrationValidationError(f"Expected GeoJSON Point object, got: {point!r}")
    coords = point.get("coordinates")
    if not isinstance(coords, list) or len(coords) != 2:
        raise MigrationValidationError(f"GeoJSON Point coordinates must contain [lng, lat], got: {coords!r}")
    build_geojson_point(coords[0], coords[1])


def _matches_bson_type(value: Any, bson_type: str) -> bool:
    if bson_type == "null":
        return value is None
    if bson_type == "bool":
        return isinstance(value, bool)
    if bson_type == "string":
        return isinstance(value, str)
    if bson_type == "int":
        return isinstance(value, int) and not isinstance(value, bool) and -(2**31) <= value <= (2**31 - 1)
    if bson_type == "long":
        return isinstance(value, int) and not isinstance(value, bool)
    if bson_type == "double":
        return isinstance(value, float) and not isinstance(value, bool) and math.isfinite(value)
    if bson_type == "date":
        return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() == timedelta(0)
    if bson_type == "object":
        return isinstance(value, Mapping)
    if bson_type == "array":
        return isinstance(value, list)
    return False


def validate_document_against_schema(
    value: Any,
    schema: Mapping[str, Any],
    *,
    path: str = "$",
) -> list[str]:
    """Validates a Python/BSON document offline against a MongoDB $jsonSchema rule set."""
    errors: list[str] = []

    if "oneOf" in schema:
        branch_errors = []
        matched = False
        for idx, subschema in enumerate(schema["oneOf"]):
            errs = validate_document_against_schema(value, subschema, path=f"{path}[oneOf:{idx}]")
            if not errs:
                matched = True
                break
            branch_errors.extend(errs)
        if not matched:
            errors.append(f"{path}: value failed all oneOf schemas ({'; '.join(branch_errors[:2])})")
        return errors

    expected_type = schema.get("bsonType")
    if expected_type is not None:
        allowed = [expected_type] if isinstance(expected_type, str) else list(expected_type)
        if not any(_matches_bson_type(value, t) for t in allowed):
            errors.append(f"{path}: expected bsonType {allowed}, got {type(value).__name__} ({value!r})")
            return errors

    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: value {value!r} not in enum {schema['enum']!r}")

    if isinstance(value, str) and "minLength" in schema and len(value) < schema["minLength"]:
        errors.append(f"{path}: string length {len(value)} < minLength {schema['minLength']}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: value {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: value {value} > maximum {schema['maximum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: array length {len(value)} < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: array length {len(value)} > maxItems {schema['maxItems']}")
        if "items" in schema:
            item_schema = schema["items"]
            for idx, item in enumerate(value):
                errors.extend(validate_document_against_schema(item, item_schema, path=f"{path}[{idx}]"))

    if isinstance(value, Mapping):
        for req_key in schema.get("required", []):
            if req_key not in value:
                errors.append(f"{path}: missing required field '{req_key}'")
        props = schema.get("properties", {})
        for key, prop_schema in props.items():
            if key in value:
                errors.extend(validate_document_against_schema(value[key], prop_schema, path=f"{path}.{key}"))

    return errors


def compute_sha256(file_path: Path) -> tuple[str, int]:
    """Computes SHA-256 hex digest and exact byte size for a file."""
    digest = hashlib.sha256()
    total = 0
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def is_verification_username(username: str) -> bool:
    """Identifies QA/demo verification accounts that must be preserved as disabled."""
    lowered = str(username or "").strip().lower()
    return lowered in VERIFICATION_USERNAMES or any(lowered.startswith(p) for p in VERIFICATION_PREFIXES)


def _normalize_skill_token(skill: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(skill or "").strip().lower()).strip("_")


def _asset_centroid(asset_docs: list[dict[str, Any]]) -> dict[str, Any]:
    if not asset_docs:
        return build_geojson_point(77.5946, 12.9716)
    avg_lng = sum(a["location"]["coordinates"][0] for a in asset_docs) / len(asset_docs)
    avg_lat = sum(a["location"]["coordinates"][1] for a in asset_docs) / len(asset_docs)
    return build_geojson_point(round(avg_lng, 6), round(avg_lat, 6))


def _map_order_type(legacy_kind: str) -> str:
    if legacy_kind not in _WORK_ORDER_KIND_MAP:
        raise MigrationValidationError(f"Unsupported SQLite work order kind: {legacy_kind!r}")
    return _WORK_ORDER_KIND_MAP[legacy_kind]


def _map_order_source(legacy_source: str, work_order_type: str) -> str:
    src = str(legacy_source or "").strip().lower()
    if src == "ai":
        return "ai_agent"
    if src == "safety_exception" or work_order_type == "make_safe":
        return "safety_exception"
    if work_order_type == "complaint_check":
        return "complaint"
    if work_order_type in ("preventive_maintenance", "inspection"):
        return "scheduler"
    if work_order_type in ("repair", "replacement_assessment", "detailed_inspection"):
        return "complaint"
    return "scheduler"


def _map_event_type_and_ref(
    row: Mapping[str, Any],
    *,
    insp_id_by_event: dict[int, str],
    fail_id_by_event: dict[int, str],
    maint_id_by_event: dict[int, str],
    complaint_ids_by_asset: dict[str, list[dict[str, Any]]],
    order_ids: set[int],
) -> tuple[str, str]:
    kind = str(row["kind"] or "").strip().lower()
    ev_id = int(row["id"])
    text = str(row["text"] or "")
    if kind == "inspection":
        return "inspection", insp_id_by_event[ev_id]
    if kind == "failure":
        return "failure", fail_id_by_event[ev_id]
    if kind == "maintenance":
        return "closure", maint_id_by_event[ev_id]
    if kind == "complaint":
        m_cmp = re.search(r"\bC-(\d+)\b", text)
        if m_cmp:
            return "complaint", format_business_id("CMP", int(m_cmp.group(1)), 6)
        for comp in complaint_ids_by_asset.get(row["asset_id"], []):
            if comp["created_on"] == row["on_date"] and comp["text"] in text:
                return "complaint", comp["complaint_id"]
        return "complaint", f"LEGACY-CMP-EVT-{ev_id}"
    if kind == "note":
        m_wo = _WO_REF_RE.search(text)
        if m_wo and int(m_wo.group(1)) in order_ids:
            return "work_order", format_business_id("WO", int(m_wo.group(1)), 5)
        return "progress", f"NOTE-{ev_id:05d}"
    raise MigrationValidationError(f"Unknown SQLite event kind {kind!r} at events.id={ev_id}")


def _extract_sqlite_snapshot(sqlite_path: Path) -> dict[str, list[dict[str, Any]]]:
    if not sqlite_path.is_file():
        raise MigrationValidationError(f"SQLite database not found: {sqlite_path}")
    con = sqlite3.connect(f"file:{sqlite_path.resolve().as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        tables = ("teams", "users", "assets", "events", "complaints", "orders", "agent_log")
        data: dict[str, list[dict[str, Any]]] = {}
        for table in tables:
            data[table] = [dict(r) for r in con.execute(f"SELECT * FROM {table}")]
        return data
    finally:
        con.close()


def _detect_source_anomalies(raw: Mapping[str, list[dict[str, Any]]], uploads_dir: Path) -> dict[str, Any]:
    errors: list[str] = []

    team_names = set()
    for row in raw["teams"]:
        name = row["name"]
        if name in team_names:
            errors.append(f"Duplicate team name: {name!r}")
        team_names.add(name)

    usernames: set[str] = set()
    user_ids: set[int] = set()
    for row in raw["users"]:
        uid = int(row["id"])
        uname = str(row["username"]).strip().lower()
        if uid in user_ids:
            errors.append(f"Duplicate users.id: {uid}")
        if uname in usernames:
            errors.append(f"Duplicate normalized username: {uname!r}")
        user_ids.add(uid)
        usernames.add(uname)
        if row["team"] is not None and row["team"] not in team_names:
            errors.append(f"Orphan users.team reference on users.id={uid}: {row['team']!r}")
        if row["role"] not in _ROLE_MAP:
            errors.append(f"Unsupported users.role on users.id={uid}: {row['role']!r}")

    asset_ids: set[str] = set()
    for row in raw["assets"]:
        aid = row["id"]
        if aid in asset_ids:
            errors.append(f"Duplicate asset_id: {aid!r}")
        asset_ids.add(aid)
        if not str(row["type"] or "").strip().lower() in risk._ASSET_TYPE_ALIASES:
            errors.append(f"Unknown asset type on {aid}: {row['type']!r}")
        try:
            risk.convert_condition_rating(int(row["condition"]), from_scale=risk.CONDITION_SCALE_LEGACY, to_scale=risk.CONDITION_SCALE_CANONICAL)
        except ValueError as exc:
            errors.append(f"Invalid condition rating on asset {aid}: {exc}")

    complaint_ids: set[int] = set()
    missing_attachments: list[dict[str, Any]] = []
    invalid_coordinates: list[dict[str, Any]] = []
    for row in raw["complaints"]:
        cid = int(row["id"])
        if cid in complaint_ids:
            errors.append(f"Duplicate complaints.id: {cid}")
        complaint_ids.add(cid)
        if row["asset_id"] not in asset_ids:
            errors.append(f"Orphan complaint asset reference complaints.id={cid}: {row['asset_id']!r}")
        if row["user_id"] is not None and int(row["user_id"]) not in user_ids:
            errors.append(f"Orphan complaint user reference complaints.id={cid}: {row['user_id']!r}")
        has_lat = row["lat"] is not None and row["lat"] != ""
        has_lng = row["lng"] is not None and row["lng"] != ""
        if has_lat != has_lng:
            err = f"Partial GPS coordinates on complaints.id={cid}: lat={row['lat']!r}, lng={row['lng']!r}"
            errors.append(err)
            invalid_coordinates.append({"entity": "complaint", "id": cid, "error": err})
        elif has_lat and has_lng:
            try:
                build_geojson_point(row["lng"], row["lat"])
            except MigrationValidationError as exc:
                errors.append(f"Invalid GeoJSON coordinate on complaints.id={cid}: {exc}")
                invalid_coordinates.append({"entity": "complaint", "id": cid, "error": str(exc)})
        photo_name = row.get("photo")
        if photo_name:
            photo_path = uploads_dir / str(photo_name)
            if not photo_path.is_file() or photo_path.stat().st_size == 0:
                err = f"Missing attachment file for complaints.id={cid}: {photo_name}"
                errors.append(err)
                missing_attachments.append({"entity": "complaint", "id": cid, "filename": photo_name})

    order_ids: set[int] = set()
    active_std_by_asset: dict[str, list[int]] = {}
    for row in raw["orders"]:
        oid = int(row["id"])
        if oid in order_ids:
            errors.append(f"Duplicate orders.id: {oid}")
        order_ids.add(oid)
        if row["asset_id"] not in asset_ids:
            errors.append(f"Orphan work order asset reference orders.id={oid}: {row['asset_id']!r}")
        if row["team"] is not None and row["team"] not in team_names:
            errors.append(f"Orphan work order team reference orders.id={oid}: {row['team']!r}")
        photo_name = row.get("photo")
        if photo_name:
            photo_path = uploads_dir / str(photo_name)
            if not photo_path.is_file() or photo_path.stat().st_size == 0:
                err = f"Missing attachment file for orders.id={oid}: {photo_name}"
                errors.append(err)
                missing_attachments.append({"entity": "work_order", "id": oid, "filename": photo_name})
        status = _ORDER_STATUS_MAP.get(row["status"])
        if status is None:
            errors.append(f"Unsupported orders.status on orders.id={oid}: {row['status']!r}")
        elif status != "closed" and row["kind"] != risk.MAKE_SAFE_KIND:
            active_std_by_asset.setdefault(row["asset_id"], []).append(oid)

    duplicate_active_orders = {aid: oids for aid, oids in active_std_by_asset.items() if len(oids) > 1}
    for aid, oids in duplicate_active_orders.items():
        errors.append(f"Multiple active standard work orders for asset {aid}: {oids}")

    for row in raw["events"]:
        if row["asset_id"] not in asset_ids:
            errors.append(f"Orphan event asset reference events.id={row['id']}: {row['asset_id']!r}")

    return {
        "errors": errors,
        "missing_attachments": missing_attachments,
        "invalid_coordinates": invalid_coordinates,
        "duplicate_active_orders": duplicate_active_orders,
    }


def _compute_baseline_and_parity(
    raw_assets: list[dict[str, Any]],
    asset_docs: list[dict[str, Any]],
    raw_failures_by_asset: dict[str, list[date]],
    raw_complaints_by_asset: dict[str, list[date]],
    mongo_failures_by_asset: dict[str, list[dict[str, Any]]],
    mongo_complaints_by_asset: dict[str, list[dict[str, Any]]],
    ref_date: date,
) -> tuple[list[dict[str, Any]], bool]:
    raw_map = {r["id"]: r for r in raw_assets}
    parity_rows: list[dict[str, Any]] = []
    all_matched = True

    for a_doc in sorted(asset_docs, key=lambda d: d["asset_id"]):
        aid = a_doc["asset_id"]
        raw_asset = raw_map[aid]
        base = risk.score(
            raw_asset,
            raw_failures_by_asset.get(aid, []),
            raw_complaints_by_asset.get(aid, []),
            today=ref_date,
            condition_scale=risk.CONDITION_SCALE_LEGACY,
        )
        mig = risk.score(
            a_doc,
            mongo_failures_by_asset.get(aid, []),
            mongo_complaints_by_asset.get(aid, []),
            today=ref_date,
            condition_scale=risk.CONDITION_SCALE_CANONICAL,
        )
        matched = (
            base["score"] == mig["score"]
            and base["band"] == mig["band"]
            and base["recurring"] == mig["recurring"]
            and base["recurrence_rule_matched"] == mig["recurrence_rule_matched"]
            and base["criticality_floor_applied"] == mig["criticality_floor_applied"]
            and base["raw_weighted_score"] == mig["raw_weighted_score"]
        )
        if not matched:
            all_matched = False
        parity_rows.append(
            {
                "asset_id": aid,
                "sqlite_condition": int(raw_asset["condition"]),
                "mongo_condition_rating": int(a_doc["condition_rating"]),
                "baseline_score": base["score"],
                "migrated_score": mig["score"],
                "baseline_band": base["band"],
                "migrated_band": mig["band"],
                "recurrence_rule_matched": mig["recurrence_rule_matched"],
                "criticality_floor_applied": mig["criticality_floor_applied"],
                "exact_parity": matched,
                "baseline_result": base,
                "migrated_result": mig,
            }
        )

    return parity_rows, all_matched


def build_sqlite_migration_plan(
    *,
    sqlite_path: Path = DEFAULT_SQLITE_PATH,
    uploads_dir: Path = DEFAULT_UPLOADS_DIR,
    batch_id: str | None = None,
    reference_date: date | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Extracts SQLite operational state, transforms to strict MongoDB docs, and validates everything."""
    resolved_sqlite = Path(sqlite_path)
    resolved_uploads = Path(uploads_dir)
    now_dt = parse_utc_datetime(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    ref_date = reference_date or now_dt.date()
    effective_batch = batch_id or f"sqlite-baseline-{now_dt.strftime('%Y%m%dT%H%M%SZ')}"

    raw = _extract_sqlite_snapshot(resolved_sqlite)
    sqlite_sha256, sqlite_bytes = compute_sha256(resolved_sqlite)

    anomalies = _detect_source_anomalies(raw, resolved_uploads)
    validation_errors = list(anomalies["errors"])

    schemas = mongo.build_collection_schemas()

    # Pre-fail safely if structural orphans / duplicates / missing files exist
    if validation_errors:
        return {
            "batch_id": effective_batch,
            "source": "sqlite",
            "sqlite_path": str(resolved_sqlite),
            "sqlite_sha256": sqlite_sha256,
            "sqlite_bytes": sqlite_bytes,
            "generated_at": now_dt.isoformat(),
            "documents": {c: [] for c in mongo.ALL_COLLECTIONS},
            "binary_uploads": [],
            "validation": {
                "passed": False,
                "errors": validation_errors,
                "missing_attachments": anomalies["missing_attachments"],
                "invalid_coordinates": anomalies["invalid_coordinates"],
                "duplicate_active_orders": anomalies["duplicate_active_orders"],
                "schema_errors": {},
                "condition_transformations": [],
                "coordinate_checks": [],
                "risk_parity": {"all_matched": False, "sl_014": None, "assets": []},
            },
            "manifest": {},
        }

    # Build lookup structures cleanly sorted by primary keys for determinism
    sorted_teams = sorted(raw["teams"], key=lambda t: t["name"])
    sorted_users = sorted(raw["users"], key=lambda u: int(u["id"]))
    sorted_assets = sorted(raw["assets"], key=lambda a: a["id"])
    sorted_complaints = sorted(raw["complaints"], key=lambda c: int(c["id"]))
    sorted_orders = sorted(raw["orders"], key=lambda o: int(o["id"]))
    sorted_events = sorted(raw["events"], key=lambda e: int(e["id"]))
    sorted_agent_logs = sorted(raw["agent_log"], key=lambda l: int(l["id"]))

    team_by_name = {t["name"]: t for t in sorted_teams}
    user_id_by_sqlite_id = {int(u["id"]): format_business_id("USR", int(u["id"]), 5) for u in sorted_users}
    supervisor_uid = next(
        (user_id_by_sqlite_id[int(u["id"])] for u in sorted_users if u["role"] == "employee"),
        None,
    )
    tech_uid_by_team: dict[str, str] = {}
    for u in sorted_users:
        if u["role"] == "technician" and u["team"]:
            tech_uid_by_team.setdefault(u["team"], user_id_by_sqlite_id[int(u["id"])])

    active_order_count_by_team: dict[str, int] = {}
    open_order_by_asset: dict[str, dict[str, Any]] = {}
    for o in sorted_orders:
        if o["status"] != "closed":
            open_order_by_asset[o["asset_id"]] = o
            if o["team"] and o["status"] == "assigned":
                active_order_count_by_team[o["team"]] = active_order_count_by_team.get(o["team"], 0) + 1

    # 1. Users (all 10 preserved; verification accounts preserved as disabled)
    user_docs: list[dict[str, Any]] = []
    identifier_mappings: dict[str, list[dict[str, Any]]] = {"users": [], "assets": [], "complaints": [], "work_orders": []}
    for u in sorted_users:
        uid = int(u["id"])
        user_biz_id = user_id_by_sqlite_id[uid]
        team_info = team_by_name.get(u["team"]) if u["team"] else None
        is_verify = is_verification_username(u["username"])
        canonical_role = _ROLE_MAP[u["role"]]
        skills = [_normalize_skill_token(team_info["skill"])] if team_info else []
        capacity = int(team_info["capacity"]) if team_info else 0
        assigned_areas = ["ALL"] if canonical_role in ("admin", "super_admin") else [DEFAULT_AREA_ID]
        user_doc = {
            "user_id": user_biz_id,
            "legacy_user_id": uid,
            "username": str(u["username"]).strip().lower(),
            "full_name": str(u["name"]).strip(),
            "password_hash": str(u["password_hash"]),
            "role": canonical_role,
            "source_role": str(u["role"]),
            "status": "disabled" if is_verify else "active",
            "is_verification_account": is_verify,
            "supervisor_id": supervisor_uid if canonical_role == "technician" else None,
            "assigned_area_ids": assigned_areas,
            "skills": skills,
            "availability_status": "off_duty" if is_verify else "available",
            "workload_capacity": capacity,
            "active_order_count": active_order_count_by_team.get(u["team"] or "", 0) if canonical_role == "technician" else 0,
            "legacy_team_name": u["team"],
            "created_by": "SQLITE_MIGRATION",
            "created_at": now_dt,
            "updated_at": now_dt,
            "migration_batch_id": effective_batch,
            "migration_source": "sqlite",
        }
        user_docs.append(user_doc)
        identifier_mappings["users"].append(
            {
                "legacy_user_id": uid,
                "user_id": user_biz_id,
                "username": user_doc["username"],
                "role": canonical_role,
                "status": user_doc["status"],
                "password_hash_preserved": bool(user_doc["password_hash"]),
            }
        )

    # Pre-build asset geo points cleanly so Area centroid uses verified asset geometry
    asset_geo_map: dict[str, dict[str, Any]] = {}
    raw_asset_by_id = {a["id"]: a for a in sorted_assets}
    for a in sorted_assets:
        lat, lng = service.to_geo(a["map_x"], a["map_y"])
        asset_geo_map[a["id"]] = build_geojson_point(lng, lat)

    # 2. Areas (synthesizes AREA-WARD-DEMO + preserves all 5 teams catalog)
    legacy_teams_catalog = [
        {
            "legacy_team_name": t["name"],
            "skill": t["skill"],
            "canonical_skill": _normalize_skill_token(t["skill"]),
            "capacity": int(t["capacity"]),
            "member_user_ids": [
                user_id_by_sqlite_id[int(u["id"])] for u in sorted_users if u["team"] == t["name"]
            ],
        }
        for t in sorted_teams
    ]
    area_center = _asset_centroid([{"location": pt} for pt in asset_geo_map.values()])
    area_doc: dict[str, Any] = {
        "area_id": DEFAULT_AREA_ID,
        "ward_code": DEFAULT_WARD_LABEL,
        "name": "WardSense Operational Demo Ward (Synthetic Grid)",
        "center": area_center,
        "dispatch_radius_meters": 5000,
        "supervisor_ids": [supervisor_uid] if supervisor_uid else [],
        "technician_ids": sorted(tech_uid_by_team.values()),
        "legacy_teams": legacy_teams_catalog,
        "active": True,
        "updated_at": now_dt,
        "migration_batch_id": effective_batch,
        "migration_source": "sqlite",
    }
    area_docs = [area_doc]

    # 3. Classify SQLite events -> inspections, confirmed failures, patch repairs, and full 57-row timeline
    maintenance_seq = 0
    failure_seq = 0
    inspection_seq = 0
    maint_docs: list[dict[str, Any]] = []
    insp_docs: list[dict[str, Any]] = []
    insp_id_by_event: dict[int, str] = {}
    fail_id_by_event: dict[int, str] = {}
    maint_id_by_event: dict[int, str] = {}

    repair_dates_by_asset: dict[str, list[date]] = {}
    for ev in sorted_events:
        if ev["kind"] == "maintenance":
            repair_dates_by_asset.setdefault(ev["asset_id"], []).append(date.fromisoformat(ev["on_date"]))

    actor_name_to_uid = {u["name"]: user_id_by_sqlite_id[int(u["id"])] for u in sorted_users}

    for ev in sorted_events:
        ev_id = int(ev["id"])
        aid = ev["asset_id"]
        ev_dt = parse_utc_datetime(ev["on_date"])
        actor_uid = actor_name_to_uid.get(ev["actor"], "SYSTEM")
        if ev["kind"] == "inspection":
            inspection_seq += 1
            insp_id = format_business_id("INSP", inspection_seq, 5)
            insp_id_by_event[ev_id] = insp_id
            raw_asset = raw_asset_by_id[aid]
            m_cond = _COND_RE.search(str(ev["text"] or ""))
            legacy_cond = int(m_cond.group(1)) if m_cond else int(raw_asset["condition"])
            converted_cond = risk.convert_condition_rating(
                legacy_cond,
                from_scale=risk.CONDITION_SCALE_LEGACY,
                to_scale=risk.CONDITION_SCALE_CANONICAL,
            )
            interval_days = int(risk.TYPES[raw_asset["type"]][0])
            insp_docs.append(
                {
                    "inspection_id": insp_id,
                    "legacy_event_id": ev_id,
                    "asset_id": aid,
                    "area_id": DEFAULT_AREA_ID,
                    "inspector_id": actor_uid,
                    "work_order_id": None,
                    "inspection_date": ev_dt,
                    "raw_notes": str(ev["text"]),
                    "structured_findings": None,
                    "condition_rating": converted_cond,
                    "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
                    "legacy_sqlite_condition": legacy_cond,
                    "legacy_condition_scale": risk.CONDITION_SCALE_LEGACY,
                    "inspection_status": "follow_up_required" if converted_cond >= 4 else "completed",
                    "next_inspection_due": ev_dt + timedelta(days=interval_days),
                    "photo_attachment_ids": [],
                    "created_at": ev_dt,
                    "migration_batch_id": effective_batch,
                    "migration_source": "sqlite",
                }
            )
        elif ev["kind"] == "failure":
            maintenance_seq += 1
            failure_seq += 1
            mnt_id = format_business_id("MNT", maintenance_seq, 5)
            fail_id = format_business_id("FAIL", failure_seq, 5)
            fail_id_by_event[ev_id] = fail_id
            ev_d = date.fromisoformat(ev["on_date"])
            later_repairs = [d for d in repair_dates_by_asset.get(aid, []) if d >= ev_d]
            resolved_d = min(later_repairs) if later_repairs else None
            maint_docs.append(
                {
                    "maintenance_id": mnt_id,
                    "failure_id": fail_id,
                    "legacy_event_id": ev_id,
                    "asset_id": aid,
                    "area_id": DEFAULT_AREA_ID,
                    "record_type": "confirmed_failure",
                    "work_order_id": None,
                    "occurred_at": ev_dt,
                    "reported_by": actor_uid,
                    "confirmed_by": actor_uid,
                    "source_type": "seeded_test_scenario",
                    "source_ref_id": None,
                    "failure_category": "operational_failure",
                    "severity": "major",
                    "safety_hazard": False,
                    "failure_status": "resolved" if resolved_d is not None else "open",
                    "counts_toward_recurrence": True,
                    "resolved_by_work_order_id": None,
                    "resolved_at": parse_utc_datetime(resolved_d) if resolved_d is not None else None,
                    "summary": str(ev["text"]),
                    "migration_batch_id": effective_batch,
                    "migration_source": "sqlite",
                }
            )
        elif ev["kind"] == "maintenance":
            maintenance_seq += 1
            mnt_id = format_business_id("MNT", maintenance_seq, 5)
            maint_id_by_event[ev_id] = mnt_id
            # Omit failure_id on non-failure rows so sparse unique index skips them cleanly in MongoDB
            maint_docs.append(
                {
                    "maintenance_id": mnt_id,
                    "legacy_event_id": ev_id,
                    "asset_id": aid,
                    "area_id": DEFAULT_AREA_ID,
                    "record_type": "repair",
                    "work_order_id": None,
                    "occurred_at": ev_dt,
                    "reported_by": actor_uid,
                    "confirmed_by": actor_uid,
                    "source_type": "seeded_test_scenario",
                    "source_ref_id": None,
                    "failure_category": None,
                    "severity": None,
                    "safety_hazard": False,
                    "failure_status": None,
                    "counts_toward_recurrence": False,
                    "resolved_by_work_order_id": None,
                    "resolved_at": ev_dt,
                    "summary": str(ev["text"]),
                    "migration_batch_id": effective_batch,
                    "migration_source": "sqlite",
                }
            )

    # 4. Attachments & Complaint Binary Metadata
    attachment_seq = 0
    attachment_docs: list[dict[str, Any]] = []
    binary_uploads: list[dict[str, Any]] = []
    att_id_by_complaint: dict[int, str] = {}

    for c in sorted_complaints:
        cid = int(c["id"])
        photo_name = c.get("photo")
        if not photo_name:
            continue
        attachment_seq += 1
        att_id = format_business_id("ATT", attachment_seq, 5)
        att_id_by_complaint[cid] = att_id
        photo_path = resolved_uploads / str(photo_name)
        file_sha, file_size = compute_sha256(photo_path)
        uploader_uid = user_id_by_sqlite_id.get(int(c["user_id"]), "USR-00001") if c["user_id"] is not None else "SYSTEM"
        cmp_id = format_business_id("CMP", cid, 6)
        uploaded_dt = parse_utc_datetime(c["created_on"])
        attachment_docs.append(
            {
                "attachment_id": att_id,
                "storage_key": str(photo_name),
                "storage_backend": "gridfs",
                "entity_type": "complaint",
                "entity_id": cmp_id,
                "asset_id": c["asset_id"],
                "area_id": DEFAULT_AREA_ID,
                "photo_role": "before_complaint",
                "mime_type": "image/jpeg",
                "size_bytes": file_size,
                "sha256": file_sha,
                "uploaded_by": uploader_uid,
                "uploaded_at": uploaded_dt,
                "migration_batch_id": effective_batch,
                "migration_source": "sqlite",
            }
        )
        binary_uploads.append(
            {
                "attachment_id": att_id,
                "filename": str(photo_name),
                "source_path": str(photo_path),
                "sha256": file_sha,
                "size_bytes": file_size,
                "mime_type": "image/jpeg",
                "migration_batch_id": effective_batch,
            }
        )

    # 5. Complaints (all 15 preserved with coordinate provenance)
    complaint_docs: list[dict[str, Any]] = []
    complaint_lookup_by_asset: dict[str, list[dict[str, Any]]] = {}
    coordinate_checks: list[dict[str, Any]] = []

    for c in sorted_complaints:
        cid = int(c["id"])
        cmp_id = format_business_id("CMP", cid, 6)
        aid = c["asset_id"]
        asset_row = raw_asset_by_id[aid]
        linked_wo = open_order_by_asset.get(aid)
        linked_wo_id = format_business_id("WO", int(linked_wo["id"]), 5) if linked_wo else None
        resolved_dt = parse_utc_datetime(c["resolved_on"]) if c.get("resolved_on") else None
        if resolved_dt is not None:
            cmp_status = "resolved"
        elif linked_wo_id and linked_wo["status"] == "review":
            cmp_status = "under_review"
        elif linked_wo_id and linked_wo["status"] == "assigned":
            cmp_status = "in_progress"
        else:
            cmp_status = "open"

        ai_urg_raw = str(c.get("ai_urgency") or "").strip().lower()
        ai_urg = ai_urg_raw if ai_urg_raw in ("low", "medium", "high") else None

        doc: dict[str, Any] = {
            "complaint_id": cmp_id,
            "legacy_complaint_id": cid,
            "legacy_complaint_code": f"C-{cid}",
            "citizen_id": user_id_by_sqlite_id[int(c["user_id"])] if c["user_id"] is not None else "USR-00001",
            "asset_id": aid,
            "area_id": DEFAULT_AREA_ID,
            "location_name": asset_row["place"],
            "ward": DEFAULT_WARD_LABEL,
            "description": str(c["text"]),
            "category": c.get("ai_category"),
            "ai_urgency": ai_urg,
            "matching_confidence": 1.0,
            "match_review_required": False,
            "safety_hazard": False,
            "duplicate_of_complaint_id": None,
            "canonical_complaint_id": cmp_id,
            "linked_work_order_id": linked_wo_id,
            "photo_attachment_ids": [att_id_by_complaint[cid]] if cid in att_id_by_complaint else [],
            "legacy_photo_key": c.get("photo"),
            "status": cmp_status,
            "migration_warnings": [],
            "reported_at": parse_utc_datetime(c["created_on"]),
            "resolved_at": resolved_dt,
            "migration_batch_id": effective_batch,
            "migration_source": "sqlite",
        }

        if c["lat"] is not None and c["lng"] is not None:
            point = build_geojson_point(c["lng"], c["lat"])
            doc["location"] = point
            doc["coordinate_provenance"] = "citizen_gps"
            coordinate_checks.append(
                {
                    "entity": "complaint",
                    "id": cmp_id,
                    "provenance": "citizen_gps",
                    "coordinates": point["coordinates"],
                    "valid": True,
                }
            )
        else:
            # Omit location field when GPS was not captured so sparse 2dsphere index skips it cleanly
            doc["coordinate_provenance"] = "missing_gps"
            coordinate_checks.append(
                {
                    "entity": "complaint",
                    "id": cmp_id,
                    "provenance": "missing_gps",
                    "coordinates": None,
                    "valid": True,
                }
            )

        complaint_docs.append(doc)
        complaint_lookup_by_asset.setdefault(aid, []).append(
            {"complaint_id": cmp_id, "created_on": c["created_on"], "text": c["text"]}
        )
        identifier_mappings["complaints"].append(
            {
                "legacy_complaint_id": cid,
                "legacy_complaint_code": f"C-{cid}",
                "complaint_id": cmp_id,
                "asset_id": aid,
                "coordinate_provenance": doc["coordinate_provenance"],
            }
        )

    # Build raw & mongo failure/complaint collections per asset for deterministic scoring + parity checks
    raw_failures_by_asset: dict[str, list[date]] = {}
    mongo_failures_by_asset: dict[str, list[dict[str, Any]]] = {}
    for ev in sorted_events:
        if ev["kind"] == "failure":
            raw_failures_by_asset.setdefault(ev["asset_id"], []).append(date.fromisoformat(ev["on_date"]))
    for m_doc in maint_docs:
        if m_doc["record_type"] == "confirmed_failure":
            mongo_failures_by_asset.setdefault(m_doc["asset_id"], []).append(m_doc)

    raw_complaints_by_asset: dict[str, list[date]] = {}
    mongo_complaints_by_asset: dict[str, list[dict[str, Any]]] = {}
    for c in sorted_complaints:
        if c["resolved_on"] is None:
            raw_complaints_by_asset.setdefault(c["asset_id"], []).append(date.fromisoformat(c["created_on"]))
    for c_doc in complaint_docs:
        if c_doc["resolved_at"] is None:
            mongo_complaints_by_asset.setdefault(c_doc["asset_id"], []).append(c_doc)

    # 6. Pre-build Asset Docs (without active_standard_order finalized yet, to score & attach orders)
    asset_docs: list[dict[str, Any]] = []
    condition_transformations: list[dict[str, Any]] = []
    risk_by_asset: dict[str, dict[str, Any]] = {}
    risk_docs: list[dict[str, Any]] = []

    for idx, a in enumerate(sorted_assets, start=1):
        aid = a["id"]
        _, life_years, _, canonical_type = risk._asset_meta(a)
        sqlite_cond = int(a["condition"])
        mongo_cond = risk.convert_condition_rating(
            sqlite_cond,
            from_scale=risk.CONDITION_SCALE_LEGACY,
            to_scale=risk.CONDITION_SCALE_CANONICAL,
        )
        condition_transformations.append(
            {
                "asset_id": aid,
                "sqlite_condition": sqlite_cond,
                "sqlite_scale": risk.CONDITION_SCALE_LEGACY,
                "mongo_condition_rating": mongo_cond,
                "mongo_scale": risk.CONDITION_SCALE_CANONICAL,
            }
        )

        due_d = risk.due_date(a) or ref_date
        geo_pt = asset_geo_map[aid]
        coordinate_checks.append(
            {
                "entity": "asset",
                "id": aid,
                "provenance": "synthetic_grid",
                "coordinates": geo_pt["coordinates"],
                "valid": True,
            }
        )

        # Construct candidate asset dict with canonical condition scale
        candidate_asset = {
            "asset_id": aid,
            "asset_type": canonical_type,
            "poc_deep_focus": canonical_type in risk.POC_DEEP_FOCUS_TYPES,
            "asset_name": str(a["name"]),
            "location_name": str(a["place"]),
            "ward": DEFAULT_WARD_LABEL,
            "area_id": DEFAULT_AREA_ID,
            "location": geo_pt,
            "coordinate_provenance": "synthetic_grid",
            "legacy_map_x": int(a["map_x"]),
            "legacy_map_y": int(a["map_y"]),
            "installed_on": parse_utc_datetime(a["installed_on"]),
            "replaced_on": parse_utc_datetime(a["replaced_on"]) if a.get("replaced_on") else None,
            "expected_life_years": int(round(life_years)),
            "criticality": int(a["criticality"]),
            "exposed_location": bool(a["exposed"]),
            "location_risk_factor": 1.0 if a["exposed"] else 0.0,
            "status": "active",
            "condition_rating": mongo_cond,
            "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
            "legacy_sqlite_condition": sqlite_cond,
            "legacy_condition_scale": risk.CONDITION_SCALE_LEGACY,
            "last_inspected_at": parse_utc_datetime(a["last_inspected"]),
            "next_inspection_due": parse_utc_datetime(due_d),
            "open_make_safe_count": 0,
            "created_at": parse_utc_datetime(a["installed_on"]),
            "updated_at": now_dt,
            "migration_batch_id": effective_batch,
            "migration_source": "sqlite",
        }
        r = risk.score(
            candidate_asset,
            mongo_failures_by_asset.get(aid, []),
            mongo_complaints_by_asset.get(aid, []),
            today=ref_date,
            condition_scale=risk.CONDITION_SCALE_CANONICAL,
        )
        risk_by_asset[aid] = r
        top_factors = sorted(r["factors"], key=lambda f: -f["contribution"])[:2]
        explanation = f"{r['band']} risk ({r['score']}/100): " + ", ".join(
            f"{f['label']}={f['contribution']}" for f in top_factors
        )
        candidate_asset["latest_risk"] = {
            "score": int(r["score"]),
            "band": r["band"],
            "recurring_failure": bool(r["recurring"]),
            "criticality_floor_applied": bool(r["criticality_floor_applied"]),
            "calculated_at": now_dt,
            "explanation": explanation,
        }
        candidate_asset["active_standard_order"] = None
        asset_docs.append(candidate_asset)
        identifier_mappings["assets"].append(
            {
                "asset_id": aid,
                "asset_type": canonical_type,
                "condition_rating": mongo_cond,
                "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
                "coordinate_provenance": "synthetic_grid",
            }
        )

        rs_id = format_business_id("RS", idx, 5)
        factors_norm = {f["key"]: float(f["normalized"]) for f in r["factors"]}
        risk_docs.append(
            {
                "risk_score_id": rs_id,
                "asset_id": aid,
                "trigger_type": "manual",
                "snapshot_source": "sqlite_migration",
                "calculated_at": now_dt,
                "risk_score": int(r["score"]),
                "raw_weighted_score": int(r["raw_score"]),
                "risk_band": r["band"],
                "weights_used": dict(r["weights"]),
                "factors_norm": factors_norm,
                "recurring_failure_flag": bool(r["recurring"]),
                "recurring_rule_matched": r["recurrence_rule_matched"],
                "criticality_floor_applied": bool(r["criticality_floor_applied"]),
                "explanation": explanation,
                "migration_batch_id": effective_batch,
                "migration_source": "sqlite",
            }
        )

    # 7. Work Orders (all 8 preserved with canonical WO-00001 + unique legacy_order_id)
    work_order_docs: list[dict[str, Any]] = []
    asset_doc_by_id = {d["asset_id"]: d for d in asset_docs}
    for o in sorted_orders:
        oid = int(o["id"])
        aid = o["asset_id"]
        wo_id = format_business_id("WO", oid, 5)
        wo_type = _map_order_type(o["kind"])
        wo_status = _ORDER_STATUS_MAP[o["status"]]
        is_std_active = (wo_status != "closed") and (wo_type != "make_safe")
        r = risk_by_asset[aid]
        created_dt = parse_utc_datetime(o["created_on"])
        due_dt = parse_utc_datetime(o["due_on"])
        closed_dt = parse_utc_datetime(o["closed_on"]) if o.get("closed_on") else None
        is_overdue = (wo_status != "closed") and (due_dt.date() < ref_date)
        needs_supervisor = bool(
            r["band"] in ("High", "Critical") or r["recurring"] or wo_type == "replacement_assessment"
        )
        assignee_uid = tech_uid_by_team.get(o["team"]) if o.get("team") else None
        src_complaints = [
            c["complaint_id"]
            for c in complaint_docs
            if c["asset_id"] == aid and c["reported_at"] <= created_dt
        ]
        wo_doc = {
            "work_order_id": wo_id,
            "legacy_order_id": oid,
            "asset_id": aid,
            "area_id": DEFAULT_AREA_ID,
            "work_order_type": wo_type,
            "legacy_kind": str(o["kind"]),
            "is_active_standard_order": is_std_active,
            "source": _map_order_source(o["source"], wo_type),
            "legacy_source": str(o["source"]),
            "source_complaint_ids": src_complaints,
            "priority": r["band"],
            "risk_score_at_creation": int(r["score"]),
            "risk_band_at_creation": r["band"],
            "reason": str(o["reason"]),
            "safety_hazard": wo_type == "make_safe",
            "escalated": bool(o["escalated"]),
            "is_overdue": is_overdue,
            "status": wo_status,
            "assignee_id": assignee_uid,
            "supervisor_id": supervisor_uid,
            "legacy_team_name": o.get("team"),
            "assignment_override": None,
            "progress_updates": [],
            "completion_evidence": None,
            "verification": {
                "supervisor_approval_required": needs_supervisor,
                "decision": None,
                "verified_by": None,
                "verified_at": None,
                "comment": o.get("note"),
                "asset_replaced": False,
                "asset_retired": False,
                "legacy_resolution_evidence_type": None,
            },
            "rejection_history": [],
            "legacy_superseded_open": False,
            "geo_assignment_mismatch": False,
            "migration_warnings": [],
            "created_at": created_dt,
            "due_date": due_dt,
            "resolved_at": closed_dt,
            "migration_batch_id": effective_batch,
            "migration_source": "sqlite",
        }
        work_order_docs.append(wo_doc)
        if is_std_active:
            asset_doc_by_id[aid]["active_standard_order"] = {
                "work_order_id": wo_id,
                "legacy_order_id": oid,
                "work_order_type": wo_type,
                "status": wo_status,
                "due_date": due_dt,
                "escalated": bool(o["escalated"]),
            }
        identifier_mappings["work_orders"].append(
            {
                "legacy_order_id": oid,
                "work_order_id": wo_id,
                "asset_id": aid,
                "work_order_type": wo_type,
                "is_active_standard_order": is_std_active,
            }
        )

    # 8. Asset Events (all 57 preserved 1:1)
    asset_event_docs: list[dict[str, Any]] = []
    for seq_idx, ev in enumerate(sorted_events, start=1):
        ev_id = int(ev["id"])
        ev_type, ev_ref = _map_event_type_and_ref(
            ev,
            insp_id_by_event=insp_id_by_event,
            fail_id_by_event=fail_id_by_event,
            maint_id_by_event=maint_id_by_event,
            complaint_ids_by_asset=complaint_lookup_by_asset,
            order_ids={int(o["id"]) for o in sorted_orders},
        )
        asset_event_docs.append(
            {
                "history_id": format_business_id("HIST", seq_idx, 5),
                "legacy_event_id": ev_id,
                "legacy_event_kind": str(ev["kind"]),
                "asset_id": ev["asset_id"],
                "area_id": DEFAULT_AREA_ID,
                "event_type": ev_type,
                "event_ref": ev_ref,
                "actor_id": actor_name_to_uid.get(ev["actor"], "SYSTEM"),
                "actor_name": str(ev["actor"]),
                "timestamp": parse_utc_datetime(ev["on_date"]),
                "summary": str(ev["text"]),
                "migration_batch_id": effective_batch,
                "migration_source": "sqlite",
            }
        )

    # 9. Agent Logs (all 16 preserved)
    agent_log_docs = [
        {
            "agent_log_id": format_business_id("AGL", int(row["id"]), 5),
            "legacy_agent_log_id": int(row["id"]),
            "at": parse_utc_datetime(row["at"]),
            "message": str(row["message"]),
            "context": {"source": "sqlite_agent_log"},
            "migration_batch_id": effective_batch,
            "migration_source": "sqlite",
        }
        for row in sorted_agent_logs
    ]

    # 10. Risk Policies (seed baseline weights & intervals + legacy team config)
    risk_policy_docs = [
        {
            "policy_id": "POLICY-DEFAULT",
            "version": 1,
            "weights": dict(risk.WEIGHTS),
            "bands": {"Low": [0, 24], "Medium": [25, 49], "High": [50, 74], "Critical": [75, 100]},
            "inspection_intervals_days": {
                risk._ASSET_TYPE_ALIASES[k.lower()][1]: int(v[0]) for k, v in risk.TYPES.items()
            },
            "criticality_floor_types": sorted(risk.CRITICALITY_FLOOR_TYPES),
            "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
            "legacy_teams": legacy_teams_catalog,
            "updated_by": "SYSTEM",
            "updated_at": now_dt,
            "migration_batch_id": effective_batch,
            "migration_source": "sqlite",
        }
    ]

    # 11. Audit Logs (record baseline migration trace)
    audit_log_docs = [
        {
            "audit_id": format_business_id("AUD", 1, 5),
            "actor_id": "SYSTEM",
            "actor_role": "system",
            "action": "config_updated",
            "target_type": "system",
            "target_id": effective_batch,
            "area_id": DEFAULT_AREA_ID,
            "reason": "Phase 2A SQLite operational baseline migration manifest prepared.",
            "metadata": {
                "source": "sqlite",
                "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
                "legacy_teams_preserved": len(legacy_teams_catalog),
            },
            "timestamp": now_dt,
            "migration_batch_id": effective_batch,
            "migration_source": "sqlite",
        }
    ]

    # 12. Atomic Counters initialized strictly at or above max migrated numeric IDs
    counter_docs = [
        {"_id": "USR", "seq": len(user_docs)},
        {"_id": "AREA", "seq": len(area_docs)},
        {"_id": "INSP", "seq": inspection_seq},
        {"_id": "CMP", "seq": len(complaint_docs)},
        {"_id": "WO", "seq": len(work_order_docs)},
        {"_id": "RS", "seq": len(risk_docs)},
        {"_id": "MNT", "seq": maintenance_seq},
        {"_id": "FAIL", "seq": failure_seq},
        {"_id": "HIST", "seq": len(asset_event_docs)},
        {"_id": "ATT", "seq": len(attachment_docs)},
        {"_id": "AUD", "seq": len(audit_log_docs)},
        {"_id": "AGL", "seq": len(agent_log_docs)},
    ]

    documents_by_collection: dict[str, list[dict[str, Any]]] = {
        "users": user_docs,
        "areas": area_docs,
        "assets": asset_docs,
        "inspections": insp_docs,
        "complaints": complaint_docs,
        "work_orders": work_order_docs,
        "risk_assessments": risk_docs,
        "maintenance_history": maint_docs,
        "asset_events": asset_event_docs,
        "attachments": attachment_docs,
        "audit_logs": audit_log_docs,
        "risk_policies": risk_policy_docs,
        "agent_logs": agent_log_docs,
        "counters": counter_docs,
    }

    # Validate every generated document strictly against ward/mongo.py $jsonSchema
    schema_errors: dict[str, list[str]] = {}
    for coll_name in mongo.ALL_COLLECTIONS:
        coll_schema = schemas[coll_name]
        errs: list[str] = []
        for idx, doc in enumerate(documents_by_collection[coll_name]):
            errs.extend(validate_document_against_schema(doc, coll_schema, path=f"{coll_name}[{idx}]"))
        if errs:
            schema_errors[coll_name] = errs
            validation_errors.extend(errs)

    # Validate work_orders partial unique index invariant across generated documents
    active_std_counts: dict[str, int] = {}
    legacy_order_ids_seen: set[int] = set()
    for wo in work_order_docs:
        if wo["is_active_standard_order"]:
            active_std_counts[wo["asset_id"]] = active_std_counts.get(wo["asset_id"], 0) + 1
        lid = wo.get("legacy_order_id")
        if lid is not None:
            if lid in legacy_order_ids_seen:
                validation_errors.append(f"Duplicate legacy_order_id generated: {lid}")
            legacy_order_ids_seen.add(lid)
    wo_uniqueness_violations = {aid: cnt for aid, cnt in active_std_counts.items() if cnt > 1}
    if wo_uniqueness_violations:
        validation_errors.append(f"Work order active-standard uniqueness violated: {wo_uniqueness_violations}")

    # Verify Risk-Score Parity across ALL 10 assets (especially SL-014)
    parity_rows, all_parity_matched = _compute_baseline_and_parity(
        sorted_assets,
        asset_docs,
        raw_failures_by_asset,
        raw_complaints_by_asset,
        mongo_failures_by_asset,
        mongo_complaints_by_asset,
        ref_date,
    )
    if not all_parity_matched:
        mismatched = [r["asset_id"] for r in parity_rows if not r["exact_parity"]]
        validation_errors.append(f"Risk-score parity mismatch detected for assets: {mismatched}")

    sl014_parity = next((r for r in parity_rows if r["asset_id"] == "SL-014"), None)
    manifest = {coll: len(documents_by_collection[coll]) for coll in mongo.ALL_COLLECTIONS}

    return {
        "batch_id": effective_batch,
        "source": "sqlite",
        "sqlite_path": str(resolved_sqlite),
        "sqlite_sha256": sqlite_sha256,
        "sqlite_bytes": sqlite_bytes,
        "uploads_dir": str(resolved_uploads),
        "generated_at": now_dt.isoformat(),
        "reference_date": ref_date.isoformat(),
        "documents": documents_by_collection,
        "binary_uploads": binary_uploads,
        "identifier_mappings": identifier_mappings,
        "manifest": manifest,
        "validation": {
            "passed": len(validation_errors) == 0,
            "errors": validation_errors,
            "missing_attachments": anomalies["missing_attachments"],
            "invalid_coordinates": anomalies["invalid_coordinates"],
            "duplicate_active_orders": anomalies["duplicate_active_orders"],
            "wo_uniqueness_valid": len(wo_uniqueness_violations) == 0,
            "schema_errors": schema_errors,
            "schema_validated_collections": len(mongo.ALL_COLLECTIONS),
            "condition_transformations": condition_transformations,
            "coordinate_checks": coordinate_checks,
            "source_totals": {
                "teams": len(sorted_teams),
                "users": len(sorted_users),
                "users_active": sum(1 for u in user_docs if u["status"] == "active"),
                "users_disabled_verification": sum(1 for u in user_docs if u["status"] == "disabled"),
                "assets": len(sorted_assets),
                "complaints": len(sorted_complaints),
                "work_orders": len(sorted_orders),
                "events": len(sorted_events),
                "agent_logs": len(sorted_agent_logs),
                "attachments": len(binary_uploads),
            },
            "risk_parity": {
                "all_matched": all_parity_matched,
                "sl_014": {
                    k: sl014_parity[k]
                    for k in (
                        "asset_id",
                        "sqlite_condition",
                        "mongo_condition_rating",
                        "baseline_score",
                        "migrated_score",
                        "baseline_band",
                        "migrated_band",
                        "recurrence_rule_matched",
                        "criticality_floor_applied",
                        "exact_parity",
                    )
                }
                if sl014_parity
                else None,
                "assets": [
                    {
                        k: r[k]
                        for k in (
                            "asset_id",
                            "sqlite_condition",
                            "mongo_condition_rating",
                            "baseline_score",
                            "migrated_score",
                            "baseline_band",
                            "migrated_band",
                            "recurrence_rule_matched",
                            "criticality_floor_applied",
                            "exact_parity",
                        )
                    }
                    for r in parity_rows
                ],
            },
        },
    }


def create_sqlite_backup(
    sqlite_path: Path,
    uploads_dir: Path,
    backup_dir: Path,
    *,
    batch_id: str,
) -> dict[str, Any]:
    """Creates a consistent online SQLite backup + uploads archive with SHA-256 manifest & rollback guide."""
    backup_root = Path(backup_dir)
    backup_root.mkdir(parents=True, exist_ok=True)
    db_dest = backup_root / Path(sqlite_path).name

    src_con = sqlite3.connect(f"file:{Path(sqlite_path).resolve().as_posix()}?mode=ro", uri=True)
    dst_con = sqlite3.connect(db_dest)
    try:
        src_con.backup(dst_con)
    finally:
        dst_con.close()
        src_con.close()

    uploads_dest = backup_root / "uploads"
    if Path(uploads_dir).is_dir():
        shutil.copytree(uploads_dir, uploads_dest, dirs_exist_ok=True)
    else:
        uploads_dest.mkdir(parents=True, exist_ok=True)

    checksums: list[dict[str, Any]] = []
    db_sha, db_size = compute_sha256(db_dest)
    checksums.append({"relative_path": db_dest.name, "sha256": db_sha, "size_bytes": db_size})
    for p in sorted(uploads_dest.rglob("*")):
        if p.is_file():
            f_sha, f_size = compute_sha256(p)
            checksums.append(
                {
                    "relative_path": p.relative_to(backup_root).as_posix(),
                    "sha256": f_sha,
                    "size_bytes": f_size,
                }
            )

    manifest_path = backup_root / "manifest.sha256"
    manifest_lines = [f"{item['sha256']}  {item['relative_path']}" for item in checksums]
    manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")

    rollback_path = backup_root / "rollback_instructions.md"
    rollback_path.write_text(
        "\n".join(
            [
                f"# Rollback Instructions — Batch `{batch_id}`",
                "",
                "## 1. Roll back MongoDB batch records only (preserving indexes, counters, and unrelated docs)",
                "Delete only documents stamped with this batch ID across batch-tagged collections:",
                f'- Query filter: `{{"migration_batch_id": "{batch_id}"}}`',
                '- GridFS files: remove matching `fs.files` + `fs.chunks` where `metadata.migration_batch_id == batch_id`.',
                "- **Counters:** `counters` documents are NOT batch-tagged. **Do NOT decrement or reset `counters`** during rollback; monotonically increasing counters with gaps are safe and prevent ID reuse/collisions.",
                "- **Never** delete unrelated documents, existing GridFS files from other sources, or run `dropDatabase()` / `deleteMany({})`.",
                "",
                "## 2. Restore SQLite + Uploads baseline",
                f"- Verify checksums: `Get-FileHash` / `sha256sum -c {manifest_path.name}`",
                f"- Restore `{db_dest.name}` and `uploads/` into `ward-asset-sentinel/data/`.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    return {
        "backup_dir": str(backup_root),
        "db_backup": str(db_dest),
        "uploads_backup": str(uploads_dest),
        "manifest_sha256": str(manifest_path),
        "rollback_instructions": str(rollback_path),
        "files": checksums,
    }


def _sync_gridfs_attachment(
    bucket: Any,
    upload_spec: Mapping[str, Any],
) -> tuple[str, bool]:
    """Idempotently stores an attachment in a GridFS bucket and verifies SHA-256 readback."""
    filename = upload_spec["filename"]
    expected_sha = upload_spec["sha256"]
    existing = bucket.find({"filename": filename, "metadata.sha256": expected_sha})
    first_match = next(iter(existing), None)
    if first_match is not None:
        return str(first_match._id), False

    raw_bytes = Path(upload_spec["source_path"]).read_bytes()
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != expected_sha:
        raise MigrationValidationError(f"Checksum mismatch before GridFS upload for {filename}")

    file_id = bucket.upload_from_stream(
        filename,
        raw_bytes,
        metadata={
            "attachment_id": upload_spec["attachment_id"],
            "sha256": expected_sha,
            "size_bytes": len(raw_bytes),
            "mime_type": upload_spec["mime_type"],
            "migration_batch_id": upload_spec["migration_batch_id"],
        },
    )
    readback = bucket.open_download_stream(file_id).read()
    if hashlib.sha256(readback).hexdigest() != expected_sha or len(readback) != len(raw_bytes):
        raise MigrationValidationError(f"GridFS readback verification failed for {filename} ({file_id})")
    return str(file_id), True


_UPSERT_KEYS: dict[str, tuple[str, ...]] = {
    "risk_policies": ("policy_id",),
    "areas": ("area_id",),
    "users": ("user_id",),
    "attachments": ("attachment_id",),
    "assets": ("asset_id",),
    "inspections": ("inspection_id",),
    "complaints": ("complaint_id",),
    "work_orders": ("work_order_id",),
    "risk_assessments": ("risk_score_id",),
    "maintenance_history": ("maintenance_id",),
    "asset_events": ("history_id",),
    "agent_logs": ("agent_log_id",),
    "audit_logs": ("audit_id",),
}

_APPLY_ORDER = (
    "risk_policies",
    "areas",
    "users",
    "attachments",
    "assets",
    "inspections",
    "complaints",
    "work_orders",
    "risk_assessments",
    "maintenance_history",
    "asset_events",
    "agent_logs",
    "audit_logs",
)


def load_env_file(env_path: Path | None = None, *, environ: dict[str, str] | None = None) -> list[str]:
    """Safely loads key=value pairs from .env without overwriting pre-existing env vars or logging secrets."""
    target = Path(env_path) if env_path is not None else DEFAULT_ENV_PATH
    if not target.is_file():
        return []
    dest = os.environ if environ is None else environ
    loaded_keys: list[str] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if key not in dest:
            dest[key] = val
            loaded_keys.append(key)
    return loaded_keys


def verify_target_schema_ready(db: Any) -> dict[str, Any]:
    """Verifies required collections, strict validators, and indexes exist before any live write."""
    issues: list[str] = []
    existing_collections = set(db.list_collection_names())
    missing_colls = [c for c in mongo.ALL_COLLECTIONS if c not in existing_collections]
    if missing_colls:
        issues.append(f"Missing required collections: {missing_colls}")

    col_meta: dict[str, Mapping[str, Any]] = {}
    if hasattr(db, "list_collections"):
        for info in db.list_collections():
            col_meta[info["name"]] = info

    if col_meta:
        for coll_name in ("users", "work_orders", "assets", "complaints"):
            info = col_meta.get(coll_name)
            if not info:
                continue
            opts = info.get("options", {})
            if opts.get("validationLevel") != "strict" or opts.get("validationAction") != "error":
                issues.append(
                    f"Collection '{coll_name}' must enforce validationLevel='strict' and validationAction='error' "
                    f"(found level={opts.get('validationLevel')!r}, action={opts.get('validationAction')!r})."
                )
        users_schema = (col_meta.get("users", {}).get("options", {}).get("validator") or {}).get("$jsonSchema", {})
        src_roles = users_schema.get("properties", {}).get("source_role", {}).get("enum", [])
        if "employee" not in src_roles:
            issues.append("Collection 'users' validator source_role enum is missing 'employee'.")
        wo_schema = (col_meta.get("work_orders", {}).get("options", {}).get("validator") or {}).get("$jsonSchema", {})
        if "legacy_order_id" not in wo_schema.get("properties", {}):
            issues.append("Collection 'work_orders' validator properties is missing 'legacy_order_id'.")

    expected_indexes = mongo.build_collection_indexes()
    for coll_name, models in expected_indexes.items():
        if coll_name not in existing_collections or not models:
            continue
        coll_obj = db[coll_name]
        if hasattr(coll_obj, "index_information"):
            live_idx = coll_obj.index_information()
            missing_idx = [m.document["name"] for m in models if m.document["name"] not in live_idx]
            if missing_idx:
                issues.append(f"Collection '{coll_name}' missing required indexes: {missing_idx}")

    if issues:
        raise MigrationValidationError(
            "Target MongoDB schema/indexes are missing or outdated. Run --sync-schema explicitly before importing: "
            + "; ".join(issues)
        )
    return {"ready": True, "collections_checked": len(mongo.ALL_COLLECTIONS)}


def rollback_migration_batch(
    db: Any,
    batch_id: str,
    *,
    gridfs_bucket: Any | None = None,
) -> dict[str, Any]:
    """Deletes ONLY records and GridFS files stamped with batch_id; never decrements counters or drops collections."""
    if not batch_id or not str(batch_id).strip():
        raise MigrationValidationError("A non-empty batch_id is required for scoped rollback.")
    bucket = gridfs_bucket
    if bucket is None:
        from gridfs import GridFSBucket

        bucket = GridFSBucket(db)

    deleted_gridfs = 0
    for f in list(bucket.find({"metadata.migration_batch_id": batch_id})):
        bucket.delete(f._id)
        deleted_gridfs += 1

    deleted_counts: dict[str, int] = {}
    for coll in mongo.ALL_COLLECTIONS:
        # Counters are NOT batch-tagged and must stay monotonic (gaps prevent ID reuse/collisions)
        if coll == "counters":
            continue
        res = db[coll].delete_many({"migration_batch_id": batch_id})
        deleted_counts[coll] = int(getattr(res, "deleted_count", 0))

    return {
        "batch_id": batch_id,
        "deleted": deleted_counts,
        "gridfs_deleted": deleted_gridfs,
        "counters_preserved_monotonic": True,
    }


def apply_migration_plan(
    db: Any,
    plan: Mapping[str, Any],
    *,
    gridfs_bucket: Any | None = None,
    verify_schema: bool = True,
) -> dict[str, Any]:
    """Executes an already-validated migration plan idempotently against MongoDB + GridFS.

    Schema synchronization (`--sync-schema`) must be completed separately beforehand; this function
    refuses to write if required collections, strict validators, or indexes are missing.
    """
    if not plan["validation"]["passed"]:
        raise MigrationValidationError(
            "Refusing to apply migration plan with validation errors: "
            + "; ".join(plan["validation"]["errors"][:5])
        )

    if verify_schema:
        verify_target_schema_ready(db)

    bucket = gridfs_bucket
    if bucket is None and plan["binary_uploads"]:
        from gridfs import GridFSBucket

        bucket = GridFSBucket(db)

    gridfs_map: dict[str, str] = {}
    uploaded_files = 0
    reused_files = 0
    for up in plan["binary_uploads"]:
        gridfs_id, was_uploaded = _sync_gridfs_attachment(bucket, up)
        gridfs_map[up["attachment_id"]] = gridfs_id
        if was_uploaded:
            uploaded_files += 1
        else:
            reused_files += 1

    upserted_counts: dict[str, int] = {}
    modified_counts: dict[str, int] = {}
    for coll in _APPLY_ORDER:
        key_fields = _UPSERT_KEYS[coll]
        upserts = 0
        mods = 0
        for doc in plan["documents"][coll]:
            payload = dict(doc)
            if coll == "attachments" and payload["attachment_id"] in gridfs_map:
                payload["gridfs_file_id"] = gridfs_map[payload["attachment_id"]]
            filter_doc = {k: payload[k] for k in key_fields}
            res = db[coll].replace_one(filter_doc, payload, upsert=True)
            if getattr(res, "upserted_id", None) is not None:
                upserts += 1
            elif getattr(res, "modified_count", 0) > 0:
                mods += 1
        upserted_counts[coll] = upserts
        modified_counts[coll] = mods

    counters_updated = 0
    for c_doc in plan["documents"]["counters"]:
        res = db["counters"].update_one(
            {"_id": c_doc["_id"]},
            {"$max": {"seq": int(c_doc["seq"])}},
            upsert=True,
        )
        if getattr(res, "upserted_id", None) is not None or getattr(res, "modified_count", 0) > 0:
            counters_updated += 1

    return {
        "batch_id": plan["batch_id"],
        "dry_run": False,
        "gridfs_uploaded": uploaded_files,
        "gridfs_reused": reused_files,
        "upserted": upserted_counts,
        "modified": modified_counts,
        "counters_updated": counters_updated,
        "manifest": plan["manifest"],
    }


def sanitize_report(plan: Mapping[str, Any], *, execution: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Builds a credential-free, hash-free structured migration report."""
    report = {
        "batch_id": plan["batch_id"],
        "source": plan["source"],
        "sqlite_path": plan["sqlite_path"],
        "sqlite_sha256": plan["sqlite_sha256"],
        "sqlite_bytes": plan["sqlite_bytes"],
        "generated_at": plan["generated_at"],
        "reference_date": plan["reference_date"],
        "dry_run": execution is None,
        "manifest": plan["manifest"],
        "identifier_mappings": plan.get("identifier_mappings", {}),
        "attachments": [
            {
                "attachment_id": u["attachment_id"],
                "filename": u["filename"],
                "size_bytes": u["size_bytes"],
                "sha256": u["sha256"],
            }
            for u in plan.get("binary_uploads", [])
        ],
        "validation": plan["validation"],
    }
    if execution is not None:
        report["execution"] = dict(execution)
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="WardSense Phase 2A SQLite-to-MongoDB Migration Utility")
    parser.add_argument("--dry-run", action="store_true", help="Validate and generate report without writing to MongoDB.")
    parser.add_argument(
        "--sync-schema",
        action="store_true",
        help="Explicitly apply updated validators (collMod) and missing indexes separately without importing data.",
    )
    parser.add_argument("--source", choices=["sqlite", "csv"], default="sqlite", help="Migration source (csv blocked in Phase 2A).")
    parser.add_argument("--report", type=Path, default=None, help="Optional JSON report output file path.")
    parser.add_argument("--batch-id", type=str, default=None, help="Explicit migration batch identifier.")
    parser.add_argument("--sqlite-path", type=Path, default=DEFAULT_SQLITE_PATH, help="Source SQLite database path.")
    parser.add_argument("--uploads-dir", type=Path, default=DEFAULT_UPLOADS_DIR, help="Source uploads directory.")
    parser.add_argument("--backup-dir", type=Path, default=None, help="Optional directory to write online SQLite backup & SHA-256 manifest.")
    parser.add_argument("--db-name", type=str, default=None, help="Optional target MongoDB database override.")
    return parser.parse_args(argv)


def sync_target_schema(
    *,
    db_name: str | None = None,
    environ: Mapping[str, str] | None = None,
    client_factory: Any = None,
) -> dict[str, Any]:
    """
    Applies ward/mongo.py strict validators and indexes strictly to c2_16_wardsense_staging.
    Rejects non-staging environments, production/system DBs, URI mismatches, and placeholders
    before constructing any MongoClient.
    """
    cfg = mongo.resolve_staging_only_config(
        environ,
        db_name=db_name,
        operation="staging schema initialization (--sync-schema)",
    )
    with mongo.MongoManager(cfg, client_factory=client_factory) as mgr:
        ping_info = mgr.ping()
        res = mgr.init_database(update_validators=True, create_indexes=True)
    return {
        "action": "sync_schema",
        "dry_run": False,
        "connection": {"ok": ping_info["ok"], "target": ping_info["target"], "db_name": res["database"]},
        "created_collections": res["created_collections"],
        "updated_collections": res["updated_collections"],
        "indexes_ensured": {k: len(v) for k, v in res["indexes_ensured"].items()},
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.sync_schema:
        if args.dry_run:
            dry_env = dict(os.environ)
            load_env_file(environ=dry_env)
            mongo.validate_staging_dry_run_flags(
                dry_env,
                db_name=args.db_name,
                operation="staging schema initialization (--sync-schema --dry-run)",
            )
            schemas = mongo.build_collection_schemas()
            indexes = mongo.build_collection_indexes()
            payload = {
                "action": "sync_schema",
                "dry_run": True,
                "collections": len(schemas),
                "expected_non_id_indexes": sum(len(v) for v in indexes.values()),
            }
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(payload, indent=2))
            return 0
        load_env_file()
        payload = sync_target_schema(db_name=args.db_name)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(payload, indent=2))
        return 0

    if args.source == "csv":
        payload = {
            "status": "blocked",
            "source": "csv",
            "reason": (
                "C2_16_Synthetic_Dataset/ is excluded from operational migration in Phase 2A. "
                "This path is reserved for a future isolated staging importer after team sign-off."
            ),
        }
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(payload, indent=2))
        return 2

    load_env_file()
    plan = build_sqlite_migration_plan(
        sqlite_path=args.sqlite_path,
        uploads_dir=args.uploads_dir,
        batch_id=args.batch_id,
    )

    backup_info = None
    if args.backup_dir is not None:
        backup_info = create_sqlite_backup(
            args.sqlite_path,
            args.uploads_dir,
            args.backup_dir,
            batch_id=plan["batch_id"],
        )

    execution = None
    if not args.dry_run:
        if not plan["validation"]["passed"]:
            report = sanitize_report(plan)
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(report, indent=2))
            return 1
        cfg = mongo.MongoConfig.from_env(db_name=args.db_name)
        with mongo.MongoManager(cfg) as mgr:
            ping_info = mgr.ping()
            execution = apply_migration_plan(mgr.db, plan)
            execution["connection"] = {"ok": ping_info["ok"], "target": ping_info["target"], "db_name": cfg.db_name}

    report = sanitize_report(plan, execution=execution)
    if backup_info is not None:
        report["backup"] = backup_info

    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, indent=2))
    return 0 if plan["validation"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

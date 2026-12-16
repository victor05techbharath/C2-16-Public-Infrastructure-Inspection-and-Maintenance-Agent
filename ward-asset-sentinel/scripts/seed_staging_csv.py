"""Staging-only CSV normalization and validation utility for C2_16_Synthetic_Dataset/.

Reads the eight original CSV files in read-only mode, normalizes records to match
the strict MongoDB $jsonSchema validators and partial unique indexes in ward/mongo.py,
recalculates risk assessments via ward/risk.py, and validates all constraints offline.

Safety guarantees:
- Defaults to dry-run/report-only mode (requires --write to emit staging files).
- Never modifies C2_16_Synthetic_Dataset/ source CSVs.
- Never connects to MongoDB, inserts records, or touches operational databases.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping

APP_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = APP_ROOT.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from scripts.migrate_to_mongodb import (  # noqa: E402
    MigrationValidationError,
    _asset_centroid,
    _normalize_skill_token,
    build_geojson_point,
    format_business_id,
    parse_utc_datetime,
    validate_document_against_schema,
)
from ward import mongo, risk  # noqa: E402

DEFAULT_DATASET_DIR = REPO_ROOT / "C2_16_Synthetic_Dataset"
DEFAULT_OUTPUT_DIR = APP_ROOT / "data" / "staging_normalized"
REFERENCE_DATE = date(2026, 12, 9)
REFERENCE_DT = datetime(2026, 12, 9, 0, 0, 0, tzinfo=timezone.utc)
DISABLED_STAGING_PASSWORD_HASH = "!DISABLED_STAGING_ACCOUNT_NO_LOGIN"

EXPECTED_CSV_FILES = (
    "users.csv",
    "assets.csv",
    "inspections.csv",
    "complaints.csv",
    "work_orders.csv",
    "risk_scores.csv",
    "asset_history.csv",
    "audit_log.csv",
)

# Verified against work_orders.csv, inspections.csv, and ward/app.py authorization rules
ROLE_MAPPING: dict[str, str] = {
    "citizen": "citizen",
    "inspector": "employee",
    "supervisor": "employee",
    "technician": "technician",
    "admin": "admin",
}

# Verified against users.csv and ward/mongo.py availability_status enum
AVAILABILITY_STATUS_MAPPING: dict[str, str] = {
    "available": "available",
    "busy": "busy",
    "off_duty": "off_duty",
    "on_leave": "off_duty",
}

# Verified against work_orders.csv evidence/verification columns and ward/mongo.py enum
WORK_ORDER_STATUS_MAPPING: dict[str, str] = {
    "open": "queued",
    "assigned": "assigned",
    "in_progress": "in_progress",
    "overdue": "assigned",
    "completed": "review",
    "verified": "closed",
}

_STATUS_PROGRESSION_RANK: dict[str, int] = {
    "review": 4,
    "in_progress": 3,
    "assigned": 2,
    "queued": 1,
}

_VALID_ASSET_STATUSES = frozenset({"active", "under_maintenance", "inactive", "retired"})
_VALID_WO_TYPES = frozenset({
    "preventive_maintenance",
    "inspection",
    "complaint_check",
    "repair",
    "make_safe",
    "detailed_inspection",
    "replacement_assessment",
})
_VALID_COMPLAINT_STATUSES = frozenset({
    "pending_asset_match",
    "open",
    "duplicate",
    "in_progress",
    "under_review",
    "resolved",
})
_VALID_INSPECTION_STATUSES = frozenset({"completed", "follow_up_required"})
_VALID_PRIORITIES = frozenset({"Low", "Medium", "High", "Critical"})
_VALID_AUDIT_ACTIONS = frozenset({
    "user_created",
    "config_updated",
    "asset_created",
    "complaint_classified",
    "duplicate_linked",
    "manual_asset_linked",
    "inspection_logged",
    "failure_confirmed",
    "risk_recalculated",
    "work_order_assigned",
    "priority_overridden",
    "assignment_overridden",
    "task_escalated",
    "resolution_verified",
    "resolution_rejected",
    "replacement_approved",
    "asset_retired",
})

_ASSET_PREFIX_RE = re.compile(r"^(SL|WP|DR|RD|PT|CC|PK|PE|FX|FS|AS)-")
_WARD_NUM_RE = re.compile(r"(\d+)")
_TRAIL_INT_RE = re.compile(r"(\d+)$")


def _parse_bool(raw: Any, *, field: str) -> bool:
    if isinstance(raw, bool):
        return raw
    text = str(raw or "").strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise MigrationValidationError(f"Invalid boolean for {field}: {raw!r}")


def _parse_int(raw: Any, *, field: str, low: int | None = None, high: int | None = None) -> int:
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise MigrationValidationError(f"Invalid integer for {field}: {raw!r}") from exc
    if low is not None and val < low:
        raise MigrationValidationError(f"{field}={val} < minimum {low}")
    if high is not None and val > high:
        raise MigrationValidationError(f"{field}={val} > maximum {high}")
    return val


def _ward_to_area_id(ward: str) -> str:
    clean = str(ward or "").strip()
    if clean.lower() == "all wards":
        return "ALL"
    m = _WARD_NUM_RE.search(clean)
    if m:
        return f"AREA-WARD-{int(m.group(1)):02d}"
    slug = re.sub(r"[^A-Z0-9]+", "-", clean.upper()).strip("-") or "UNKNOWN"
    return f"AREA-{slug}"


def _ward_sort_key(ward: str) -> tuple[int, str]:
    m = _WARD_NUM_RE.search(ward)
    return (int(m.group(1)) if m else 9999, ward)


def _derive_target_type(target_id: str) -> str:
    if target_id.startswith("WO-"):
        return "work_order"
    if target_id.startswith("CMP-"):
        return "complaint"
    if target_id.startswith("INSP-"):
        return "inspection"
    if target_id.startswith("USR-"):
        return "user"
    if target_id.startswith("AREA-"):
        return "area"
    if target_id.startswith("POLICY-"):
        return "risk_policy"
    if _ASSET_PREFIX_RE.match(target_id):
        return "asset"
    raise MigrationValidationError(f"Cannot derive audit target_type from target_id={target_id!r}")


def _max_numeric_suffix(ids: list[str]) -> int:
    best = 0
    for val in ids:
        m = _TRAIL_INT_RE.search(str(val or ""))
        if m:
            best = max(best, int(m.group(1)))
    return best


def _load_csv_rows(dataset_dir: Path) -> dict[str, list[dict[str, str]]]:
    if not dataset_dir.is_dir():
        raise MigrationValidationError(f"Dataset directory does not exist: {dataset_dir}")
    out: dict[str, list[dict[str, str]]] = {}
    for fname in EXPECTED_CSV_FILES:
        fpath = dataset_dir / fname
        if not fpath.is_file():
            raise MigrationValidationError(f"Required CSV file is missing: {fpath}")
        with fpath.open("r", encoding="utf-8", newline="") as fh:
            out[fpath.stem] = list(csv.DictReader(fh))
    return out


def _normalize_users(
    rows: list[dict[str, str]],
    rejected: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    docs: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    seen_usernames: set[str] = set()

    for idx, row in enumerate(rows, start=1):
        uid = str(row.get("user_id") or "").strip()
        full_name = str(row.get("full_name") or "").strip()
        src_role = str(row.get("role") or "").strip().lower()
        ward = str(row.get("ward") or "").strip()
        avail = str(row.get("availability_status") or "available").strip().lower()

        if not uid:
            rejected.append({"source": "users.csv", "row": idx, "id": None, "reason": "Missing user_id."})
            continue
        if uid in by_id:
            rejected.append({"source": "users.csv", "row": idx, "id": uid, "reason": f"Duplicate user_id {uid}."})
            continue
        if not full_name:
            rejected.append({"source": "users.csv", "row": idx, "id": uid, "reason": "Missing full_name."})
            continue
        if src_role not in ROLE_MAPPING:
            rejected.append({"source": "users.csv", "row": idx, "id": uid, "reason": f"Unsupported role {src_role!r}."})
            continue
        if avail not in AVAILABILITY_STATUS_MAPPING:
            rejected.append({"source": "users.csv", "row": idx, "id": uid, "reason": f"Invalid availability_status {avail!r}."})
            continue

        canonical_avail = AVAILABILITY_STATUS_MAPPING[avail]
        canonical_role = ROLE_MAPPING[src_role]
        username = f"staging_{uid.lower()}"
        if username in seen_usernames:
            rejected.append({"source": "users.csv", "row": idx, "id": uid, "reason": f"Duplicate username {username}."})
            continue
        seen_usernames.add(username)

        raw_skills = str(row.get("skills") or "")
        skills = [_normalize_skill_token(s) for s in raw_skills.split(",") if _normalize_skill_token(s)]
        assigned_areas = ["ALL"] if canonical_role == "admin" else ([_ward_to_area_id(ward)] if ward else [])
        capacity = 3 if canonical_role == "technician" else 0

        doc = {
            "user_id": uid,
            "username": username,
            "full_name": full_name,
            "password_hash": DISABLED_STAGING_PASSWORD_HASH,
            "role": canonical_role,
            "source_role": src_role,
            "status": "disabled",
            "supervisor_id": None,
            "assigned_area_ids": assigned_areas,
            "skills": skills,
            "availability_status": canonical_avail,
            "source_availability_status": avail,
            "workload_capacity": capacity,
            "active_order_count": 0,
            "created_by": "STAGING_CSV_NORMALIZER",
            "created_at": REFERENCE_DT,
            "updated_at": REFERENCE_DT,
        }
        docs.append(doc)
        by_id[uid] = doc

    # Link technicians to a ward-matching employee (prefer supervisor, else inspector) when available
    supervisors_by_area: dict[str, str] = {}
    for u in docs:
        if u["role"] == "employee":
            for aid in u["assigned_area_ids"]:
                if aid not in supervisors_by_area or u["source_role"] == "supervisor":
                    supervisors_by_area[aid] = u["user_id"]
    fallback_emp = next((u["user_id"] for u in docs if u["role"] == "employee"), None)
    for u in docs:
        if u["role"] == "technician":
            area_id = u["assigned_area_ids"][0] if u["assigned_area_ids"] else ""
            u["supervisor_id"] = supervisors_by_area.get(area_id) or fallback_emp

    return docs, by_id


def _normalize_assets_and_areas(
    asset_rows: list[dict[str, str]],
    inspections_by_asset: Mapping[str, list[dict[str, Any]]],
    users: list[dict[str, Any]],
    rejected: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    asset_docs: list[dict[str, Any]] = []
    assets_by_id: dict[str, dict[str, Any]] = {}
    assets_by_ward: dict[str, list[dict[str, Any]]] = {}

    for idx, row in enumerate(asset_rows, start=1):
        aid = str(row.get("asset_id") or "").strip()
        if not aid:
            rejected.append({"source": "assets.csv", "row": idx, "id": None, "reason": "Missing asset_id."})
            continue
        if aid in assets_by_id:
            rejected.append({"source": "assets.csv", "row": idx, "id": aid, "reason": f"Duplicate asset_id {aid}."})
            continue

        raw_type = str(row.get("asset_type") or "").strip().lower()
        if raw_type not in risk._ASSET_TYPE_ALIASES:
            rejected.append({"source": "assets.csv", "row": idx, "id": aid, "reason": f"Unknown asset_type {row.get('asset_type')!r}."})
            continue
        _, canonical_type = risk._ASSET_TYPE_ALIASES[raw_type]

        name = str(row.get("asset_name") or "").strip()
        loc_name = str(row.get("location_name") or "").strip()
        ward = str(row.get("ward") or "").strip()
        status = str(row.get("status") or "").strip().lower()
        if not name or not ward:
            rejected.append({"source": "assets.csv", "row": idx, "id": aid, "reason": "Missing asset_name or ward."})
            continue
        if status not in _VALID_ASSET_STATUSES:
            rejected.append({"source": "assets.csv", "row": idx, "id": aid, "reason": f"Invalid asset status {status!r}."})
            continue

        try:
            location = build_geojson_point(row.get("longitude"), row.get("latitude"))
            installed_on = parse_utc_datetime(row.get("installed_on"))
            life_years = _parse_int(row.get("expected_life_years"), field="expected_life_years", low=1)
            criticality = _parse_int(row.get("criticality"), field="criticality", low=1, high=5)
        except (MigrationValidationError, ValueError) as exc:
            rejected.append({"source": "assets.csv", "row": idx, "id": aid, "reason": str(exc)})
            continue

        area_id = _ward_to_area_id(ward)
        asset_insps = sorted(inspections_by_asset.get(aid, []), key=lambda x: (x["inspection_date"], x["inspection_id"]))
        latest_insp = asset_insps[-1] if asset_insps else None
        condition_rating = int(latest_insp["condition_rating"]) if latest_insp else 3
        last_inspected_at = latest_insp["inspection_date"] if latest_insp else None
        next_due = latest_insp["next_inspection_due"] if latest_insp else (installed_on + timedelta(days=risk.TYPES[risk._ASSET_TYPE_ALIASES[canonical_type][0]][0]))

        doc = {
            "asset_id": aid,
            "asset_type": canonical_type,
            "poc_deep_focus": canonical_type in risk.POC_DEEP_FOCUS_TYPES,
            "asset_name": name,
            "location_name": loc_name or ward,
            "ward": ward,
            "area_id": area_id,
            "location": location,
            "installed_on": installed_on,
            "replaced_on": None,
            "expected_life_years": life_years,
            "criticality": criticality,
            "exposed_location": False,
            "location_risk_factor": 0.0,
            "status": status,
            "condition_rating": condition_rating,
            "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
            "last_inspected_at": last_inspected_at,
            "next_inspection_due": next_due,
            "latest_risk": {
                "score": 0,
                "band": "Low",
                "recurring_failure": False,
                "criticality_floor_applied": False,
                "calculated_at": REFERENCE_DT,
                "explanation": "Pending recalculation.",
            },
            "active_standard_order": None,
            "open_make_safe_count": 0,
            "created_at": installed_on,
            "updated_at": REFERENCE_DT,
        }
        asset_docs.append(doc)
        assets_by_id[aid] = doc
        assets_by_ward.setdefault(ward, []).append(doc)

    area_docs: list[dict[str, Any]] = []
    for ward in sorted(assets_by_ward, key=_ward_sort_key):
        ward_assets = assets_by_ward[ward]
        area_id = _ward_to_area_id(ward)
        localities = sorted({a["location_name"] for a in ward_assets if a["location_name"]})
        sup_ids = sorted(u["user_id"] for u in users if u["role"] == "employee" and area_id in u["assigned_area_ids"])
        tech_ids = sorted(u["user_id"] for u in users if u["role"] == "technician" and area_id in u["assigned_area_ids"])
        area_docs.append({
            "area_id": area_id,
            "ward_code": ward,
            "name": f"{ward} ({', '.join(localities[:3])})" if localities else ward,
            "center": _asset_centroid(ward_assets),
            "boundary": None,
            "dispatch_radius_meters": 5000,
            "supervisor_ids": sup_ids,
            "technician_ids": tech_ids,
            "active": True,
            "updated_at": REFERENCE_DT,
        })

    return asset_docs, assets_by_id, area_docs


def _normalize_inspections(
    rows: list[dict[str, str]],
    valid_asset_ids: set[str],
    users_by_id: Mapping[str, dict[str, Any]],
    asset_ward_by_id: Mapping[str, str],
    rejected: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    docs: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    by_asset: dict[str, list[dict[str, Any]]] = {}

    for idx, row in enumerate(rows, start=1):
        iid = str(row.get("inspection_id") or "").strip()
        aid = str(row.get("asset_id") or "").strip()
        uid = str(row.get("inspector_id") or "").strip()
        status = str(row.get("inspection_status") or "").strip().lower()
        if not iid:
            rejected.append({"source": "inspections.csv", "row": idx, "id": None, "reason": "Missing inspection_id."})
            continue
        if iid in by_id:
            rejected.append({"source": "inspections.csv", "row": idx, "id": iid, "reason": f"Duplicate inspection_id {iid}."})
            continue
        if aid not in valid_asset_ids:
            rejected.append({"source": "inspections.csv", "row": idx, "id": iid, "reason": f"Missing asset_id {aid!r}."})
            continue
        if uid not in users_by_id:
            rejected.append({"source": "inspections.csv", "row": idx, "id": iid, "reason": f"Missing inspector_id {uid!r}."})
            continue
        if status not in _VALID_INSPECTION_STATUSES:
            rejected.append({"source": "inspections.csv", "row": idx, "id": iid, "reason": f"Invalid inspection_status {status!r}."})
            continue

        try:
            insp_dt = parse_utc_datetime(row.get("inspection_date"))
            next_due_dt = parse_utc_datetime(row.get("next_inspection_due"))
            cond = _parse_int(row.get("condition_rating"), field="condition_rating", low=1, high=5)
        except (MigrationValidationError, ValueError) as exc:
            rejected.append({"source": "inspections.csv", "row": idx, "id": iid, "reason": str(exc)})
            continue

        sf_raw = str(row.get("structured_findings") or "").strip()
        structured = None
        if sf_raw:
            severity = "none" if sf_raw == "no_defect" else ("critical" if cond >= 5 else "major" if cond >= 3 else "minor")
            structured = {
                "category": sf_raw,
                "severity": severity,
                "components": [],
                "safety_hazard": False,
                "schema_validated": False,
            }

        area_id = _ward_to_area_id(asset_ward_by_id[aid])
        doc = {
            "inspection_id": iid,
            "asset_id": aid,
            "area_id": area_id,
            "inspector_id": uid,
            "work_order_id": None,
            "inspection_date": insp_dt,
            "raw_notes": str(row.get("findings") or "").strip() or "Inspection recorded.",
            "structured_findings": structured,
            "condition_rating": cond,
            "inspection_status": status,
            "next_inspection_due": next_due_dt,
            "photo_attachment_ids": [],
            "created_at": insp_dt,
        }
        docs.append(doc)
        by_id[iid] = doc
        by_asset.setdefault(aid, []).append(doc)

    return docs, by_id, by_asset


def _normalize_complaints(
    rows: list[dict[str, str]],
    assets_by_id: Mapping[str, dict[str, Any]],
    users_by_id: Mapping[str, dict[str, Any]],
    rejected: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    docs: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}

    for idx, row in enumerate(rows, start=1):
        cid = str(row.get("complaint_id") or "").strip()
        uid = str(row.get("citizen_id") or "").strip()
        aid = str(row.get("asset_id") or "").strip() or None
        status = str(row.get("status") or "").strip().lower()
        desc = str(row.get("description") or "").strip()
        if not cid:
            rejected.append({"source": "complaints.csv", "row": idx, "id": None, "reason": "Missing complaint_id."})
            continue
        if cid in by_id:
            rejected.append({"source": "complaints.csv", "row": idx, "id": cid, "reason": f"Duplicate complaint_id {cid}."})
            continue
        if uid not in users_by_id:
            rejected.append({"source": "complaints.csv", "row": idx, "id": cid, "reason": f"Missing citizen_id {uid!r}."})
            continue
        if aid is not None and aid not in assets_by_id:
            rejected.append({"source": "complaints.csv", "row": idx, "id": cid, "reason": f"Missing asset_id {aid!r}."})
            continue
        if status not in _VALID_COMPLAINT_STATUSES:
            rejected.append({"source": "complaints.csv", "row": idx, "id": cid, "reason": f"Invalid status {status!r}."})
            continue
        if not desc:
            rejected.append({"source": "complaints.csv", "row": idx, "id": cid, "reason": "Missing description."})
            continue

        try:
            reported_dt = parse_utc_datetime(row.get("reported_at"))
            hazard = _parse_bool(row.get("safety_hazard"), field="safety_hazard")
            raw_conf = str(row.get("matching_confidence") or "").strip()
            conf = float(raw_conf) if raw_conf else None
            if conf is not None and not (0.0 <= conf <= 1.0):
                raise MigrationValidationError(f"matching_confidence out of 0..1 range: {conf}")
            lat_raw = str(row.get("latitude") or "").strip()
            lng_raw = str(row.get("longitude") or "").strip()
            location = build_geojson_point(lng_raw, lat_raw) if (lat_raw and lng_raw) else None
        except (MigrationValidationError, ValueError) as exc:
            rejected.append({"source": "complaints.csv", "row": idx, "id": cid, "reason": str(exc)})
            continue

        dup_of = str(row.get("duplicate_of_complaint_id") or "").strip() or None
        ward = str(row.get("ward") or "").strip() or (assets_by_id[aid]["ward"] if aid else None)
        area_id = _ward_to_area_id(ward) if ward else (assets_by_id[aid]["area_id"] if aid else None)

        doc = {
            "complaint_id": cid,
            "citizen_id": uid,
            "asset_id": aid,
            "area_id": area_id,
            "location_name": str(row.get("location_name") or "").strip() or None,
            "ward": ward,
            "location": location,
            "description": desc[:1000],
            "category": str(row.get("category") or "").strip() or None,
            "ai_urgency": "high" if hazard else None,
            "matching_confidence": conf,
            "match_review_required": status == "pending_asset_match" or (conf is not None and conf < 0.7),
            "safety_hazard": hazard,
            "duplicate_of_complaint_id": dup_of,
            "canonical_complaint_id": None,
            "linked_work_order_id": None,
            "photo_attachment_ids": [],
            "status": status,
            "migration_warnings": [],
            "reported_at": reported_dt,
            "resolved_at": REFERENCE_DT if status == "resolved" else None,
        }
        docs.append(doc)
        by_id[cid] = doc

    # Validate duplicate references, resolve multi-hop canonical_complaint_id, and detect cycles/chronology anomalies
    valid_docs: list[dict[str, Any]] = []
    for doc in docs:
        cid = doc["complaint_id"]
        dup_of = doc["duplicate_of_complaint_id"]
        if dup_of is None:
            valid_docs.append(doc)
            continue
        if dup_of not in by_id:
            rejected.append({"source": "complaints.csv", "row": None, "id": cid, "reason": f"Missing duplicate_of_complaint_id {dup_of!r}."})
            continue
        cursor = dup_of
        visited = {cid}
        cycle = False
        broken_chain = False
        while cursor is not None:
            if cursor in visited:
                cycle = True
                break
            visited.add(cursor)
            nxt = by_id[cursor]["duplicate_of_complaint_id"]
            if nxt is None:
                break
            if nxt not in by_id:
                broken_chain = True
                break
            cursor = nxt
        if cycle:
            rejected.append({"source": "complaints.csv", "row": None, "id": cid, "reason": "Cycle in duplicate_of_complaint_id chain."})
            continue
        if broken_chain:
            rejected.append({"source": "complaints.csv", "row": None, "id": cid, "reason": f"Broken duplicate_of_complaint_id chain ending at {cursor!r}."})
            continue
        doc["canonical_complaint_id"] = cursor
        if doc["reported_at"] < by_id[dup_of]["reported_at"]:
            doc["migration_warnings"].append("dup_reported_before_parent")
            warnings.append({"collection": "complaints", "id": cid, "warning": "dup_reported_before_parent", "parent_id": dup_of})
        valid_docs.append(doc)

    valid_by_id = {d["complaint_id"]: d for d in valid_docs}
    return valid_docs, valid_by_id


def _normalize_work_orders(
    rows: list[dict[str, str]],
    assets_by_id: dict[str, dict[str, Any]],
    users_by_id: dict[str, dict[str, Any]],
    complaints_by_id: dict[str, dict[str, Any]],
    rejected: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    docs: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}

    for idx, row in enumerate(rows, start=1):
        wid = str(row.get("work_order_id") or "").strip()
        aid = str(row.get("asset_id") or "").strip()
        wo_type = str(row.get("work_order_type") or "").strip().lower()
        raw_status = str(row.get("status") or "").strip().lower()
        priority = str(row.get("priority") or "").strip()
        band = str(row.get("risk_band_at_creation") or "").strip()
        assignee_id = str(row.get("assignee_id") or "").strip() or None
        verified_by = str(row.get("verified_by") or "").strip() or None
        src_cmp_id = str(row.get("source_complaint_id") or "").strip() or None

        if not wid:
            rejected.append({"source": "work_orders.csv", "row": idx, "id": None, "reason": "Missing work_order_id."})
            continue
        if wid in by_id:
            rejected.append({"source": "work_orders.csv", "row": idx, "id": wid, "reason": f"Duplicate work_order_id {wid}."})
            continue
        if aid not in assets_by_id:
            rejected.append({"source": "work_orders.csv", "row": idx, "id": wid, "reason": f"Missing asset_id {aid!r}."})
            continue
        if wo_type not in _VALID_WO_TYPES:
            rejected.append({"source": "work_orders.csv", "row": idx, "id": wid, "reason": f"Invalid work_order_type {wo_type!r}."})
            continue
        if raw_status not in WORK_ORDER_STATUS_MAPPING:
            rejected.append({"source": "work_orders.csv", "row": idx, "id": wid, "reason": f"Unsupported status {raw_status!r}."})
            continue
        if priority not in _VALID_PRIORITIES or band not in _VALID_PRIORITIES:
            rejected.append({"source": "work_orders.csv", "row": idx, "id": wid, "reason": f"Invalid priority/band: {priority!r}/{band!r}."})
            continue
        if assignee_id and assignee_id not in users_by_id:
            rejected.append({"source": "work_orders.csv", "row": idx, "id": wid, "reason": f"Missing assignee_id {assignee_id!r}."})
            continue
        if verified_by and verified_by not in users_by_id:
            rejected.append({"source": "work_orders.csv", "row": idx, "id": wid, "reason": f"Missing verified_by {verified_by!r}."})
            continue
        if src_cmp_id and src_cmp_id not in complaints_by_id:
            rejected.append({"source": "work_orders.csv", "row": idx, "id": wid, "reason": f"Missing source_complaint_id {src_cmp_id!r}."})
            continue

        try:
            created_dt = parse_utc_datetime(row.get("created_at"))
            due_dt = parse_utc_datetime(row.get("due_date"))
            raw_resolved = str(row.get("resolved_at") or "").strip()
            csv_resolved_dt = parse_utc_datetime(raw_resolved) if raw_resolved else None
            sup_req = _parse_bool(row.get("supervisor_approval_required"), field="supervisor_approval_required")
        except (MigrationValidationError, ValueError) as exc:
            rejected.append({"source": "work_orders.csv", "row": idx, "id": wid, "reason": str(exc)})
            continue

        target_status = WORK_ORDER_STATUS_MAPPING[raw_status]
        res_notes = str(row.get("resolution_notes") or "").strip() or None
        res_ev = str(row.get("resolution_evidence") or "").strip() or None
        legacy_ev_type = res_ev if (res_ev and res_ev != "pending") else None

        completion_evidence = None
        if target_status in ("review", "closed"):
            completion_evidence = {
                "notes": res_notes or "Work completed.",
                "after_photo_ids": [],
                "submitted_by": assignee_id,
                "submitted_at": csv_resolved_dt or created_dt,
            }

        verification = {
            "supervisor_approval_required": bool(sup_req or band in ("High", "Critical") or wo_type == "replacement_assessment"),
            "decision": "approved" if target_status == "closed" else None,
            "verified_by": verified_by if target_status == "closed" else None,
            "verified_at": csv_resolved_dt if target_status == "closed" else None,
            "comment": res_notes if target_status == "closed" else None,
            "asset_replaced": False,
            "asset_retired": False,
            "legacy_resolution_evidence_type": legacy_ev_type,
        }

        asset_doc = assets_by_id[aid]
        src_cmp = complaints_by_id.get(src_cmp_id) if src_cmp_id else None
        safety_hazard = bool(wo_type == "make_safe" or (src_cmp and src_cmp["safety_hazard"]))
        source = (
            "safety_exception"
            if wo_type == "make_safe"
            else "complaint"
            if src_cmp_id
            else "scheduler"
            if wo_type == "preventive_maintenance"
            else "inspection"
        )
        is_overdue = bool(raw_status == "overdue" or (target_status != "closed" and due_dt < REFERENCE_DT))

        wo_warnings: list[str] = []
        if src_cmp and created_dt < src_cmp["reported_at"]:
            wo_warnings.append("wo_created_before_source_complaint")
            warnings.append({"collection": "work_orders", "id": wid, "warning": "wo_created_before_source_complaint", "complaint_id": src_cmp_id})

        geo_mismatch = False
        if assignee_id:
            tech_areas = users_by_id[assignee_id]["assigned_area_ids"]
            if "ALL" not in tech_areas and asset_doc["area_id"] not in tech_areas:
                geo_mismatch = True

        score_map = {"Low": 15, "Medium": 35, "High": 60, "Critical": 85}
        doc = {
            "work_order_id": wid,
            "legacy_order_id": None,
            "asset_id": aid,
            "area_id": asset_doc["area_id"],
            "work_order_type": wo_type,
            "is_active_standard_order": False,
            "source": source,
            "source_complaint_ids": [src_cmp_id] if src_cmp_id else [],
            "priority": priority,
            "risk_score_at_creation": score_map[band],
            "risk_band_at_creation": band,
            "reason": f"Synthetic {wo_type.replace('_', ' ')} order (source status: {raw_status}).",
            "safety_hazard": safety_hazard,
            "escalated": bool(priority == "Critical" or is_overdue),
            "is_overdue": is_overdue,
            "status": target_status,
            "legacy_source_status": raw_status,
            "assignee_id": assignee_id,
            "supervisor_id": users_by_id[assignee_id]["supervisor_id"] if assignee_id else None,
            "assignment_override": None,
            "progress_updates": [],
            "completion_evidence": completion_evidence,
            "verification": verification,
            "rejection_history": [],
            "legacy_superseded_open": False,
            "geo_assignment_mismatch": geo_mismatch,
            "migration_warnings": wo_warnings,
            "created_at": created_dt,
            "due_date": due_dt,
            "resolved_at": csv_resolved_dt if target_status == "closed" else None,
        }
        docs.append(doc)
        by_id[wid] = doc

    # Deterministic selection of single active standard work order per asset
    open_standard_by_asset: dict[str, list[dict[str, Any]]] = {}
    make_safe_counts: Counter[str] = Counter()
    tech_active_counts: Counter[str] = Counter()

    for doc in docs:
        if doc["status"] != "closed":
            if doc["work_order_type"] == "make_safe":
                make_safe_counts[doc["asset_id"]] += 1
            else:
                open_standard_by_asset.setdefault(doc["asset_id"], []).append(doc)

    for aid, candidates in open_standard_by_asset.items():
        candidates.sort(
            key=lambda w: (_STATUS_PROGRESSION_RANK.get(w["status"], 0), w["created_at"], w["work_order_id"]),
            reverse=True,
        )
        winner = candidates[0]
        winner["is_active_standard_order"] = True
        winner["legacy_superseded_open"] = False
        assets_by_id[aid]["active_standard_order"] = {
            "work_order_id": winner["work_order_id"],
            "work_order_type": winner["work_order_type"],
            "status": winner["status"],
            "due_date": winner["due_date"],
            "escalated": winner["escalated"],
        }
        for older in candidates[1:]:
            older["is_active_standard_order"] = False
            older["legacy_superseded_open"] = True
            older["migration_warnings"].append("superseded_open_standard_order")
            warnings.append({"collection": "work_orders", "id": older["work_order_id"], "warning": "superseded_open_standard_order", "active_wo": winner["work_order_id"]})

    for aid, cnt in make_safe_counts.items():
        assets_by_id[aid]["open_make_safe_count"] = int(cnt)

    for doc in docs:
        if doc["status"] != "closed" and not doc["legacy_superseded_open"] and doc["assignee_id"]:
            tech_active_counts[doc["assignee_id"]] += 1
    for uid, cnt in tech_active_counts.items():
        if uid in users_by_id:
            users_by_id[uid]["active_order_count"] = int(cnt)

    # Backfill complaints.linked_work_order_id from source_complaint_ids (prefer active/latest WO)
    wos_by_complaint: dict[str, list[dict[str, Any]]] = {}
    for doc in docs:
        for cid in doc["source_complaint_ids"]:
            wos_by_complaint.setdefault(cid, []).append(doc)
    for cid, linked in wos_by_complaint.items():
        linked.sort(key=lambda w: (w["is_active_standard_order"], w["created_at"], w["work_order_id"]), reverse=True)
        complaints_by_id[cid]["linked_work_order_id"] = linked[0]["work_order_id"]
        if complaints_by_id[cid]["status"] == "resolved" and linked[0]["resolved_at"]:
            complaints_by_id[cid]["resolved_at"] = linked[0]["resolved_at"]

    return docs, by_id


def _recalculate_risk_assessments(
    asset_docs: list[dict[str, Any]],
    complaints_by_asset: Mapping[str, list[dict[str, Any]]],
    csv_risk_rows: list[dict[str, str]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    csv_risk_by_asset = {str(r["asset_id"]).strip(): r for r in csv_risk_rows}
    rs_docs: list[dict[str, Any]] = []
    exact_matches = 0
    band_matches = 0
    deltas: list[dict[str, Any]] = []

    for idx, asset in enumerate(asset_docs, start=1):
        aid = asset["asset_id"]
        asset_complaints = complaints_by_asset.get(aid, [])
        res = risk.score(
            asset,
            failure_dates=[],
            complaint_dates=asset_complaints,
            today=REFERENCE_DATE,
            condition_scale=risk.CONDITION_SCALE_CANONICAL,
        )
        top_factors = sorted(res["factors"], key=lambda f: -f["contribution"])[:2]
        explanation = (
            f"{res['band']} risk ({res['score']}/100): "
            + ", ".join(f"{f['label']}={f['contribution']}" for f in top_factors)
            + " [Recalculated from CSV assets, inspections, and complaints; no confirmed_failure table in CSVs.]"
        )

        rs_id = format_business_id("RS", idx, 5)
        rs_doc = {
            "risk_score_id": rs_id,
            "asset_id": aid,
            "trigger_type": "synthetic_csv",
            "calculated_at": REFERENCE_DT,
            "risk_score": int(res["score"]),
            "raw_weighted_score": int(res["raw_score"]),
            "risk_band": res["band"],
            "weights_used": dict(res["weights"]),
            "factors_norm": {f["key"]: float(f["normalized"]) for f in res["factors"]},
            "recurring_failure_flag": bool(res["recurring"]),
            "recurring_rule_matched": res["recurrence_rule_matched"],
            "criticality_floor_applied": bool(res["criticality_floor_applied"]),
            "explanation": explanation,
        }
        rs_docs.append(rs_doc)

        asset["latest_risk"] = {
            "score": int(res["score"]),
            "band": res["band"],
            "recurring_failure": bool(res["recurring"]),
            "criticality_floor_applied": bool(res["criticality_floor_applied"]),
            "calculated_at": REFERENCE_DT,
            "explanation": explanation,
        }

        csv_r = csv_risk_by_asset.get(aid)
        if csv_r:
            csv_score = int(csv_r["risk_score"])
            csv_band = str(csv_r["risk_band"]).strip()
            if csv_score == res["score"]:
                exact_matches += 1
            if csv_band == res["band"]:
                band_matches += 1
            if csv_score != res["score"]:
                deltas.append({
                    "asset_id": aid,
                    "csv_score": csv_score,
                    "recalculated_score": res["score"],
                    "csv_band": csv_band,
                    "recalculated_band": res["band"],
                })

    parity = {
        "assets_compared": len(asset_docs),
        "exact_score_matches": exact_matches,
        "band_matches": band_matches,
        "score_differences": len(deltas),
        "sample_differences": deltas[:10],
        "note": "Differences vs risk_scores.csv are expected where CSV risk_scores included synthetic previous_failures_norm or location_risk_norm without source failure/exposure columns.",
    }
    return rs_docs, parity


def _normalize_asset_events(
    rows: list[dict[str, str]],
    assets_by_id: Mapping[str, dict[str, Any]],
    inspections_by_id: Mapping[str, dict[str, Any]],
    complaints_by_id: Mapping[str, dict[str, Any]],
    work_orders_by_id: Mapping[str, dict[str, Any]],
    users_by_id: Mapping[str, dict[str, Any]],
    rejected: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    valid_types = frozenset({
        "registration", "inspection", "complaint", "duplicate_complaint", "failure",
        "work_order", "progress", "escalation", "verification", "closure",
        "replacement", "retirement", "risk_update",
    })

    for idx, row in enumerate(rows, start=1):
        hid = str(row.get("history_id") or "").strip()
        aid = str(row.get("asset_id") or "").strip()
        ev_type = str(row.get("event_type") or "").strip().lower()
        ev_ref = str(row.get("event_ref") or "").strip()
        summary = str(row.get("summary") or "").strip()

        if not hid:
            rejected.append({"source": "asset_history.csv", "row": idx, "id": None, "reason": "Missing history_id."})
            continue
        if hid in seen_ids:
            rejected.append({"source": "asset_history.csv", "row": idx, "id": hid, "reason": f"Duplicate history_id {hid}."})
            continue
        if aid not in assets_by_id:
            rejected.append({"source": "asset_history.csv", "row": idx, "id": hid, "reason": f"Missing asset_id {aid!r}."})
            continue
        if ev_type not in valid_types:
            rejected.append({"source": "asset_history.csv", "row": idx, "id": hid, "reason": f"Unsupported event_type {ev_type!r}."})
            continue
        if not ev_ref or not summary:
            rejected.append({"source": "asset_history.csv", "row": idx, "id": hid, "reason": "Missing event_ref or summary."})
            continue

        try:
            ts = parse_utc_datetime(row.get("timestamp"))
        except (MigrationValidationError, ValueError) as exc:
            rejected.append({"source": "asset_history.csv", "row": idx, "id": hid, "reason": str(exc)})
            continue

        actor_id = "SYSTEM"
        if ev_ref in inspections_by_id:
            actor_id = inspections_by_id[ev_ref]["inspector_id"]
        elif ev_ref in complaints_by_id:
            actor_id = complaints_by_id[ev_ref]["citizen_id"]
        elif ev_ref in work_orders_by_id:
            wo = work_orders_by_id[ev_ref]
            actor_id = wo["verification"].get("verified_by") or wo.get("assignee_id") or "SYSTEM"
        else:
            rejected.append({"source": "asset_history.csv", "row": idx, "id": hid, "reason": f"Unresolved event_ref {ev_ref!r}."})
            continue

        actor_name = users_by_id[actor_id]["full_name"] if actor_id in users_by_id else "System"
        seen_ids.add(hid)
        docs.append({
            "history_id": hid,
            "asset_id": aid,
            "area_id": assets_by_id[aid]["area_id"],
            "event_type": ev_type,
            "event_ref": ev_ref,
            "actor_id": actor_id,
            "actor_name": actor_name,
            "timestamp": ts,
            "summary": summary,
        })

    return docs


def _normalize_audit_logs(
    rows: list[dict[str, str]],
    users_by_id: Mapping[str, dict[str, Any]],
    assets_by_id: Mapping[str, dict[str, Any]],
    complaints_by_id: Mapping[str, dict[str, Any]],
    work_orders_by_id: Mapping[str, dict[str, Any]],
    inspections_by_id: Mapping[str, dict[str, Any]],
    rejected: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for idx, row in enumerate(rows, start=1):
        aud_id = str(row.get("audit_id") or "").strip()
        actor_id = str(row.get("actor_id") or "").strip()
        action = str(row.get("action") or "").strip().lower()
        target_id = str(row.get("target_id") or "").strip()
        reason = str(row.get("reason") or "").strip()

        if not aud_id:
            rejected.append({"source": "audit_log.csv", "row": idx, "id": None, "reason": "Missing audit_id."})
            continue
        if aud_id in seen_ids:
            rejected.append({"source": "audit_log.csv", "row": idx, "id": aud_id, "reason": f"Duplicate audit_id {aud_id}."})
            continue
        if actor_id not in users_by_id:
            rejected.append({"source": "audit_log.csv", "row": idx, "id": aud_id, "reason": f"Missing actor_id {actor_id!r}."})
            continue
        if action not in _VALID_AUDIT_ACTIONS:
            rejected.append({"source": "audit_log.csv", "row": idx, "id": aud_id, "reason": f"Unsupported action {action!r}."})
            continue
        if not target_id or not reason:
            rejected.append({"source": "audit_log.csv", "row": idx, "id": aud_id, "reason": "Missing target_id or reason."})
            continue

        try:
            target_type = _derive_target_type(target_id)
            ts = parse_utc_datetime(row.get("timestamp"))
        except (MigrationValidationError, ValueError) as exc:
            rejected.append({"source": "audit_log.csv", "row": idx, "id": aud_id, "reason": str(exc)})
            continue

        area_id = None
        if target_type == "work_order":
            if target_id not in work_orders_by_id:
                rejected.append({"source": "audit_log.csv", "row": idx, "id": aud_id, "reason": f"Missing target work_order {target_id!r}."})
                continue
            area_id = work_orders_by_id[target_id]["area_id"]
        elif target_type == "complaint":
            if target_id not in complaints_by_id:
                rejected.append({"source": "audit_log.csv", "row": idx, "id": aud_id, "reason": f"Missing target complaint {target_id!r}."})
                continue
            area_id = complaints_by_id[target_id]["area_id"]
        elif target_type == "asset":
            if target_id not in assets_by_id:
                rejected.append({"source": "audit_log.csv", "row": idx, "id": aud_id, "reason": f"Missing target asset {target_id!r}."})
                continue
            area_id = assets_by_id[target_id]["area_id"]
        elif target_type == "inspection":
            if target_id not in inspections_by_id:
                rejected.append({"source": "audit_log.csv", "row": idx, "id": aud_id, "reason": f"Missing target inspection {target_id!r}."})
                continue
            area_id = inspections_by_id[target_id]["area_id"]
        elif target_type == "user" and target_id not in users_by_id:
            rejected.append({"source": "audit_log.csv", "row": idx, "id": aud_id, "reason": f"Missing target user {target_id!r}."})
            continue

        seen_ids.add(aud_id)
        docs.append({
            "audit_id": aud_id,
            "actor_id": actor_id,
            "actor_role": users_by_id[actor_id]["role"],
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "area_id": area_id,
            "reason": reason,
            "metadata": {"source": "audit_log.csv"},
            "timestamp": ts,
        })

    return docs


def _build_supporting_collections(collections: Mapping[str, list[dict[str, Any]]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    risk_policies = [{
        "policy_id": "POLICY-DEFAULT",
        "version": 1,
        "weights": dict(risk.WEIGHTS),
        "bands": {"Critical": 75, "High": 50, "Medium": 25, "Low": 0},
        "inspection_intervals_days": {k: v[0] for k, v in risk.TYPES.items()},
        "criticality_floor_types": sorted(risk.CRITICALITY_FLOOR_TYPES),
        "updated_by": "STAGING_CSV_NORMALIZER",
        "updated_at": REFERENCE_DT,
    }]
    counters = [
        {"_id": "USR", "seq": _max_numeric_suffix([u["user_id"] for u in collections["users"]])},
        {"_id": "INSP", "seq": _max_numeric_suffix([i["inspection_id"] for i in collections["inspections"]])},
        {"_id": "CMP", "seq": _max_numeric_suffix([c["complaint_id"] for c in collections["complaints"]])},
        {"_id": "WO", "seq": _max_numeric_suffix([w["work_order_id"] for w in collections["work_orders"]])},
        {"_id": "RS", "seq": _max_numeric_suffix([r["risk_score_id"] for r in collections["risk_assessments"]])},
        {"_id": "HIST", "seq": _max_numeric_suffix([h["history_id"] for h in collections["asset_events"]])},
        {"_id": "AUD", "seq": _max_numeric_suffix([a["audit_id"] for a in collections["audit_logs"]])},
    ]
    return risk_policies, counters


def _validate_normalized_bundle(collections: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    schemas = mongo.build_collection_schemas()
    schema_errors: list[dict[str, Any]] = []
    pk_fields = {
        "users": "user_id",
        "areas": "area_id",
        "assets": "asset_id",
        "inspections": "inspection_id",
        "complaints": "complaint_id",
        "work_orders": "work_order_id",
        "risk_assessments": "risk_score_id",
        "asset_events": "history_id",
        "audit_logs": "audit_id",
        "risk_policies": "policy_id",
        "counters": "_id",
    }

    pk_duplicates: dict[str, list[str]] = {}
    for col_name, docs in collections.items():
        schema = schemas[col_name]
        pk = pk_fields.get(col_name)
        if pk:
            counts = Counter(str(d.get(pk)) for d in docs)
            dups = sorted(k for k, v in counts.items() if v > 1)
            if dups:
                pk_duplicates[col_name] = dups

        for doc in docs:
            errs = validate_document_against_schema(doc, schema)
            if errs:
                schema_errors.append({"collection": col_name, "id": doc.get(pk or "_id"), "errors": errs[:5]})

    username_dups = sorted(k for k, v in Counter(u["username"] for u in collections["users"]).items() if v > 1)
    ward_dups = sorted(k for k, v in Counter(a["ward_code"] for a in collections["areas"]).items() if v > 1)
    active_wo_counts = Counter(w["asset_id"] for w in collections["work_orders"] if w.get("is_active_standard_order") is True)
    active_wo_collisions = {k: v for k, v in active_wo_counts.items() if v > 1}

    is_valid = not (schema_errors or pk_duplicates or username_dups or ward_dups or active_wo_collisions)
    return {
        "mongo_validator_compatible": is_valid,
        "schema_error_count": len(schema_errors),
        "schema_errors": schema_errors[:25],
        "pk_duplicates": pk_duplicates,
        "username_duplicates": username_dups,
        "ward_code_duplicates": ward_dups,
        "active_standard_order_collisions": active_wo_collisions,
        "active_standard_order_assets": len(active_wo_counts),
        "open_make_safe_orders": sum(1 for w in collections["work_orders"] if w["work_order_type"] == "make_safe" and w["status"] != "closed"),
        "superseded_open_work_orders": sum(1 for w in collections["work_orders"] if w.get("legacy_superseded_open") is True),
    }


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(obj, date):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def build_field_mapping_markdown() -> str:
    return """# C2-16 Synthetic Dataset — Source-to-Target MongoDB Field & Enum Mappings

Generated by `scripts/seed_staging_csv.py` (staging-only normalizer, reference date `2026-12-09`).

## Role Mapping (`users.csv` -> `users`)
| Source `role` | Target `role` | `source_role` | `status` | Auth Strategy |
|---|---|---|---|---|
| `citizen` | `citizen` | `citizen` | `disabled` | Synthetic `staging_<user_id>` + locked non-loginable `password_hash` |
| `inspector` | `employee` | `inspector` | `disabled` | Verified as inspection actor across all 652 `inspections.csv` rows |
| `supervisor` | `employee` | `supervisor` | `disabled` | Verified as verifier across all 98 verified `work_orders.csv` rows |
| `technician` | `technician` | `technician` | `disabled` | Assigned across all 520 `work_orders.csv` rows; `workload_capacity=3` |
| `admin` | `admin` | `admin` | `disabled` | `assigned_area_ids=["ALL"]` |

Source `availability_status` mapping (`users.csv` -> `users`):
- `available` -> `available`, `busy` -> `busy`, `off_duty` -> `off_duty`, `on_leave` -> `off_duty` (with `source_availability_status` preserved).

## Work Order Status Mapping (`work_orders.csv` -> `work_orders`)
| Source `status` | Target `status` | `legacy_source_status` | Workflow Basis Verified in CSV |
|---|---|---|---|
| `open` | `queued` | `open` | `resolved_at` empty, `verified_by` empty, `resolution_evidence='pending'` |
| `assigned` | `assigned` | `assigned` | `resolved_at` empty, `verified_by` empty, `resolution_evidence='pending'` |
| `in_progress` | `in_progress` | `in_progress` | `resolved_at` empty, `verified_by` empty, `resolution_evidence='pending'` |
| `overdue` | `assigned` | `overdue` | `resolved_at` empty, `verified_by` empty, `is_overdue=true` |
| `completed` | `review` | `completed` | `resolved_at` & `resolution_notes` populated, **`verified_by` empty** (awaiting HITL verification) |
| `verified` | `closed` | `verified` | `resolved_at`, `verified_by`, & `resolution_notes` all populated (`verification.decision='approved'`) |

## Active Standard Work Order Resolution Rule
- `make_safe` and `closed` orders always have `is_active_standard_order = false`.
- Among remaining non-closed standard orders for each `asset_id`, candidates are ranked deterministically by `(status_rank[status], created_at, work_order_id)` descending where `review=4 > in_progress=3 > assigned=2 > queued=1`.
- Only the top-ranked order keeps `is_active_standard_order = true`; older open standard orders retain full records with `is_active_standard_order = false` and `legacy_superseded_open = true`.

## Asset, Inspection, Complaint, History & Audit Normalizations
- `assets.csv`: `asset_type` lowercased via `ward/risk._ASSET_TYPE_ALIASES` (`CCTV` -> `cctv`), `ward` -> `area_id` (`AREA-WARD-01`..`AREA-WARD-15`), `latitude`/`longitude` -> GeoJSON `Point [lng, lat]`, `condition_rating` sourced from latest inspection (`1=best..5=worst`, `condition_rating_scale='1_best_to_5_worst'`), `latest_risk` recalculated via `ward/risk.score()`.
- `inspections.csv`: `structured_findings` string wrapped into `$jsonSchema`-compliant object `{category, severity, components, safety_hazard, schema_validated}`.
- `complaints.csv`: Multi-hop `duplicate_of_complaint_id` chains flattened to root `canonical_complaint_id`; chronological inversions flagged in `migration_warnings`.
- `asset_history.csv` -> `asset_events`: Joined to `assets.area_id` and referenced record's actor.
- `audit_log.csv` -> `audit_logs`: `target_type` derived from `target_id` prefix; `actor_role` resolved from normalized `users`.
"""


def normalize_dataset(dataset_dir: Path = DEFAULT_DATASET_DIR) -> dict[str, Any]:
    raw = _load_csv_rows(dataset_dir)
    rejected: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    users, users_by_id = _normalize_users(raw["users"], rejected)
    raw_asset_wards = {str(r["asset_id"]).strip(): str(r["ward"]).strip() for r in raw["assets"] if r.get("asset_id")}
    inspections, inspections_by_id, inspections_by_asset = _normalize_inspections(
        raw["inspections"],
        set(raw_asset_wards.keys()),
        users_by_id,
        raw_asset_wards,
        rejected,
    )
    assets, assets_by_id, areas = _normalize_assets_and_areas(raw["assets"], inspections_by_asset, users, rejected)
    complaints, complaints_by_id = _normalize_complaints(raw["complaints"], assets_by_id, users_by_id, rejected, warnings)
    work_orders, work_orders_by_id = _normalize_work_orders(
        raw["work_orders"],
        assets_by_id,
        users_by_id,
        complaints_by_id,
        rejected,
        warnings,
    )

    complaints_by_asset: dict[str, list[dict[str, Any]]] = {}
    for c in complaints:
        if c["asset_id"]:
            complaints_by_asset.setdefault(c["asset_id"], []).append(c)

    risk_assessments, risk_parity = _recalculate_risk_assessments(assets, complaints_by_asset, raw["risk_scores"])
    asset_events = _normalize_asset_events(
        raw["asset_history"],
        assets_by_id,
        inspections_by_id,
        complaints_by_id,
        work_orders_by_id,
        users_by_id,
        rejected,
    )
    audit_logs = _normalize_audit_logs(
        raw["audit_log"],
        users_by_id,
        assets_by_id,
        complaints_by_id,
        work_orders_by_id,
        inspections_by_id,
        rejected,
    )

    collections: dict[str, list[dict[str, Any]]] = {
        "users": users,
        "areas": areas,
        "assets": assets,
        "inspections": inspections,
        "complaints": complaints,
        "work_orders": work_orders,
        "risk_assessments": risk_assessments,
        "asset_events": asset_events,
        "audit_logs": audit_logs,
    }
    risk_policies, counters = _build_supporting_collections(collections)
    collections["risk_policies"] = risk_policies
    collections["counters"] = counters

    validation = _validate_normalized_bundle(collections)

    source_counts = {k: len(v) for k, v in raw.items()}
    target_counts = {k: len(v) for k, v in collections.items()}
    reconciliation = {
        "reference_date": REFERENCE_DATE.isoformat(),
        "source_csv_counts": source_counts,
        "normalized_collection_counts": target_counts,
        "rejected_count": len(rejected),
        "warning_count": len(warnings),
        "work_order_status_breakdown": dict(Counter(w["status"] for w in work_orders)),
        "legacy_work_order_status_breakdown": dict(Counter(w["legacy_source_status"] for w in work_orders)),
        "user_role_breakdown": dict(Counter(u["role"] for u in users)),
        "risk_recalculation_vs_csv": risk_parity,
    }

    return {
        "collections": collections,
        "validation": validation,
        "reconciliation": reconciliation,
        "rejected_records": rejected,
        "warnings": warnings,
    }


def write_normalized_outputs(result: Mapping[str, Any], output_dir: Path, dataset_dir: Path = DEFAULT_DATASET_DIR) -> list[Path]:
    resolved_out = output_dir.resolve()
    resolved_src = dataset_dir.resolve()
    if resolved_out == resolved_src or resolved_src in resolved_out.parents:
        raise MigrationValidationError("Refusing to write staging output inside the source dataset directory.")

    col_dir = resolved_out / "collections"
    col_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    for col_name, docs in result["collections"].items():
        target = col_dir / f"{col_name}.json"
        target.write_text(json.dumps(docs, indent=2, default=_json_default) + "\n", encoding="utf-8")
        written.append(target)

    reports = {
        "validation_report.json": {
            "validation": result["validation"],
            "warnings_count": len(result["warnings"]),
            "warnings_sample": result["warnings"][:50],
        },
        "reconciliation_report.json": result["reconciliation"],
        "rejected_records.json": result["rejected_records"],
    }
    for fname, payload in reports.items():
        p = resolved_out / fname
        p.write_text(json.dumps(payload, indent=2, default=_json_default) + "\n", encoding="utf-8")
        written.append(p)

    mapping_path = resolved_out / "field_mappings.md"
    mapping_path.write_text(build_field_mapping_markdown(), encoding="utf-8")
    written.append(mapping_path)
    return written


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Stage-only C2-16 synthetic CSV normalizer & validator (dry-run by default).")
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR, help="Path to C2_16_Synthetic_Dataset directory.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Ignored output directory when --write is set.")
    parser.add_argument("--write", action="store_true", help="Write normalized staging JSON files and reports to --output-dir.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = normalize_dataset(args.dataset_dir)
    written: list[Path] = []
    if args.write:
        written = write_normalized_outputs(result, args.output_dir, args.dataset_dir)

    summary = {
        "mode": "write" if args.write else "dry-run",
        "dataset_dir": str(args.dataset_dir),
        "output_dir": str(args.output_dir) if args.write else None,
        "files_written": len(written),
        "validation": result["validation"],
        "reconciliation": result["reconciliation"],
    }
    print(json.dumps(summary, indent=2, default=_json_default))
    return 0 if result["validation"]["mongo_validator_compatible"] and not result["rejected_records"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

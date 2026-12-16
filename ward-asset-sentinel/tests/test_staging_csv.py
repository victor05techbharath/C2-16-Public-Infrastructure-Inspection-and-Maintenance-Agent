"""Automated tests for scripts/seed_staging_csv.py staging normalizer & validator."""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import sys

import pytest
from werkzeug.security import check_password_hash

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from scripts import seed_staging_csv as staging  # noqa: E402
from scripts.migrate_to_mongodb import MigrationValidationError  # noqa: E402
from ward import risk  # noqa: E402


CSV_HEADERS: dict[str, list[str]] = {
    "users.csv": ["user_id", "full_name", "role", "ward", "skills", "availability_status"],
    "assets.csv": [
        "asset_id", "asset_type", "asset_name", "location_name", "ward",
        "latitude", "longitude", "installed_on", "expected_life_years", "criticality", "status",
    ],
    "inspections.csv": [
        "inspection_id", "asset_id", "inspector_id", "inspection_date",
        "condition_rating", "findings", "structured_findings", "inspection_status", "next_inspection_due",
    ],
    "complaints.csv": [
        "complaint_id", "citizen_id", "asset_id", "location_name", "ward",
        "latitude", "longitude", "description", "category", "safety_hazard",
        "matching_confidence", "duplicate_of_complaint_id", "status", "reported_at",
    ],
    "work_orders.csv": [
        "work_order_id", "asset_id", "work_order_type", "priority", "risk_band_at_creation",
        "status", "assignee_id", "source_complaint_id", "supervisor_approval_required",
        "created_at", "due_date", "resolved_at", "verified_by", "resolution_notes", "resolution_evidence",
    ],
    "risk_scores.csv": [
        "risk_score_id", "asset_id", "calculated_at", "risk_score", "risk_band",
        "top_factor_1", "top_factor_2", "explanation",
    ],
    "asset_history.csv": [
        "history_id", "asset_id", "event_type", "event_ref", "timestamp", "summary",
    ],
    "audit_log.csv": [
        "audit_id", "actor_id", "action", "target_id", "reason", "timestamp",
    ],
}


def _write_csv_fixture(root: Path, overrides: dict[str, list[dict[str, str]]] | None = None) -> Path:
    rows: dict[str, list[dict[str, str]]] = {
        "users.csv": [
            {"user_id": "USR-0001", "full_name": "Citizen One", "role": "citizen", "ward": "Ward 1", "skills": "", "availability_status": "available"},
            {"user_id": "USR-0002", "full_name": "Inspector One", "role": "inspector", "ward": "Ward 1", "skills": "electrical,cctv", "availability_status": "available"},
            {"user_id": "USR-0003", "full_name": "Supervisor One", "role": "supervisor", "ward": "Ward 1", "skills": "drainage", "availability_status": "busy"},
            {"user_id": "USR-0004", "full_name": "Tech One", "role": "technician", "ward": "Ward 1", "skills": "Electrical, street_lighting", "availability_status": "on_leave"},
            {"user_id": "USR-0005", "full_name": "Admin One", "role": "admin", "ward": "All Wards", "skills": "general", "availability_status": "available"},
        ],
        "assets.csv": [
            {
                "asset_id": "CC-0001", "asset_type": "CCTV", "asset_name": "Main Junction Camera",
                "location_name": "Beach Road", "ward": "Ward 1", "latitude": "17.7101", "longitude": "83.3102",
                "installed_on": "2023-01-10", "expected_life_years": "10", "criticality": "5", "status": "active",
            },
        ],
        "inspections.csv": [
            {
                "inspection_id": "INSP-00001", "asset_id": "CC-0001", "inspector_id": "USR-0002",
                "inspection_date": "2026-10-01", "condition_rating": "2", "findings": "Minor lens dust.",
                "structured_findings": "component_wear", "inspection_status": "completed", "next_inspection_due": "2027-04-01",
            },
            {
                "inspection_id": "INSP-00002", "asset_id": "CC-0001", "inspector_id": "USR-0002",
                "inspection_date": "2026-11-15", "condition_rating": "5", "findings": "Power module failed.",
                "structured_findings": "electrical_fault", "inspection_status": "follow_up_required", "next_inspection_due": "2026-12-15",
            },
        ],
        "complaints.csv": [
            {
                "complaint_id": "CMP-000001", "citizen_id": "USR-0001", "asset_id": "CC-0001",
                "location_name": "Beach Road", "ward": "Ward 1", "latitude": "17.7102", "longitude": "83.3103",
                "description": "CCTV pole sparks during rain", "category": "electrical_fault", "safety_hazard": "True",
                "matching_confidence": "0.95", "duplicate_of_complaint_id": "", "status": "in_progress", "reported_at": "2026-11-16",
            },
            {
                "complaint_id": "CMP-000002", "citizen_id": "USR-0001", "asset_id": "CC-0001",
                "location_name": "Beach Road", "ward": "Ward 1", "latitude": "17.7102", "longitude": "83.3103",
                "description": "Camera dead again", "category": "electrical_fault", "safety_hazard": "False",
                "matching_confidence": "0.88", "duplicate_of_complaint_id": "CMP-000001", "status": "duplicate", "reported_at": "2026-11-17",
            },
            {
                "complaint_id": "CMP-000003", "citizen_id": "USR-0001", "asset_id": "CC-0001",
                "location_name": "Beach Road", "ward": "Ward 1", "latitude": "17.7102", "longitude": "83.3103",
                "description": "Third report", "category": "electrical_fault", "safety_hazard": "False",
                "matching_confidence": "0.90", "duplicate_of_complaint_id": "CMP-000002", "status": "duplicate", "reported_at": "2026-11-15",
            },
        ],
        "work_orders.csv": [
            {
                "work_order_id": "WO-00001", "asset_id": "CC-0001", "work_order_type": "repair", "priority": "High",
                "risk_band_at_creation": "High", "status": "open", "assignee_id": "USR-0004",
                "source_complaint_id": "CMP-000001", "supervisor_approval_required": "True",
                "created_at": "2026-11-17", "due_date": "2026-11-24", "resolved_at": "", "verified_by": "",
                "resolution_notes": "", "resolution_evidence": "pending",
            },
            {
                "work_order_id": "WO-00002", "asset_id": "CC-0001", "work_order_type": "repair", "priority": "High",
                "risk_band_at_creation": "High", "status": "assigned", "assignee_id": "USR-0004",
                "source_complaint_id": "CMP-000001", "supervisor_approval_required": "True",
                "created_at": "2026-11-18", "due_date": "2026-12-20", "resolved_at": "", "verified_by": "",
                "resolution_notes": "", "resolution_evidence": "pending",
            },
            {
                "work_order_id": "WO-00003", "asset_id": "CC-0001", "work_order_type": "inspection", "priority": "Medium",
                "risk_band_at_creation": "Medium", "status": "overdue", "assignee_id": "USR-0004",
                "source_complaint_id": "", "supervisor_approval_required": "False",
                "created_at": "2026-11-01", "due_date": "2026-11-10", "resolved_at": "", "verified_by": "",
                "resolution_notes": "", "resolution_evidence": "pending",
            },
            {
                "work_order_id": "WO-00004", "asset_id": "CC-0001", "work_order_type": "repair", "priority": "High",
                "risk_band_at_creation": "High", "status": "completed", "assignee_id": "USR-0004",
                "source_complaint_id": "CMP-000001", "supervisor_approval_required": "True",
                "created_at": "2026-11-19", "due_date": "2026-11-26", "resolved_at": "2026-11-25", "verified_by": "",
                "resolution_notes": "Replaced fuse assembly", "resolution_evidence": "photo_uploaded",
            },
            {
                "work_order_id": "WO-00005", "asset_id": "CC-0001", "work_order_type": "preventive_maintenance", "priority": "Low",
                "risk_band_at_creation": "Low", "status": "verified", "assignee_id": "USR-0004",
                "source_complaint_id": "", "supervisor_approval_required": "False",
                "created_at": "2026-10-05", "due_date": "2026-10-15", "resolved_at": "2026-10-12", "verified_by": "USR-0003",
                "resolution_notes": "Cleaned housing", "resolution_evidence": "inspection_note",
            },
            {
                "work_order_id": "WO-00006", "asset_id": "CC-0001", "work_order_type": "make_safe", "priority": "Critical",
                "risk_band_at_creation": "Critical", "status": "in_progress", "assignee_id": "USR-0004",
                "source_complaint_id": "CMP-000001", "supervisor_approval_required": "True",
                "created_at": "2026-11-16", "due_date": "2026-11-17", "resolved_at": "", "verified_by": "",
                "resolution_notes": "", "resolution_evidence": "pending",
            },
        ],
        "risk_scores.csv": [
            {
                "risk_score_id": "RS-00001", "asset_id": "CC-0001", "calculated_at": "2026-11-16",
                "risk_score": "70", "risk_band": "High", "top_factor_1": "Criticality",
                "top_factor_2": "Inspection Condition", "explanation": "Synthetic explanation",
            },
        ],
        "asset_history.csv": [
            {
                "history_id": "HIST-00001", "asset_id": "CC-0001", "event_type": "inspection",
                "event_ref": "INSP-00002", "timestamp": "2026-11-15", "summary": "Inspection follow-up",
            },
            {
                "history_id": "HIST-00002", "asset_id": "CC-0001", "event_type": "complaint",
                "event_ref": "CMP-000001", "timestamp": "2026-11-16", "summary": "Citizen complaint logged",
            },
            {
                "history_id": "HIST-00003", "asset_id": "CC-0001", "event_type": "work_order",
                "event_ref": "WO-00004", "timestamp": "2026-11-19", "summary": "Repair order created",
            },
        ],
        "audit_log.csv": [
            {
                "audit_id": "AUD-00001", "actor_id": "USR-0003", "action": "resolution_verified",
                "target_id": "WO-00005", "reason": "Verified preventive clean", "timestamp": "2026-10-12",
            },
        ],
    }
    if overrides:
        rows.update(overrides)

    root.mkdir(parents=True, exist_ok=True)
    for fname, headers in CSV_HEADERS.items():
        with (root / fname).open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=headers)
            writer.writeheader()
            writer.writerows(rows[fname])
    return root


def _file_hashes(directory: Path) -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(directory.glob("*.csv"))
    }


def test_mappings_status_roles_condition_geojson_and_work_order_uniqueness(tmp_path: Path) -> None:
    src = _write_csv_fixture(tmp_path / "csv")
    result = staging.normalize_dataset(src)

    assert result["rejected_records"] == []
    assert result["validation"]["mongo_validator_compatible"] is True
    assert result["validation"]["schema_error_count"] == 0
    assert result["validation"]["active_standard_order_collisions"] == {}

    # Role & availability conversions + disabled staging credentials
    users = {u["user_id"]: u for u in result["collections"]["users"]}
    assert users["USR-0001"]["role"] == "citizen"
    assert users["USR-0002"]["role"] == "employee"
    assert users["USR-0002"]["source_role"] == "inspector"
    assert users["USR-0003"]["role"] == "employee"
    assert users["USR-0003"]["source_role"] == "supervisor"
    assert users["USR-0004"]["role"] == "technician"
    assert users["USR-0004"]["availability_status"] == "off_duty"
    assert users["USR-0004"]["source_availability_status"] == "on_leave"
    assert users["USR-0004"]["supervisor_id"] == "USR-0003"
    assert users["USR-0005"]["role"] == "admin"
    assert users["USR-0005"]["assigned_area_ids"] == ["ALL"]
    for u in users.values():
        assert u["status"] == "disabled"
        assert u["username"] == f"staging_{u['user_id'].lower()}"
        assert check_password_hash(u["password_hash"], "any-password") is False

    # Asset type normalization (CCTV -> cctv), GeoJSON [lng, lat], canonical condition rating from latest inspection
    asset = result["collections"]["assets"][0]
    assert asset["asset_type"] == "cctv"
    assert asset["poc_deep_focus"] is False
    assert asset["area_id"] == "AREA-WARD-01"
    assert asset["location"] == {"type": "Point", "coordinates": [83.3102, 17.7101]}
    assert asset["condition_rating"] == 5  # latest INSP-00002 on 2026-11-15 (1=best..5=worst)
    assert asset["condition_rating_scale"] == risk.CONDITION_SCALE_CANONICAL

    # Risk score recalculated using canonical scale in ward/risk.py
    rs = result["collections"]["risk_assessments"][0]
    assert rs["factors_norm"]["inspection_findings"] == 1.0  # rating 5 on 1_best_to_5_worst -> worst (1.0)
    assert rs["risk_score"] == asset["latest_risk"]["score"]

    # Complaint multi-hop duplicate resolution + chronological warning
    cmps = {c["complaint_id"]: c for c in result["collections"]["complaints"]}
    assert cmps["CMP-000001"]["canonical_complaint_id"] is None
    assert cmps["CMP-000002"]["canonical_complaint_id"] == "CMP-000001"
    assert cmps["CMP-000003"]["canonical_complaint_id"] == "CMP-000001"
    assert "dup_reported_before_parent" in cmps["CMP-000003"]["migration_warnings"]

    # Work-order status mapping, verification, completion_evidence, active standard WO & make_safe separation
    wos = {w["work_order_id"]: w for w in result["collections"]["work_orders"]}
    assert wos["WO-00001"]["status"] == "queued"
    assert wos["WO-00001"]["legacy_source_status"] == "open"
    assert wos["WO-00002"]["status"] == "assigned"
    assert wos["WO-00003"]["status"] == "assigned"
    assert wos["WO-00003"]["legacy_source_status"] == "overdue"
    assert wos["WO-00003"]["is_overdue"] is True
    assert wos["WO-00004"]["status"] == "review"
    assert wos["WO-00004"]["completion_evidence"] is not None
    assert wos["WO-00004"]["verification"]["verified_by"] is None
    assert wos["WO-00004"]["resolved_at"] is None
    assert wos["WO-00005"]["status"] == "closed"
    assert wos["WO-00005"]["verification"]["decision"] == "approved"
    assert wos["WO-00005"]["verification"]["verified_by"] == "USR-0003"
    assert wos["WO-00005"]["resolved_at"] is not None

    # Multiple open standard WOs -> highest progression ('review' WO-00004) stays active; WO-00001..003 superseded; make_safe preserved
    assert wos["WO-00004"]["is_active_standard_order"] is True
    assert wos["WO-00001"]["is_active_standard_order"] is False
    assert wos["WO-00001"]["legacy_superseded_open"] is True
    assert wos["WO-00002"]["legacy_superseded_open"] is True
    assert wos["WO-00003"]["legacy_superseded_open"] is True
    assert wos["WO-00005"]["is_active_standard_order"] is False
    assert wos["WO-00006"]["work_order_type"] == "make_safe"
    assert wos["WO-00006"]["is_active_standard_order"] is False
    assert wos["WO-00006"]["legacy_superseded_open"] is False
    assert asset["active_standard_order"]["work_order_id"] == "WO-00004"
    assert asset["open_make_safe_count"] == 1


def test_rejects_missing_fields_bad_geojson_and_duplicate_ids(tmp_path: Path) -> None:
    src = _write_csv_fixture(tmp_path / "csv", overrides={
        "users.csv": [
            {"user_id": "USR-0001", "full_name": "Valid Citizen", "role": "citizen", "ward": "Ward 1", "skills": "", "availability_status": "available"},
            {"user_id": "USR-0001", "full_name": "Duplicate ID", "role": "citizen", "ward": "Ward 1", "skills": "", "availability_status": "available"},
            {"user_id": "USR-0002", "full_name": "", "role": "inspector", "ward": "Ward 1", "skills": "", "availability_status": "available"},
            {"user_id": "USR-0003", "full_name": "Bad Role", "role": "superuser", "ward": "Ward 1", "skills": "", "availability_status": "available"},
            {"user_id": "USR-0004", "full_name": "Valid Tech", "role": "technician", "ward": "Ward 1", "skills": "general", "availability_status": "available"},
        ],
        "assets.csv": [
            {
                "asset_id": "CC-0001", "asset_type": "CCTV", "asset_name": "Valid Cam", "location_name": "Road",
                "ward": "Ward 1", "latitude": "17.71", "longitude": "83.31", "installed_on": "2023-01-10",
                "expected_life_years": "10", "criticality": "3", "status": "active",
            },
            {
                "asset_id": "CC-0001", "asset_type": "CCTV", "asset_name": "Dup Cam", "location_name": "Road",
                "ward": "Ward 1", "latitude": "17.71", "longitude": "83.31", "installed_on": "2023-01-10",
                "expected_life_years": "10", "criticality": "3", "status": "active",
            },
            {
                "asset_id": "CC-BAD-GEO", "asset_type": "CCTV", "asset_name": "Bad Coords", "location_name": "Road",
                "ward": "Ward 1", "latitude": "95.0", "longitude": "83.31", "installed_on": "2023-01-10",
                "expected_life_years": "10", "criticality": "3", "status": "active",
            },
            {
                "asset_id": "", "asset_type": "CCTV", "asset_name": "Missing ID", "location_name": "Road",
                "ward": "Ward 1", "latitude": "17.71", "longitude": "83.31", "installed_on": "2023-01-10",
                "expected_life_years": "10", "criticality": "3", "status": "active",
            },
        ],
        "inspections.csv": [],
        "complaints.csv": [],
        "work_orders.csv": [],
        "risk_scores.csv": [],
        "asset_history.csv": [],
        "audit_log.csv": [],
    })
    result = staging.normalize_dataset(src)
    reasons = [r["reason"] for r in result["rejected_records"]]

    assert len(result["collections"]["users"]) == 2
    assert len(result["collections"]["assets"]) == 1
    assert any("Duplicate user_id USR-0001" in r for r in reasons)
    assert any("Missing full_name" in r for r in reasons)
    assert any("Unsupported role" in r for r in reasons)
    assert any("Duplicate asset_id CC-0001" in r for r in reasons)
    assert any("Coordinates out of WGS84 bounds" in r for r in reasons)
    assert any("Missing asset_id" in r for r in reasons)
    assert result["validation"]["mongo_validator_compatible"] is True


def test_rejects_broken_references_and_duplicate_cycles(tmp_path: Path) -> None:
    src = _write_csv_fixture(tmp_path / "csv", overrides={
        "complaints.csv": [
            {
                "complaint_id": "CMP-BAD-CIT", "citizen_id": "USR-9999", "asset_id": "CC-0001",
                "location_name": "X", "ward": "Ward 1", "latitude": "", "longitude": "",
                "description": "Missing citizen", "category": "electrical_fault", "safety_hazard": "False",
                "matching_confidence": "0.8", "duplicate_of_complaint_id": "", "status": "open", "reported_at": "2026-11-16",
            },
            {
                "complaint_id": "CMP-CYC-A", "citizen_id": "USR-0001", "asset_id": "CC-0001",
                "location_name": "X", "ward": "Ward 1", "latitude": "", "longitude": "",
                "description": "Cycle A", "category": "electrical_fault", "safety_hazard": "False",
                "matching_confidence": "0.8", "duplicate_of_complaint_id": "CMP-CYC-B", "status": "duplicate", "reported_at": "2026-11-16",
            },
            {
                "complaint_id": "CMP-CYC-B", "citizen_id": "USR-0001", "asset_id": "CC-0001",
                "location_name": "X", "ward": "Ward 1", "latitude": "", "longitude": "",
                "description": "Cycle B", "category": "electrical_fault", "safety_hazard": "False",
                "matching_confidence": "0.8", "duplicate_of_complaint_id": "CMP-CYC-A", "status": "duplicate", "reported_at": "2026-11-16",
            },
            {
                "complaint_id": "CMP-BROKEN-PARENT", "citizen_id": "USR-0001", "asset_id": "CC-0001",
                "location_name": "X", "ward": "Ward 1", "latitude": "", "longitude": "",
                "description": "Broken parent", "category": "electrical_fault", "safety_hazard": "False",
                "matching_confidence": "0.8", "duplicate_of_complaint_id": "CMP-NOPE", "status": "duplicate", "reported_at": "2026-11-16",
            },
            {
                "complaint_id": "CMP-INDIRECT-BROKEN", "citizen_id": "USR-0001", "asset_id": "CC-0001",
                "location_name": "X", "ward": "Ward 1", "latitude": "", "longitude": "",
                "description": "Indirect broken", "category": "electrical_fault", "safety_hazard": "False",
                "matching_confidence": "0.8", "duplicate_of_complaint_id": "CMP-BROKEN-PARENT", "status": "duplicate", "reported_at": "2026-11-17",
            },
        ],
        "work_orders.csv": [
            {
                "work_order_id": "WO-BAD-TECH", "asset_id": "CC-0001", "work_order_type": "repair", "priority": "High",
                "risk_band_at_creation": "High", "status": "open", "assignee_id": "USR-9999",
                "source_complaint_id": "", "supervisor_approval_required": "False",
                "created_at": "2026-11-17", "due_date": "2026-11-24", "resolved_at": "", "verified_by": "",
                "resolution_notes": "", "resolution_evidence": "pending",
            },
        ],
        "asset_history.csv": [
            {
                "history_id": "HIST-ORPHAN", "asset_id": "CC-0001", "event_type": "work_order",
                "event_ref": "WO-99999", "timestamp": "2026-11-17", "summary": "Orphan ref",
            },
        ],
        "audit_log.csv": [
            {
                "audit_id": "AUD-BAD-ACTOR", "actor_id": "USR-9999", "action": "asset_created",
                "target_id": "CC-0001", "reason": "Bad actor", "timestamp": "2026-11-17",
            },
        ],
    })
    result = staging.normalize_dataset(src)
    reasons = [r["reason"] for r in result["rejected_records"]]

    assert any("Missing citizen_id 'USR-9999'" in r for r in reasons)
    assert any("Cycle in duplicate_of_complaint_id chain" in r for r in reasons)
    assert any("Missing duplicate_of_complaint_id 'CMP-NOPE'" in r for r in reasons)
    assert any("Broken duplicate_of_complaint_id chain" in r for r in reasons)
    assert any("Missing assignee_id 'USR-9999'" in r for r in reasons)
    assert any("Unresolved event_ref 'WO-99999'" in r for r in reasons)
    assert any("Missing actor_id 'USR-9999'" in r for r in reasons)


def test_dry_run_determinism_repeated_execution_and_source_preservation(tmp_path: Path) -> None:
    src = _write_csv_fixture(tmp_path / "csv")
    out_dir = tmp_path / "out"
    before_hashes = _file_hashes(src)

    # Dry-run must return 0 and write zero files
    exit_dry = staging.main(["--dataset-dir", str(src), "--output-dir", str(out_dir)])
    assert exit_dry == 0
    assert not out_dir.exists()
    assert _file_hashes(src) == before_hashes

    # Refuses to write inside source directory
    with pytest.raises(MigrationValidationError):
        staging.write_normalized_outputs(staging.normalize_dataset(src), src / "sub", src)

    # --write emits normalized JSONs and reports identically across repeated executions
    assert staging.main(["--dataset-dir", str(src), "--output-dir", str(out_dir), "--write"]) == 0
    snap_one = {p.relative_to(out_dir).as_posix(): p.read_text(encoding="utf-8") for p in sorted(out_dir.rglob("*")) if p.is_file()}

    assert "collections/assets.json" in snap_one
    assert "collections/work_orders.json" in snap_one
    assert "validation_report.json" in snap_one
    assert "reconciliation_report.json" in snap_one
    assert "rejected_records.json" in snap_one
    assert "field_mappings.md" in snap_one

    assert staging.main(["--dataset-dir", str(src), "--output-dir", str(out_dir), "--write"]) == 0
    snap_two = {p.relative_to(out_dir).as_posix(): p.read_text(encoding="utf-8") for p in sorted(out_dir.rglob("*")) if p.is_file()}

    assert snap_one == snap_two
    assert _file_hashes(src) == before_hashes


def test_real_c2_16_synthetic_dataset_normalizes_cleanly() -> None:
    dataset_dir = staging.DEFAULT_DATASET_DIR
    before_hashes = _file_hashes(dataset_dir)
    result = staging.normalize_dataset(dataset_dir)

    assert result["rejected_records"] == []
    assert result["validation"]["mongo_validator_compatible"] is True
    assert result["validation"]["schema_error_count"] == 0
    assert result["validation"]["pk_duplicates"] == {}
    assert result["validation"]["active_standard_order_collisions"] == {}

    counts = result["reconciliation"]["normalized_collection_counts"]
    assert counts["users"] == 53
    assert counts["areas"] == 15
    assert counts["assets"] == 150
    assert counts["inspections"] == 652
    assert counts["complaints"] == 900
    assert counts["work_orders"] == 520
    assert counts["risk_assessments"] == 150
    assert counts["asset_events"] == 2072
    assert counts["audit_logs"] == 300
    assert _file_hashes(dataset_dir) == before_hashes

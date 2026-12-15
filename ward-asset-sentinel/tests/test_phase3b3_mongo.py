"""Comprehensive Phase 3B-3 tests for MongoDB work-order listing, assignment/capacity,
technician completion with GridFS, officer verification/rejection, structured chat bridge,
concurrency guards, and rollback safety.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import io
import json
import os
import threading
import uuid

import pytest
from pymongo.errors import OperationFailure
from werkzeug.security import generate_password_hash

from tests.test_phase3b1_mongo import (
    FakeMongoManager,
    H,
    StrictInMemoryDatabase,
    _login,
    _seed_migrated_baseline,
)
from tests.test_phase3b2_mongo import FakeGridFSBucket, _make_png_bytes, _seed_phase3b2_extras
from ward import mongo, risk, service
from ward.app import close_app_storage, create_app
from ward.repositories import MongoWorkflowService


def _seed_phase3b3_orders(db: StrictInMemoryDatabase):
    now = datetime.now(timezone.utc)
    today_dt = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)

    # Set initial active_order_count=1 for USR-00004 (electric) matching migrated WO-00001 on SL-014
    db["users"].update_one({"user_id": "USR-00004"}, {"$set": {"active_order_count": 1}})
    # Seed pump technician + water pump & preventive road asset for rich verification scenarios
    db["users"].insert_one({
        "user_id": "USR-00007",
        "legacy_user_id": 7,
        "username": "pump",
        "full_name": "Pump mech",
        "password_hash": generate_password_hash("tech12345"),
        "role": "technician",
        "source_role": "technician",
        "status": "active",
        "supervisor_id": "USR-00002",
        "assigned_area_ids": ["AREA-WARD-DEMO"],
        "skills": ["mechanical"],
        "availability_status": "available",
        "workload_capacity": 2,
        "active_order_count": 0,
        "legacy_team_name": "Pump mechanics",
        "created_at": now,
        "updated_at": now,
    })
    # Also add second Electrical technician (same team, different user_id) to test explicit assignee check
    db["users"].insert_one({
        "user_id": "USR-00008",
        "legacy_user_id": 8,
        "username": "electric2",
        "full_name": "Second Electrician",
        "password_hash": generate_password_hash("tech12345"),
        "role": "technician",
        "source_role": "technician",
        "status": "active",
        "supervisor_id": "USR-00002",
        "assigned_area_ids": ["AREA-WARD-DEMO"],
        "skills": ["electrical"],
        "availability_status": "available",
        "workload_capacity": 3,
        "active_order_count": 0,
        "legacy_team_name": "Electrical crew",
        "created_at": now,
        "updated_at": now,
    })

    # Seed queued order WO-00002 on SL-022 (Electrical) & closed Electrical order WO-00003 for include_closed check
    db["work_orders"].insert_one({
        "work_order_id": "WO-00002",
        "legacy_order_id": 2,
        "asset_id": "SL-022",
        "area_id": "AREA-WARD-DEMO",
        "work_order_type": "complaint_check",
        "legacy_kind": "Complaint check",
        "is_active_standard_order": True,
        "source": "complaint",
        "legacy_source": "rules",
        "source_complaint_ids": [],
        "priority": "Medium",
        "risk_score_at_creation": 25,
        "risk_band_at_creation": "Medium",
        "reason": "Site check queued",
        "safety_hazard": False,
        "escalated": False,
        "is_overdue": False,
        "status": "queued",
        "assignee_id": None,
        "supervisor_id": "USR-00002",
        "legacy_team_name": None,
        "assignment_override": None,
        "progress_updates": [],
        "completion_evidence": None,
        "verification": {"supervisor_approval_required": False},
        "rejection_history": [],
        "created_at": now,
        "due_date": today_dt + timedelta(days=5),
    })
    db["work_orders"].insert_one({
        "work_order_id": "WO-00003",
        "legacy_order_id": 3,
        "asset_id": "SL-022",
        "area_id": "AREA-WARD-DEMO",
        "work_order_type": "preventive_maintenance",
        "legacy_kind": "Preventive inspection",
        "is_active_standard_order": False,
        "source": "scheduler",
        "legacy_source": "rules",
        "source_complaint_ids": [],
        "priority": "Low",
        "risk_score_at_creation": 10,
        "risk_band_at_creation": "Low",
        "reason": "Historical closed order",
        "safety_hazard": False,
        "escalated": False,
        "is_overdue": False,
        "status": "closed",
        "assignee_id": "USR-00004",
        "supervisor_id": "USR-00002",
        "legacy_team_name": "Electrical crew",
        "assignment_override": None,
        "progress_updates": [],
        "completion_evidence": {"submitted_by": "USR-00004", "notes": "Completed earlier", "photo_storage_key": None},
        "verification": {"supervisor_approval_required": False, "decision": "approved", "verified_by": "USR-00002"},
        "rejection_history": [],
        "created_at": today_dt - timedelta(days=20),
        "due_date": today_dt - timedelta(days=15),
        "resolved_at": today_dt - timedelta(days=14),
    })


@pytest.fixture
def phase3b3_env(tmp_path, monkeypatch):
    for var in ("MONGO_URI", "MONGO_DB_NAME", "MONGO_TEST_URI", "MONGO_TEST_DB_NAME", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    db = StrictInMemoryDatabase()
    bucket = FakeGridFSBucket()
    _seed_migrated_baseline(db)
    _seed_phase3b2_extras(db, bucket)
    _seed_phase3b3_orders(db)
    mgr = FakeMongoManager(db)
    app = create_app(
        tmp_path,
        ai_in_background=False,
        storage_backend="mongodb",
        enable_scheduler="0",
        mongo_manager=mgr,
        verify_mongo_on_startup=False,
        gridfs_bucket_factory=lambda _db: bucket,
    )
    yield app, db, bucket, mgr, tmp_path
    close_app_storage(app)


# ---------------------------------------------------------------------------
# A. GET /api/orders Listing, RBAC, Sorting, Enrichment & No N+1
# ---------------------------------------------------------------------------


def test_mongo_orders_listing_rbac_sort_enrichment_and_batch_queries(phase3b3_env, monkeypatch):
    app, db, _, _, _ = phase3b3_env
    cit, _ = _login(app, "citizen", "citizen123")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")
    elec, _ = _login(app, "electric", "tech12345")
    pump, _ = _login(app, "pump", "tech12345")

    assert app.test_client().get("/api/orders").status_code == 401
    assert cit.get("/api/orders").status_code == 403

    # Add orphan work order missing its asset doc to verify graceful handling
    now = datetime.now(timezone.utc)
    db["work_orders"].insert_one({
        "work_order_id": "WO-00004",
        "legacy_order_id": 4,
        "asset_id": "GHOST-01",
        "area_id": "AREA-WARD-DEMO",
        "work_order_type": "repair",
        "legacy_kind": "Corrective repair",
        "is_active_standard_order": False,
        "source": "complaint",
        "legacy_source": "rules",
        "source_complaint_ids": [],
        "priority": "High",
        "risk_score_at_creation": 55,
        "risk_band_at_creation": "High",
        "reason": "Orphan asset order",
        "safety_hazard": False,
        "escalated": True,
        "is_overdue": False,
        "status": "queued",
        "progress_updates": [],
        "verification": {"supervisor_approval_required": True},
        "rejection_history": [],
        "created_at": now,
        "due_date": now + timedelta(days=2),
    })

    # Instrument find() calls to verify no N+1 query scaling on asset/complaint lookups
    find_calls = {"assets": 0, "complaints": 0, "maintenance": 0}
    orig_assets_find = db["assets"].find
    orig_cmp_find = db["complaints"].find
    orig_mnt_find = db["maintenance_history"].find
    monkeypatch.setattr(db["assets"], "find", lambda *a, **kw: (find_calls.__setitem__("assets", find_calls["assets"] + 1) or orig_assets_find(*a, **kw)))
    monkeypatch.setattr(db["complaints"], "find", lambda *a, **kw: (find_calls.__setitem__("complaints", find_calls["complaints"] + 1) or orig_cmp_find(*a, **kw)))
    monkeypatch.setattr(db["maintenance_history"], "find", lambda *a, **kw: (find_calls.__setitem__("maintenance", find_calls["maintenance"] + 1) or orig_mnt_find(*a, **kw)))

    all_emp = emp.get("/api/orders").get_json()
    assert len(all_emp) == 4
    assert find_calls == {"assets": 1, "complaints": 1, "maintenance": 1}

    # Verify sort: open escalated first (WO-4), then open non-escalated due ascending (WO-1, WO-2), then closed (WO-3)
    assert [o["id"] for o in all_emp] == [4, 1, 2, 3]
    req_keys = {
        "id", "asset_id", "asset_name", "place", "kind", "reason", "source",
        "due_on", "status", "team", "escalated", "note", "photo", "ai_check",
        "closed_on", "created_on", "lat", "lng", "risk", "complaints",
    }
    assert req_keys.issubset(all_emp[1].keys())
    assert all_emp[1]["asset_id"] == "SL-014" and len(all_emp[1]["complaints"]) == 3

    # Technician scoping + include_closed + ignoring caller-supplied team override
    elec_open = elec.get("/api/orders?team=Pump%20mechanics").get_json()
    assert [o["id"] for o in elec_open] == [1]
    elec_all = elec.get("/api/orders?include_closed=1").get_json()
    assert [o["id"] for o in elec_all] == [1, 3]
    assert pump.get("/api/orders?include_closed=1").get_json() == []
    assert adm.get("/api/orders").status_code == 200


# ---------------------------------------------------------------------------
# B. Assignment, Skill/Capacity Validation & Concurrency Safety
# ---------------------------------------------------------------------------


def test_mongo_order_assignment_rbac_skill_and_concurrent_capacity(phase3b3_env):
    app, db, _, _, _ = phase3b3_env
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")
    tech, _ = _login(app, "electric", "tech12345")
    cit, _ = _login(app, "citizen", "citizen123")

    # RBAC preserved: admin-only
    assert emp.post("/api/orders/2/assign", json={"team": "Electrical crew"}, headers=H).status_code == 403
    assert tech.post("/api/orders/2/assign", json={"team": "Electrical crew"}, headers=H).status_code == 403
    assert cit.post("/api/orders/2/assign", json={"team": "Electrical crew"}, headers=H).status_code == 403

    # Invalid team, skill mismatch, closed order, and missing order rejected (400)
    assert adm.post("/api/orders/2/assign", json={"team": "Ghost crew"}, headers=H).status_code == 400
    assert adm.post("/api/orders/2/assign", json={"team": "Civil crew"}, headers=H).status_code == 400
    assert adm.post("/api/orders/3/assign", json={"team": "Electrical crew"}, headers=H).status_code == 400
    assert adm.post("/api/orders/999/assign", json={"team": "Electrical crew"}, headers=H).status_code == 400

    # Valid assignment succeeds and increments technician active_order_count
    assert adm.post("/api/orders/2/assign", json={"team": "Electrical crew"}, headers=H).status_code == 200
    wo2 = db["work_orders"].find_one({"legacy_order_id": 2})
    assert wo2["status"] == "assigned" and wo2["legacy_team_name"] == "Electrical crew"
    assert db["users"].find_one({"user_id": "USR-00004"})["active_order_count"] == 2

    # Concurrent assignment race on remaining Electrical capacity (capacity=3, current load=2 -> only 1 slot free)
    now = datetime.now(timezone.utc)
    for oid in (10, 11):
        aid = f"SL-C{oid}"
        base_asset = dict(db["assets"].find_one({"asset_id": "SL-022"}))
        base_asset.pop("_id", None)
        base_asset["asset_id"] = aid
        base_asset["active_standard_order"] = None
        db["assets"].insert_one(base_asset)
        db["work_orders"].insert_one({
            "work_order_id": f"WO-{oid:05d}",
            "legacy_order_id": oid,
            "asset_id": aid,
            "area_id": "AREA-WARD-DEMO",
            "work_order_type": "repair",
            "legacy_kind": "Corrective repair",
            "is_active_standard_order": True,
            "source": "complaint",
            "source_complaint_ids": [],
            "priority": "Medium",
            "risk_score_at_creation": 30,
            "risk_band_at_creation": "Medium",
            "reason": "Race test",
            "safety_hazard": False,
            "escalated": False,
            "is_overdue": False,
            "status": "queued",
            "progress_updates": [],
            "verification": {"supervisor_approval_required": False},
            "rejection_history": [],
            "created_at": now,
            "due_date": now + timedelta(days=5),
        })

    wf = MongoWorkflowService(db)
    admin_actor = {"user_id": "USR-00003", "role": "admin", "name": "Administrator"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(wf.assign_work_order, order_id=10, team="Electrical crew", actor=admin_actor)
        f2 = pool.submit(wf.assign_work_order, order_id=11, team="Electrical crew", actor=admin_actor)
        outcomes = []
        for f in (f1, f2):
            try:
                outcomes.append(("ok", f.result()))
            except Exception as exc:
                outcomes.append(("err", str(exc)))

    assert sum(1 for k, _ in outcomes if k == "ok") == 1
    assert sum(1 for k, msg in outcomes if k == "err" and "no free capacity" in msg) == 1
    assigned_elec = [w for w in db["work_orders"].docs if w.get("legacy_team_name") == "Electrical crew" and w["status"] in ("assigned", "review")]
    assert len(assigned_elec) == 3
    assert db["users"].find_one({"user_id": "USR-00004"})["active_order_count"] == 3


# ---------------------------------------------------------------------------
# C. Technician Completion, GridFS Evidence, Concurrency & Photo Authorization
# ---------------------------------------------------------------------------


def test_mongo_order_submit_gridfs_concurrency_and_photo_access(phase3b3_env):
    app, db, bucket, _, tmp_path = phase3b3_env
    elec1, _ = _login(app, "electric", "tech12345")
    elec2, _ = _login(app, "electric2", "tech12345")
    civil, _ = _login(app, "civil", "tech12345")
    emp, _ = _login(app, "officer", "officer123")
    cit, _ = _login(app, "citizen", "citizen123")

    # Wrong role, wrong team, wrong explicit assignee, queued/closed status, missing note/photo/invalid/oversized
    assert emp.post("/api/orders/1/submit", data={"note": "done", "photo": (io.BytesIO(_make_png_bytes(size=(50, 50))), "p.png")}, headers=H).status_code == 403
    assert civil.post("/api/orders/1/submit", data={"note": "done", "photo": (io.BytesIO(_make_png_bytes(size=(50, 50))), "p.png")}, headers=H).status_code == 400
    assert elec2.post("/api/orders/1/submit", data={"note": "done", "photo": (io.BytesIO(_make_png_bytes(size=(50, 50))), "p.png")}, headers=H).status_code == 400
    assert elec1.post("/api/orders/2/submit", data={"note": "done", "photo": (io.BytesIO(_make_png_bytes(size=(50, 50))), "p.png")}, headers=H).status_code == 400
    assert elec1.post("/api/orders/1/submit", data={"note": "   ", "photo": (io.BytesIO(_make_png_bytes(size=(50, 50))), "p.png")}, headers=H).status_code == 400
    assert elec1.post("/api/orders/1/submit", data={"note": "Done"}, headers=H).status_code == 400
    assert elec1.post("/api/orders/1/submit", data={"note": "Done", "photo": (io.BytesIO(b"junk"), "bad.png")}, headers=H).status_code == 400
    assert elec1.post("/api/orders/1/submit", data={"note": "Done", "photo": (io.BytesIO(b"x" * (6 * 1024 * 1024 + 50)), "big.jpg")}, headers=H).status_code == 413

    # DB failure after GridFS upload deletes only the newly uploaded file
    before_files = set(bucket._files.keys())
    db["attachments"].fail_with = OperationFailure("att write fail")
    try:
        res_fail = elec1.post(
            "/api/orders/1/submit",
            data={"note": "Attempt 1", "photo": (io.BytesIO(_make_png_bytes(size=(60, 60))), "p.png")},
            headers=H,
        )
        assert res_fail.status_code == 503
        assert set(bucket._files.keys()) == before_files
    finally:
        db["attachments"].fail_with = None
    assert db["work_orders"].find_one({"legacy_order_id": 1})["status"] == "assigned"

    # Concurrent double submit: only 1 moves assigned -> review and only 1 GridFS completion file survives
    wf = MongoWorkflowService(db, bucket=bucket)
    tech_actor = {"user_id": "USR-00004", "role": "technician", "team": "Electrical crew", "name": "Electrician"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        def _do_submit():
            up = type("U", (), {"filename": "proof.png", "stream": io.BytesIO(_make_png_bytes(size=(80, 80)))})()
            return wf.submit_work_order(order_id=1, note="Replaced driver module", photo_upload=up, actor=tech_actor)

        f1, f2 = pool.submit(_do_submit), pool.submit(_do_submit)
        res_list = []
        for f in (f1, f2):
            try:
                res_list.append(("ok", f.result()))
            except Exception as exc:
                res_list.append(("err", str(exc)))

    assert sum(1 for k, _ in res_list if k == "ok") == 1
    assert len(bucket._files) == len(before_files) + 1
    assert list((tmp_path / "uploads").iterdir()) == []

    # Follow-up sequential duplicate submit also rejected (400)
    assert elec1.post("/api/orders/1/submit", data={"note": "Dup", "photo": (io.BytesIO(_make_png_bytes(size=(50, 50))), "p.png")}, headers=H).status_code == 400

    wo1 = db["work_orders"].find_one({"legacy_order_id": 1})
    assert wo1["status"] == "review" and wo1["completion_evidence"]["ai_check"] is None
    photo_key = wo1["completion_evidence"]["photo_storage_key"]

    # Photo access control: staff & assigned technician allowed; citizen, Civil tech, & other Electrical tech denied (404)
    assert emp.get(f"/api/photos/{photo_key}").status_code == 200
    assert elec1.get(f"/api/photos/{photo_key}").status_code == 200
    assert civil.get(f"/api/photos/{photo_key}").status_code == 404
    assert elec2.get(f"/api/photos/{photo_key}").status_code == 404
    assert cit.get(f"/api/photos/{photo_key}").status_code == 404


# ---------------------------------------------------------------------------
# D. Verification Approval, Rejection, Condition Conversions & Rollback
# ---------------------------------------------------------------------------


def test_mongo_order_verification_reject_approve_and_condition_rules(phase3b3_env):
    app, db, bucket, _, _ = phase3b3_env
    elec1, _ = _login(app, "electric", "tech12345")
    pump, _ = _login(app, "pump", "tech12345")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")
    cit, _ = _login(app, "citizen", "citizen123")

    # Submit WO-1 into review first
    assert elec1.post("/api/orders/1/submit", data={"note": "Done v1", "photo": (io.BytesIO(_make_png_bytes(size=(60, 60))), "p1.png")}, headers=H).status_code == 200
    proof1_key = db["work_orders"].find_one({"legacy_order_id": 1})["completion_evidence"]["photo_storage_key"]
    files_count_after_sub1 = len(bucket._files)

    # RBAC & strict boolean checks
    assert elec1.post("/api/orders/1/verify", json={"approved": True}, headers=H).status_code == 403
    assert cit.post("/api/orders/1/verify", json={"approved": True}, headers=H).status_code == 403
    assert emp.post("/api/orders/1/verify", json={"approved": "maybe"}, headers=H).status_code == 400
    assert emp.post("/api/orders/2/verify", json={"approved": True}, headers=H).status_code == 400

    # String "false" MUST reject cleanly (never truthy approval!), retain evidence in rejection_history & keep GridFS intact
    rej = emp.post("/api/orders/1/verify", json={"approved": "false", "comment": "Pole still flickers"}, headers=H)
    assert rej.status_code == 200
    wo1_rej = db["work_orders"].find_one({"legacy_order_id": 1})
    assert wo1_rej["status"] == "assigned"
    assert wo1_rej["completion_evidence"] is None
    assert len(wo1_rej["rejection_history"]) == 1
    assert wo1_rej["rejection_history"][0]["prior_evidence"]["photo_storage_key"] == proof1_key
    assert len(bucket._files) == files_count_after_sub1  # GridFS binary NOT deleted!
    assert db["attachments"].find_one({"storage_key": proof1_key}) is not None
    # Active orders view no longer exposes rejected proof as current photo; staff retain audit access; technicians denied
    wo1_view = next(o for o in emp.get("/api/orders").get_json() if o["id"] == 1)
    assert wo1_view["photo"] is None
    assert emp.get(f"/api/photos/{proof1_key}").status_code == 200
    assert elec1.get(f"/api/photos/{proof1_key}").status_code == 404
    assert cit.get(f"/api/photos/{proof1_key}").status_code == 404

    # Resubmit and verify transaction rollback on audit failure before final approval
    # Note: rejection above also ran _dispatch_queued_orders(), assigning queued WO-00002 to Electrical crew (USR-00004)
    wo2_after_rej = db["work_orders"].find_one({"legacy_order_id": 2})
    assert wo2_after_rej["status"] == "assigned"
    assert elec1.post("/api/orders/1/submit", data={"note": "Replaced full fixture", "photo": (io.BytesIO(_make_png_bytes(size=(60, 60))), "p2.png")}, headers=H).status_code == 200
    pre_approve_count = db["users"].find_one({"user_id": "USR-00004"})["active_order_count"]
    assert pre_approve_count == 2
    db["audit_logs"].fail_with = OperationFailure("audit failure mid-verify")
    try:
        assert emp.post("/api/orders/1/verify", json={"approved": True, "replaced": True}, headers=H).status_code == 503
        assert db["work_orders"].find_one({"legacy_order_id": 1})["status"] == "review"
        assert db["assets"].find_one({"asset_id": "SL-014"})["condition_rating"] == 4
        assert db["users"].find_one({"user_id": "USR-00004"})["active_order_count"] == pre_approve_count
        assert db["complaints"].find_one({"complaint_id": "CMP-000001"})["status"] != "resolved"
    finally:
        db["audit_logs"].fail_with = None

    # Now approve WITH replaced=True -> closed, replaced_on updated, condition_rating=1 (Best), complaints resolved, count decremented
    app_res = emp.post("/api/orders/1/verify", json={"approved": True, "replaced": True, "comment": "Verified new lamp"}, headers=H)
    assert app_res.status_code == 200
    assert emp.post("/api/orders/1/verify", json={"approved": True}, headers=H).status_code == 400  # double verify rejected!

    wo1_closed = db["work_orders"].find_one({"legacy_order_id": 1})
    assert wo1_closed["status"] == "closed" and wo1_closed["is_active_standard_order"] is False
    assert db["users"].find_one({"user_id": "USR-00004"})["active_order_count"] == pre_approve_count - 1
    sl014 = db["assets"].find_one({"asset_id": "SL-014"})
    assert sl014["condition_rating"] == 1 and sl014["replaced_on"] is not None and sl014["active_standard_order"] is None
    assert sl014["latest_risk"]["score"] < 35 and sl014["latest_risk"]["recurring_failure"] is False
    assert db["complaints"].find_one({"complaint_id": "CMP-000001"})["status"] == "resolved"
    assert db["maintenance_history"].find_one({"work_order_id": "WO-00001", "record_type": "replacement"}) is not None

    # Non-preventive repair (replaced=False) on Worst(5) water pump -> canonical min(5, 2) = 2 (legacy MAX(cond,4) = 4)
    now = datetime.now(timezone.utc)
    wp_id = adm.post("/api/assets", json={"type": "Water pump", "name": "Pump 9", "place": "Zone 2", "criticality": 5, "map_x": 150, "map_y": 150}, headers=H).get_json()["id"]
    assert emp.post(f"/api/assets/{wp_id}/inspections", json={"condition": 1, "findings": "Seized"}, headers=H).status_code == 200
    wo_wp = db["work_orders"].find_one({"asset_id": wp_id, "is_active_standard_order": True})
    assert wo_wp is not None and wo_wp["legacy_team_name"] == "Pump mechanics"
    oid_wp = wo_wp["legacy_order_id"]
    assert pump.post(f"/api/orders/{oid_wp}/submit", data={"note": "Overhauled bearings", "photo": (io.BytesIO(_make_png_bytes(size=(50, 50))), "wp.png")}, headers=H).status_code == 200
    assert emp.post(f"/api/orders/{oid_wp}/verify", json={"approved": True, "replaced": False}, headers=H).status_code == 200
    wp_after = db["assets"].find_one({"asset_id": wp_id})
    assert wp_after["condition_rating"] == 2 and wp_after["replaced_on"] is None

    # Preventive maintenance approval preserves condition_rating (does NOT improve poor condition_rating=5 -> 2)
    rd_id = adm.post("/api/assets", json={"type": "Road segment", "name": "Rd 5", "place": "Ave 1", "criticality": 2, "map_x": 100, "map_y": 100}, headers=H).get_json()["id"]
    db["assets"].update_one({"asset_id": rd_id}, {"$set": {"condition_rating": 5}})
    db["work_orders"].insert_one({
        "work_order_id": "WO-00060",
        "legacy_order_id": 60,
        "asset_id": rd_id,
        "area_id": "AREA-WARD-DEMO",
        "work_order_type": "preventive_maintenance",
        "legacy_kind": risk.KINDS[0],
        "is_active_standard_order": True,
        "source": "scheduler",
        "source_complaint_ids": [],
        "priority": "Low",
        "risk_score_at_creation": 25,
        "risk_band_at_creation": "Low",
        "reason": "Routine due",
        "safety_hazard": False,
        "escalated": False,
        "is_overdue": False,
        "status": "review",
        "progress_updates": [],
        "verification": {"supervisor_approval_required": False},
        "rejection_history": [],
        "created_at": now,
        "due_date": now + timedelta(days=5),
    })
    assert emp.post("/api/orders/60/verify", json={"approved": True, "replaced": False}, headers=H).status_code == 200
    assert db["assets"].find_one({"asset_id": rd_id})["condition_rating"] == 5  # unchanged!


# ---------------------------------------------------------------------------
# E. Structured Chat Action Bridge for Phase 3B-3 + Spoofing Protection
# ---------------------------------------------------------------------------


def test_structured_chat_work_order_actions_and_spoofing_protection(phase3b3_env, monkeypatch):
    from ward import agent as ward_agent
    from ward import db as sqlite_db

    app, db, _, _, tmp_path = phase3b3_env
    monkeypatch.setattr(ward_agent, "run_chat_tool", lambda *a, **k: pytest.fail("agent.run_chat_tool must not run in MongoDB mode"))
    monkeypatch.setattr(ward_agent, "chat_for_user", lambda *a, **k: pytest.fail("agent.chat_for_user must not run in MongoDB mode"))
    monkeypatch.setattr(ward_agent, "call_model", lambda *a, **k: pytest.fail("External LLM must not be called"))
    monkeypatch.setattr(sqlite_db, "connect", lambda *a, **k: pytest.fail("SQLite connect must not run"))

    cit, _ = _login(app, "citizen", "citizen123")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")
    elec1, _ = _login(app, "electric", "tech12345")

    # list_my_work_orders: technician only
    assert cit.post("/api/agent/chat", json={"action": {"tool": "list_my_work_orders", "args": {}}}, headers=H).status_code == 400
    assert emp.post("/api/agent/chat", json={"action": {"tool": "list_my_work_orders", "args": {}}}, headers=H).status_code == 400
    assert adm.post("/api/agent/chat", json={"action": {"tool": "list_my_work_orders", "args": {}}}, headers=H).status_code == 400
    tech_list = elec1.post("/api/agent/chat", json={"action": {"tool": "list_my_work_orders", "args": {}}}, headers=H)
    assert tech_list.status_code == 200
    assert [o["id"] for o in tech_list.get_json()["result"]] == [1, 3]

    # Spoofed fields in action args rejected cleanly (400)
    assert elec1.post("/api/agent/chat", json={"action": {"tool": "list_my_work_orders", "args": {"team": "Pump mechanics"}}}, headers=H).status_code == 400
    assert adm.post("/api/agent/chat", json={"action": {"tool": "assign_team", "args": {"order_id": 2, "team": "Electrical crew", "role": "admin", "status": "closed"}}}, headers=H).status_code == 400
    assert emp.post("/api/agent/chat", json={"action": {"tool": "verify_work_order", "args": {"order_id": 1, "approved": True, "verified_by": "USR-00003"}}}, headers=H).status_code == 400

    # assign_team: admin only -> assigns WO-2
    assert emp.post("/api/agent/chat", json={"action": {"tool": "assign_team", "args": {"order_id": 2, "team": "Electrical crew"}}}, headers=H).status_code == 400
    assert elec1.post("/api/agent/chat", json={"action": {"tool": "assign_team", "args": {"order_id": 2, "team": "Electrical crew"}}}, headers=H).status_code == 400
    asg = adm.post("/api/agent/chat", json={"action": {"tool": "assign_team", "args": {"order_id": 2, "team": "Electrical crew"}}}, headers=H)
    assert asg.status_code == 200 and asg.get_json()["result"] == "assigned"

    # complete_work_order: technician only, requires photo + note, calls same GridFS service
    assert emp.post("/api/agent/chat", json={"action": {"tool": "complete_work_order", "args": {"order_id": 2, "note": "x"}}}, headers=H).status_code == 400
    assert elec1.post("/api/agent/chat", json={"action": {"tool": "complete_work_order", "args": {"order_id": 2, "note": "No photo"}}}, headers=H).status_code == 400
    comp_res = elec1.post(
        "/api/agent/chat",
        data={
            "action": json.dumps({"tool": "complete_work_order", "args": {"order_id": 2, "note": "Fixed via wizard"}}),
            "photo": (io.BytesIO(_make_png_bytes(size=(70, 70))), "wiz_done.png"),
        },
        headers=H,
    )
    assert comp_res.status_code == 200 and comp_res.get_json()["result"] == {"order_id": 2, "status": "review"}
    assert list((tmp_path / "uploads").iterdir()) == []

    # verify_work_order: officer/admin only, strict boolean checks
    assert elec1.post("/api/agent/chat", json={"action": {"tool": "verify_work_order", "args": {"order_id": 2, "approved": True}}}, headers=H).status_code == 400
    ver_res = emp.post("/api/agent/chat", json={"action": {"tool": "verify_work_order", "args": {"order_id": 2, "approved": True, "replaced": False, "comment": "Good"}}}, headers=H)
    assert ver_res.status_code == 200 and ver_res.get_json()["result"] == {"order_id": 2, "approved": True}
    assert db["work_orders"].find_one({"legacy_order_id": 2})["status"] == "closed"

    # Remaining unmigrated Phase 3B-4D..4E tools/routes stay 503; unknown remains 400; Phase 3B-4B/4C return 200
    assert adm.post("/api/orders/1/check-photo", json={}, headers=H).status_code == 503
    assert adm.post("/api/agent/chat", json={"action": {"tool": "record_triage", "args": {"complaint_id": 1, "category": "Lighting", "urgency": "high"}}}, headers=H).status_code == 503
    assert adm.post("/api/agent/run", json={}, headers=H).status_code == 200
    assert adm.post("/api/agent/chat", json={"action": {"tool": "run_planning_cycle", "args": {}}}, headers=H).status_code == 200
    assert adm.post("/api/agent/chat", json={"action": {"tool": "nonexistent_tool", "args": {}}}, headers=H).status_code == 400
    assert cit.post("/api/agent/chat", json={"message": "Hello bot"}, headers=H).status_code == 200


# ---------------------------------------------------------------------------
# F. Audit Part 1-6: All 10 Capacity Scenarios, Transitions & Barrier Races
# ---------------------------------------------------------------------------


def _mk_asset_and_order(db, bucket, *, oid: int, aid: str, asset_type: str = "streetlight", status: str = "queued", team: str | None = None, assignee_id: str | None = None, standard: bool = True):
    now = datetime.now(timezone.utc)
    if not db["assets"].find_one({"asset_id": aid}):
        base = dict(db["assets"].find_one({"asset_id": "SL-022"}))
        base.pop("_id", None)
        base["asset_id"] = aid
        base["asset_type"] = asset_type
        base["asset_name"] = f"Audit Asset {aid}"
        base["active_standard_order"] = None
        db["assets"].insert_one(base)
    wo_id = f"WO-{oid:05d}"
    db["work_orders"].insert_one({
        "work_order_id": wo_id,
        "legacy_order_id": oid,
        "asset_id": aid,
        "area_id": "AREA-WARD-DEMO",
        "work_order_type": "repair",
        "legacy_kind": "Corrective repair",
        "is_active_standard_order": standard,
        "source": "complaint",
        "legacy_source": "rules",
        "source_complaint_ids": [],
        "priority": "Medium",
        "risk_score_at_creation": 30,
        "risk_band_at_creation": "Medium",
        "reason": f"Order {oid}",
        "safety_hazard": False,
        "escalated": False,
        "is_overdue": False,
        "status": status,
        "assignee_id": assignee_id,
        "supervisor_id": "USR-00002",
        "legacy_team_name": team,
        "assignment_override": None,
        "progress_updates": [],
        "completion_evidence": ({"submitted_by": assignee_id or "USR-00004", "notes": "done", "photo_storage_key": None} if status == "review" else None),
        "verification": {"supervisor_approval_required": False},
        "rejection_history": [],
        "created_at": now,
        "due_date": now + timedelta(days=5),
    })


def test_capacity_counter_all_10_scenarios_and_concurrent_missing_counter(tmp_path):
    """Covers Part 1 scenarios 1..10 including missing, stale-low, stale-high, over-cap & concurrent barrier."""
    db = StrictInMemoryDatabase()
    bucket = FakeGridFSBucket()
    _seed_migrated_baseline(db)
    _seed_phase3b2_extras(db, bucket)

    # Set team capacity=5 for Electrical crew & add second electrical team for reassignment scenarios
    db["risk_policies"].update_one(
        {"policy_id": "POLICY-DEFAULT"},
        {"$set": {"legacy_teams": [
            {"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 5},
            {"legacy_team_name": "Electrical backup", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 5},
        ]}},
    )
    now = datetime.now(timezone.utc)
    db["users"].insert_one({
        "user_id": "USR-00099", "legacy_user_id": 99, "username": "elecbackup", "full_name": "Elec Backup",
        "password_hash": generate_password_hash("tech12345"), "role": "technician", "source_role": "technician",
        "status": "active", "supervisor_id": "USR-00002", "assigned_area_ids": ["AREA-WARD-DEMO"],
        "skills": ["electrical"], "availability_status": "available", "workload_capacity": 5,
        "active_order_count": 0, "legacy_team_name": "Electrical backup", "created_at": now, "updated_at": now,
    })

    wf = MongoWorkflowService(db, bucket=bucket)
    admin_actor = {"user_id": "USR-00003", "role": "admin", "name": "Admin"}
    staff_actor = {"user_id": "USR-00002", "role": "employee", "name": "Officer"}

    # Scenario 1: Zero existing active orders on Electrical backup (missing counter)
    assert db["counters"].find_one({"_id": "CAP::Electrical backup"}) is None
    assert wf.work_order_repo.acquire_team_slot("Electrical backup", 5) is True
    assert db["counters"].find_one({"_id": "CAP::Electrical backup"})["seq"] == 1
    wf.work_order_repo.release_team_slot("Electrical backup")
    assert db["counters"].find_one({"_id": "CAP::Electrical backup"})["seq"] == 0

    # Clear pre-seeded WO-1 so we control exact active counts for scenarios 2..5
    db["work_orders"].delete_one({"work_order_id": "WO-00001"})
    db["assets"].update_one({"asset_id": "SL-014"}, {"$set": {"active_standard_order": None}})

    # Scenario 2 & 3: 3 pre-existing active orders (2 assigned + 1 in_progress) with NO counter -> permits ONLY 2 more!
    _mk_asset_and_order(db, bucket, oid=101, aid="SL-A1", status="assigned", team="Electrical crew", assignee_id="USR-00004")
    _mk_asset_and_order(db, bucket, oid=102, aid="SL-A2", status="assigned", team="Electrical crew", assignee_id="USR-00004")
    _mk_asset_and_order(db, bucket, oid=103, aid="SL-A3", status="in_progress", team="Electrical crew", assignee_id="USR-00004")
    _mk_asset_and_order(db, bucket, oid=104, aid="SL-A4", status="queued")
    _mk_asset_and_order(db, bucket, oid=105, aid="SL-A5", status="queued")
    _mk_asset_and_order(db, bucket, oid=106, aid="SL-A6", status="queued")
    assert db["counters"].find_one({"_id": "CAP::Electrical crew"}) is None

    # Scenario 6: Missing counter under CONCURRENT barrier (5 threads try to acquire 1 slot each simultaneously!)
    for idx in range(104, 109):
        if not db["work_orders"].find_one({"legacy_order_id": idx}):
            _mk_asset_and_order(db, bucket, oid=idx, aid=f"SL-A{idx}", status="queued")

    barrier = threading.Barrier(5)

    def _race_missing(order_id: int):
        barrier.wait(timeout=5)
        try:
            return ("ok", wf.assign_work_order(order_id=order_id, team="Electrical crew", actor=admin_actor))
        except Exception as exc:
            return ("err", str(exc))

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_race_missing, [104, 105, 106, 107, 108]))

    assert sum(1 for k, _ in results if k == "ok") == 2
    assert sum(1 for k, m in results if k == "err" and "no free capacity" in m) == 3
    assert wf.work_order_repo.active_team_load("Electrical crew") == 5
    assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 5

    # Scenario 4: Team at exact capacity (5/5), even after deleting counter, blocks 6th
    remaining_queued = sorted(
        w["legacy_order_id"] for w in db["work_orders"].docs if w["status"] == "queued"
    )
    assert len(remaining_queued) >= 1
    q_extra = remaining_queued[0]
    db["counters"].delete_one({"_id": "CAP::Electrical crew"})
    with pytest.raises(service.Refused, match="no free capacity"):
        wf.assign_work_order(order_id=q_extra, team="Electrical crew", actor=admin_actor)

    # Scenario 5: Team ALREADY over capacity (6 active orders for cap 5, stale-low counter=1) -> raises to 6 and blocks!
    _mk_asset_and_order(db, bucket, oid=109, aid="SL-A109", status="assigned", team="Electrical crew", assignee_id="USR-00004")
    db["counters"].find_one_and_update({"_id": "CAP::Electrical crew"}, {"$set": {"seq": 1}}, upsert=True)
    with pytest.raises(service.Refused, match="no free capacity"):
        wf.assign_work_order(order_id=q_extra, team="Electrical crew", actor=admin_actor)
    assert wf.work_order_repo.ensure_capacity_counter_synced("Electrical crew")["seq"] == 6

    # Scenario 7a: Stale LOW counter (4 active, cap=5, counter manually poisoned to seq=1) -> allows ONLY 1, never 4!
    for w_rm in list(db["work_orders"].find({"legacy_team_name": "Electrical crew"})):
        if wf.work_order_repo.active_team_load("Electrical crew") <= 4:
            break
        if w_rm["work_order_id"] not in ("WO-00101", "WO-00102", "WO-00103"):
            db["work_orders"].delete_one({"work_order_id": w_rm["work_order_id"]})
    assert wf.work_order_repo.active_team_load("Electrical crew") == 4
    db["counters"].find_one_and_update({"_id": "CAP::Electrical crew"}, {"$set": {"seq": 1, "lease_ts": None}}, upsert=True)
    assert wf.assign_work_order(order_id=q_extra, team="Electrical crew", actor=admin_actor)["ok"] is True
    assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 5
    _mk_asset_and_order(db, bucket, oid=110, aid="SL-A110", status="queued")
    with pytest.raises(service.Refused, match="no free capacity"):
        wf.assign_work_order(order_id=110, team="Electrical crew", actor=admin_actor)

    # Scenario 7b: Stale HIGH counter (3 active: WO-00101..103, cap=5) with closed + missing ghost slots -> prunes safely & permits 111
    for w_extra in list(db["work_orders"].find({"legacy_team_name": "Electrical crew"})):
        if w_extra["work_order_id"] not in ("WO-00101", "WO-00102", "WO-00103"):
            db["work_orders"].delete_one({"work_order_id": w_extra["work_order_id"]})
    db["counters"].find_one_and_update(
        {"_id": "CAP::Electrical crew"},
        {"$set": {"seq": 5, "active_order_ids": ["WO-00101", "WO-00102", "WO-00103", "WO-CLOSED-GHOST", "WO-MOVED-GHOST"]}},
        upsert=True,
    )
    # Seed WO-CLOSED-GHOST as closed so _prune_provably_dead_slots removes both closed & missing ghost IDs atomically
    _mk_asset_and_order(db, bucket, oid=991, aid="SL-AG1", status="closed", team="Electrical crew")
    db["work_orders"].update_one({"legacy_order_id": 991}, {"$set": {"work_order_id": "WO-CLOSED-GHOST"}})
    _mk_asset_and_order(db, bucket, oid=111, aid="SL-A111", status="queued")
    assert wf.assign_work_order(order_id=111, team="Electrical crew", actor=admin_actor)["ok"] is True
    cap_111 = db["counters"].find_one({"_id": "CAP::Electrical crew"})
    assert cap_111["seq"] == 4 and set(cap_111["active_order_ids"]) == {"WO-00101", "WO-00102", "WO-00103", "WO-00111"}

    # Scenario 8: Reassigned order shifts slot Electrical crew (4 -> 3) to Electrical backup (0 -> 1)
    assert wf.assign_work_order(order_id=111, team="Electrical backup", actor=admin_actor)["ok"] is True
    assert wf.work_order_repo.active_team_load("Electrical crew") == 3
    assert wf.work_order_repo.active_team_load("Electrical backup") == 1
    assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 3
    assert db["counters"].find_one({"_id": "CAP::Electrical backup"})["seq"] == 1

    # Clear leftover unconsumed queued test orders before isolated Scenario 9 & 10 assertions
    for q_doc in list(db["work_orders"].find({"status": "queued"})):
        db["work_orders"].delete_one({"work_order_id": q_doc["work_order_id"]})

    # Scenario 9 & 10: Rejection preserves slot count; approval decrements slot & dispatches queued order!
    _mk_asset_and_order(db, bucket, oid=112, aid="SL-A112", status="review", team="Electrical backup", assignee_id="USR-00099")
    db["counters"].find_one_and_update({"_id": "CAP::Electrical backup"}, {"$set": {"seq": 2, "lease_ts": None}}, upsert=True)
    wf.verify_work_order(order_id=112, approved=False, comment="Redo", actor=staff_actor)
    assert db["work_orders"].find_one({"legacy_order_id": 112})["status"] == "assigned"
    assert db["counters"].find_one({"_id": "CAP::Electrical backup"})["seq"] == 2

    db["work_orders"].update_one({"legacy_order_id": 112}, {"$set": {"status": "review"}})
    # Force Electrical backup at capacity 5 to prove approval frees 1 slot cleanly without drift when dispatching queued order!
    db["risk_policies"].update_one(
        {"policy_id": "POLICY-DEFAULT"},
        {"$set": {"legacy_teams": [
            {"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 5},
            {"legacy_team_name": "Electrical backup", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 2},
        ]}},
    )
    _mk_asset_and_order(db, bucket, oid=113, aid="SL-A113", status="queued")
    wf.verify_work_order(order_id=112, approved=True, replaced=False, actor=staff_actor)
    assert db["work_orders"].find_one({"legacy_order_id": 112})["status"] == "closed"
    # Note: approving 112 (Backup cap=2: 2->1) immediately dispatches queued 113 to Electrical backup (least-loaded eligible team: 1 < 3)!
    wo113 = db["work_orders"].find_one({"legacy_order_id": 113})
    assert wo113["status"] == "assigned" and wo113["legacy_team_name"] == "Electrical backup"
    assert db["counters"].find_one({"_id": "CAP::Electrical backup"})["seq"] == 2
    assert wf.work_order_repo.active_team_load("Electrical backup") == 2


def test_assignment_transitions_and_barrier_concurrency(tmp_path):
    """Covers Part 2 transitions & Part 3 deterministic Barrier races (same-order assign, cross-team reassign, double verify, rollback)."""
    db = StrictInMemoryDatabase()
    bucket = FakeGridFSBucket()
    _seed_migrated_baseline(db)
    _seed_phase3b2_extras(db, bucket)
    now = datetime.now(timezone.utc)
    db["risk_policies"].update_one(
        {"policy_id": "POLICY-DEFAULT"},
        {"$set": {"legacy_teams": [
            {"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 4},
            {"legacy_team_name": "Electrical night", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 4},
            {"legacy_team_name": "Electrical express", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 4},
        ]}},
    )
    for uid, lid, uname, team in (
        ("USR-00010", 10, "enight", "Electrical night"),
        ("USR-00011", 11, "eexpress", "Electrical express"),
        ("USR-00012", 12, "electric2", "Electrical crew"),
    ):
        db["users"].insert_one({
            "user_id": uid, "legacy_user_id": lid, "username": uname, "full_name": uname,
            "password_hash": generate_password_hash("tech12345"), "role": "technician", "source_role": "technician",
            "status": "active", "supervisor_id": "USR-00002", "assigned_area_ids": ["AREA-WARD-DEMO"],
            "skills": ["electrical"], "availability_status": "available", "workload_capacity": 4,
            "active_order_count": 0, "legacy_team_name": team, "created_at": now, "updated_at": now,
        })
    # Initial load: WO-1 already assigned to USR-00004 (Electrical crew)
    db["users"].update_one({"user_id": "USR-00004"}, {"$set": {"active_order_count": 1}})

    wf = MongoWorkflowService(db, bucket=bucket)
    admin_actor = {"user_id": "USR-00003", "role": "admin", "name": "Admin"}
    staff_actor = {"user_id": "USR-00002", "role": "employee", "name": "Officer"}

    # 1. Concurrent identical assignment of SAME queued order -> consumes ONLY 1 team slot and 1 active_order_count!
    _mk_asset_and_order(db, bucket, oid=20, aid="SL-T20", status="queued")
    b_same = threading.Barrier(2)
    orig_acquire = wf.work_order_repo.acquire_team_slot

    def _barrier_acquire(team_name, cap, **kw):
        ok = orig_acquire(team_name, cap, **kw)
        b_same.wait(timeout=5)
        return ok

    wf.work_order_repo.acquire_team_slot = _barrier_acquire
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(wf.assign_work_order, order_id=20, team="Electrical crew", actor=admin_actor)
            f2 = pool.submit(wf.assign_work_order, order_id=20, team="Electrical crew", actor=admin_actor)
            r1, r2 = f1.result(), f2.result()
            assert r1["ok"] and r2["ok"]
    finally:
        wf.work_order_repo.acquire_team_slot = orig_acquire

    assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 2  # WO-1 + WO-20 only!
    assert db["users"].find_one({"user_id": "USR-00004"})["active_order_count"] == 2

    # 2. Failed assignment after slot reservation rolls back team slot & tech count (0 leak)
    _mk_asset_and_order(db, bucket, oid=21, aid="SL-T21", status="queued")
    db["audit_logs"].fail_with = OperationFailure("audit fail")
    try:
        with pytest.raises(OperationFailure):
            wf.assign_work_order(order_id=21, team="Electrical night", actor=admin_actor)
        assert db["work_orders"].find_one({"legacy_order_id": 21})["status"] == "queued"
        assert db["users"].find_one({"user_id": "USR-00010"})["active_order_count"] == 0
        cap_night = db["counters"].find_one({"_id": "CAP::Electrical night"})
        assert cap_night is None or cap_night["seq"] == 0
    finally:
        db["audit_logs"].fail_with = None

    # 3. Same-team technician handoff (when USR-00004 disabled, reassign to same Electrical crew transfers count cleanly!)
    db["users"].update_one({"user_id": "USR-00004"}, {"$set": {"status": "disabled"}})
    assert wf.assign_work_order(order_id=20, team="Electrical crew", actor=admin_actor)["ok"] is True
    assert db["work_orders"].find_one({"legacy_order_id": 20})["assignee_id"] == "USR-00012"
    assert db["users"].find_one({"user_id": "USR-00004"})["active_order_count"] == 1
    assert db["users"].find_one({"user_id": "USR-00012"})["active_order_count"] == 1
    assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 2

    # 4. Concurrent cross-team reassignment race (WO-20 on Electrical crew -> Night vs Express simultaneously!)
    # Both reach Barrier after acquiring their target slots, before entering _tx -> CAS must conserve ALL team slots!
    b_cross = threading.Barrier(2)
    orig_acquire2 = wf.work_order_repo.acquire_team_slot

    def _cross_acquire(team_name, cap, **kw):
        ok = orig_acquire2(team_name, cap, **kw)
        b_cross.wait(timeout=5)
        return ok

    wf.work_order_repo.acquire_team_slot = _cross_acquire
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(wf.assign_work_order, order_id=20, team="Electrical night", actor=admin_actor)
            fb = pool.submit(wf.assign_work_order, order_id=20, team="Electrical express", actor=admin_actor)
            res_cross = []
            for f in (fa, fb):
                try:
                    res_cross.append(("ok", f.result()))
                except Exception as exc:
                    res_cross.append(("err", str(exc)))
    finally:
        wf.work_order_repo.acquire_team_slot = orig_acquire2

    assert sum(1 for k, _ in res_cross if k == "ok") >= 1
    # Conservation invariant: CAP::crew + CAP::night + CAP::express MUST equal live active loads!
    for tname in ("Electrical crew", "Electrical night", "Electrical express"):
        live = wf.work_order_repo.active_team_load(tname)
        seq = db["counters"].find_one({"_id": f"CAP::{tname}"})["seq"]
        assert seq == live, f"Capacity drift on {tname}: seq={seq} vs live={live}"
    assert (
        db["users"].find_one({"user_id": "USR-00010"})["active_order_count"]
        + db["users"].find_one({"user_id": "USR-00011"})["active_order_count"]
    ) == 1

    # 5. Concurrent double verification race on single review order: only 1 closes, 1 decrements!
    db["work_orders"].delete_one({"legacy_order_id": 21})
    final_team = db["work_orders"].find_one({"legacy_order_id": 20})["legacy_team_name"]
    final_assignee = db["work_orders"].find_one({"legacy_order_id": 20})["assignee_id"]
    db["work_orders"].update_one(
        {"legacy_order_id": 20},
        {"$set": {"status": "review", "completion_evidence": {"submitted_by": final_assignee, "notes": "done", "photo_storage_key": None}}},
    )
    b_ver = threading.Barrier(2)
    orig_get = wf.work_order_repo.get_by_legacy_or_business_id

    def _barrier_get(oid, *, session=None):
        doc = orig_get(oid, session=session)
        if session is not None or doc.get("legacy_order_id") == 20:
            # Barrier on outer wo_pre read so both threads enter _tx racing on review -> closed
            pass
        return doc

    ver_calls = 0
    ver_lock = threading.Lock()

    def _barrier_get_outer(oid, *, session=None):
        nonlocal ver_calls
        doc = orig_get(oid, session=session)
        if session is None:
            with ver_lock:
                ver_calls += 1
                hit = ver_calls <= 2
            if hit:
                b_ver.wait(timeout=5)
        return doc

    wf.work_order_repo.get_by_legacy_or_business_id = _barrier_get_outer
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            va = pool.submit(wf.verify_work_order, order_id=20, approved=True, replaced=False, actor=staff_actor)
            vb = pool.submit(wf.verify_work_order, order_id=20, approved=True, replaced=False, actor=staff_actor)
            v_res = []
            for f in (va, vb):
                try:
                    v_res.append(("ok", f.result()))
                except Exception as exc:
                    v_res.append(("err", str(exc)))
    finally:
        wf.work_order_repo.get_by_legacy_or_business_id = orig_get

    assert sum(1 for k, _ in v_res if k == "ok") == 1
    assert sum(1 for k, _ in v_res if k == "err") == 1
    assert db["work_orders"].find_one({"legacy_order_id": 20})["status"] == "closed"
    assert db["users"].find_one({"user_id": final_assignee})["active_order_count"] == 0
    assert db["counters"].find_one({"_id": f"CAP::{final_team}"})["seq"] == 0
    assert len(list(db["maintenance_history"].find({"work_order_id": "WO-00020"}))) == 1


def test_rejected_evidence_access_and_complaint_lifecycle_transitions(phase3b3_env):
    """Covers Part 4 rejected evidence access denial & Part 6 complete complaint lifecycle transitions."""
    app, db, bucket, _, _ = phase3b3_env
    cit, _ = _login(app, "citizen", "citizen123")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")
    elec1, _ = _login(app, "electric", "tech12345")
    elec2, _ = _login(app, "electric2", "tech12345")

    # Remove queued WO-2 so Electrical dispatch waits or goes strictly through our lifecycle steps
    db["work_orders"].delete_one({"legacy_order_id": 2})

    # Citizen files complaint on SL-022 (healthy initially, no active order yet; ensure team is full so order stays queued)
    db["risk_policies"].update_one(
        {"policy_id": "POLICY-DEFAULT"},
        {"$set": {"legacy_teams": [
            {"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 1},
        ]}},
    )
    c_resp = cit.post("/api/complaints", data={"asset_id": "SL-022", "text": "Broken lamp arm"}, headers=H)
    assert c_resp.status_code in (200, 201)
    cid = c_resp.get_json()["complaint_id"]
    c_doc = db["complaints"].find_one({"complaint_id": cid})
    assert c_doc["status"] == "open"
    cit_view = next(c for c in cit.get("/api/complaints").get_json() if c["complaint_id"] == cid)
    assert cit_view["status"] == "Received"

    # Raise SL-022 complaint count/order to queued and bump capacity so admin assigns it: open -> in_progress
    wo_queued = db["work_orders"].find_one({"asset_id": "SL-022", "is_active_standard_order": True})
    assert wo_queued is not None and wo_queued["status"] == "queued"
    db["risk_policies"].update_one(
        {"policy_id": "POLICY-DEFAULT"},
        {"$set": {"legacy_teams": [
            {"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 3},
        ]}},
    )
    oid = wo_queued["legacy_order_id"]
    assert adm.post(f"/api/orders/{oid}/assign", json={"team": "Electrical crew"}, headers=H).status_code == 200
    assert db["complaints"].find_one({"complaint_id": cid})["status"] == "in_progress"
    assert next(c for c in cit.get("/api/complaints").get_json() if c["complaint_id"] == cid)["status"] == "Team assigned"

    # Submit completion -> in_progress -> under_review
    assert elec1.post(
        f"/api/orders/{oid}/submit",
        data={"note": "First fix", "photo": (io.BytesIO(_make_png_bytes(size=(60, 60))), "first.png")},
        headers=H,
    ).status_code == 200
    first_key = db["work_orders"].find_one({"legacy_order_id": oid})["completion_evidence"]["photo_storage_key"]
    assert db["complaints"].find_one({"complaint_id": cid})["status"] == "under_review"
    assert next(c for c in cit.get("/api/complaints").get_json() if c["complaint_id"] == cid)["status"] == "Work done, being checked"

    # Verify unassigned-team rejection path: under_review -> open ("Received")
    db["work_orders"].update_one({"legacy_order_id": oid}, {"$set": {"legacy_team_name": None, "assignee_id": None}})
    assert emp.post(f"/api/orders/{oid}/verify", json={"approved": False, "comment": "Unassigned reopen"}, headers=H).status_code == 200
    assert db["work_orders"].find_one({"legacy_order_id": oid})["status"] == "assigned"  # immediately auto-dispatched!
    # Also explicitly test unassigned reject -> queued + complaint status="open" when no capacity is free
    db["risk_policies"].update_one(
        {"policy_id": "POLICY-DEFAULT"},
        {"$set": {"legacy_teams": [
            {"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 1},
        ]}},
    )
    db["work_orders"].update_one(
        {"legacy_order_id": oid},
        {"$set": {"status": "review", "legacy_team_name": None, "assignee_id": None}},
    )
    db["complaints"].update_one({"complaint_id": cid}, {"$set": {"status": "under_review"}})
    assert emp.post(f"/api/orders/{oid}/verify", json={"approved": False, "comment": "No cap"}, headers=H).status_code == 200
    assert db["work_orders"].find_one({"legacy_order_id": oid})["status"] == "queued"
    assert db["complaints"].find_one({"complaint_id": cid})["status"] == "open"
    assert next(c for c in cit.get("/api/complaints").get_json() if c["complaint_id"] == cid)["status"] == "Received"

    # Rejected evidence is retained in GridFS & staff-accessible, but NEVER accessible to technicians or citizens
    assert db["attachments"].find_one({"storage_key": first_key}) is not None
    assert emp.get(f"/api/photos/{first_key}").status_code == 200
    assert elec1.get(f"/api/photos/{first_key}").status_code == 404
    assert elec2.get(f"/api/photos/{first_key}").status_code == 404
    assert cit.get(f"/api/photos/{first_key}").status_code == 404

    # Assign, resubmit & approve -> resolved
    db["risk_policies"].update_one(
        {"policy_id": "POLICY-DEFAULT"},
        {"$set": {"legacy_teams": [
            {"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 3},
        ]}},
    )
    assert adm.post(f"/api/orders/{oid}/assign", json={"team": "Electrical crew"}, headers=H).status_code == 200
    assert elec1.post(
        f"/api/orders/{oid}/submit",
        data={"note": "Final fix", "photo": (io.BytesIO(_make_png_bytes(size=(60, 60))), "second.png")},
        headers=H,
    ).status_code == 200
    assert emp.post(f"/api/orders/{oid}/verify", json={"approved": True, "replaced": False}, headers=H).status_code == 200
    final_comp = db["complaints"].find_one({"complaint_id": cid})
    assert final_comp["status"] == "resolved" and final_comp["resolved_at"] is not None
    assert next(c for c in cit.get("/api/complaints").get_json() if c["complaint_id"] == cid)["status"] == "Resolved"


# ---------------------------------------------------------------------------
# G. Phase 3B-3A: /api/work-order-teams & Cross-Process Distributed Capacity
# ---------------------------------------------------------------------------


def test_work_order_teams_sqlite_and_mongodb_contracts(phase3b3_env, tmp_path):
    """Covers Part 3 #1..7: GET /api/work-order-teams in SQLite & MongoDB, RBAC, DTO fields, 503 overview."""
    app, db, _, _, _ = phase3b3_env
    adm, _ = _login(app, "admin", "admin123")
    emp, _ = _login(app, "officer", "officer123")
    tech, _ = _login(app, "electric", "tech12345")
    cit, _ = _login(app, "citizen", "citizen123")

    # Admin-only RBAC
    assert app.test_client().get("/api/work-order-teams").status_code == 401
    assert cit.get("/api/work-order-teams").status_code == 403
    assert tech.get("/api/work-order-teams").status_code == 403
    assert emp.get("/api/work-order-teams").status_code == 403

    # MongoDB mode: accurate loads derived from work_orders, zero PII; overview works while unmigrated check-photo stays 503
    assert adm.get("/api/overview").status_code == 200
    assert adm.post("/api/orders/1/check-photo", json={}, headers=H).status_code == 503
    res = adm.get("/api/work-order-teams")
    assert res.status_code == 200
    teams = res.get_json()
    assert isinstance(teams, list) and len(teams) >= 2
    elec = next(t for t in teams if t["name"] == "Electrical crew")
    assert elec == {
        "name": "Electrical crew",
        "skill": "Electrical",
        "capacity": elec["capacity"],
        "load": 1,
        "available_capacity": max(0, elec["capacity"] - 1),
    }
    for t in teams:
        assert set(t.keys()) == {"name", "skill", "capacity", "load", "available_capacity"}

    # SQLite mode parity: GET /api/work-order-teams returns identical schema + admin-only enforcement
    from seed import seed
    from ward import db as sqlite_db

    sql_dir = tmp_path / "sqlite_mode"
    sql_app = create_app(sql_dir, ai_in_background=False)
    con = sqlite_db.connect(sql_app.config["DB"])
    seed(con)
    con.commit()
    con.close()
    try:
        sql_adm, _ = _login(sql_app, "admin", "admin123")
        sql_emp, _ = _login(sql_app, "officer", "officer123")
        assert sql_emp.get("/api/work-order-teams").status_code == 403
        sql_res = sql_adm.get("/api/work-order-teams")
        assert sql_res.status_code == 200
        sql_teams = sql_res.get_json()
        assert len(sql_teams) >= 5
        for t in sql_teams:
            assert set(t.keys()) == {"name", "skill", "capacity", "load", "available_capacity"}
            assert t["available_capacity"] == max(0, t["capacity"] - t["load"])
    finally:
        close_app_storage(sql_app)


def test_distributed_capacity_cross_instance_idempotency_and_fail_closed(tmp_path):
    """Covers Part 3 #8..14: independent worker instances (simulated processes), idempotency, stale reconcile, tx abort & fail-closed."""
    db = StrictInMemoryDatabase()
    bucket = FakeGridFSBucket()
    _seed_migrated_baseline(db)
    _seed_phase3b2_extras(db, bucket)
    now = datetime.now(timezone.utc)
    db["risk_policies"].update_one(
        {"policy_id": "POLICY-DEFAULT"},
        {"$set": {"legacy_teams": [
            {"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 2},
            {"legacy_team_name": "Electrical night", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 2},
        ]}},
    )
    db["users"].insert_one({
        "user_id": "USR-00010", "legacy_user_id": 10, "username": "enight", "full_name": "Night Tech",
        "password_hash": generate_password_hash("tech12345"), "role": "technician", "source_role": "technician",
        "status": "active", "supervisor_id": "USR-00002", "assigned_area_ids": ["AREA-WARD-DEMO"],
        "skills": ["electrical"], "availability_status": "available", "workload_capacity": 2,
        "active_order_count": 0, "legacy_team_name": "Electrical night", "created_at": now, "updated_at": now,
    })

    # Two independent service instances sharing ONLY `db` (no shared lock/repo object -> simulates 2 processes)
    mgr_a = FakeMongoManager(db)
    mgr_b = FakeMongoManager(db)
    wf_a = MongoWorkflowService(db, tx_factory=mgr_a.transaction, bucket=bucket)
    wf_b = MongoWorkflowService(db, tx_factory=mgr_b.transaction, bucket=bucket)
    admin_actor = {"user_id": "USR-00003", "role": "admin", "name": "Admin"}

    # Pre-existing WO-1 occupies 1/2 slots on Electrical crew; race 2 queued orders (50 & 51) across 2 independent instances at boundary!
    _mk_asset_and_order(db, bucket, oid=50, aid="SL-D50", status="queued")
    _mk_asset_and_order(db, bucket, oid=51, aid="SL-D51", status="queued")
    barrier = threading.Barrier(2)

    def _run_worker(wf_inst, oid):
        barrier.wait(timeout=5)
        try:
            return ("ok", wf_inst.assign_work_order(order_id=oid, team="Electrical crew", actor=admin_actor))
        except Exception as exc:
            return ("err", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run_worker, wf_a, 50)
        f2 = pool.submit(_run_worker, wf_b, 51)
        res = [f1.result(), f2.result()]

    assert sum(1 for k, _ in res if k == "ok") == 1
    assert sum(1 for k, _ in res if k == "err") == 1
    cap_crew = db["counters"].find_one({"_id": "CAP::Electrical crew"})
    assert cap_crew["seq"] == 2 and len(cap_crew["active_order_ids"]) == 2
    assert "WO-00001" in cap_crew["active_order_ids"]

    # Idempotent per-order release & idempotent per-order reservation (after closing/unassigning order, duplicate release is a no-op!)
    won_oid = 50 if res[0][0] == "ok" else 51
    won_wid = f"WO-{won_oid:05d}"
    db["work_orders"].update_one({"work_order_id": won_wid}, {"$set": {"status": "queued", "legacy_team_name": None, "assignee_id": None}})
    wf_a.work_order_repo.release_team_slot("Electrical crew", work_order_id=won_wid)
    assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 1
    wf_b.work_order_repo.release_team_slot("Electrical crew", work_order_id=won_wid)
    assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 1  # NO double release!
    # Re-reserving same order already present in active_order_ids is also idempotent (0 double slot consumption)
    assert wf_a.work_order_repo.acquire_team_slot("Electrical crew", 2, work_order_id="WO-00001") is True
    assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 1
    # Re-assign won_oid via normal API cleanly -> 2
    assert wf_a.assign_work_order(order_id=won_oid, team="Electrical crew", actor=admin_actor)["ok"] is True
    assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 2

    # Transaction failure rollback inside FakeMongoManager preserves BOTH CAP:: slots and work_orders
    db["audit_logs"].fail_with = OperationFailure("simulated replica-set write abort")
    try:
        with pytest.raises(OperationFailure):
            wf_a.assign_work_order(order_id=won_oid, team="Electrical night", actor=admin_actor)
        assert db["work_orders"].find_one({"legacy_order_id": won_oid})["legacy_team_name"] == "Electrical crew"
        assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 2
        assert won_wid in db["counters"].find_one({"_id": "CAP::Electrical crew"})["active_order_ids"]
        assert db["counters"].find_one({"_id": "CAP::Electrical night"}) is None
    finally:
        db["audit_logs"].fail_with = None

    # Successful cross-team reassignment transfers slot without leakage
    assert wf_b.assign_work_order(order_id=won_oid, team="Electrical night", actor=admin_actor)["ok"] is True
    assert db["counters"].find_one({"_id": "CAP::Electrical crew"})["seq"] == 1
    assert db["counters"].find_one({"_id": "CAP::Electrical night"})["seq"] == 1
    assert db["counters"].find_one({"_id": "CAP::Electrical night"})["active_order_ids"] == [won_wid]

    # Real PyMongo-like DB client with tx_factory=None MUST fail closed (never pretend non-tx is atomic!)
    class _FakeRealClientDb:
        client = object()
        def __getitem__(self, name):
            return db[name]

    wf_standalone_real = MongoWorkflowService(_FakeRealClientDb(), tx_factory=None)
    with pytest.raises(mongo.MongoTransactionError, match="replica-set transaction"):
        wf_standalone_real.assign_work_order(order_id=50 if won_oid == 51 else 51, team="Electrical crew", actor=admin_actor)


# ---------------------------------------------------------------------------
# Gated Live Integration Test (Requires BOTH MONGO_TEST_URI & MONGO_TEST_DB_NAME)
# ---------------------------------------------------------------------------

_LIVE_URI = os.environ.get("MONGO_TEST_URI", "").strip()
_LIVE_DB = os.environ.get("MONGO_TEST_DB_NAME", "").strip()


@pytest.mark.skipif(not (_LIVE_URI and _LIVE_DB), reason="MONGO_TEST_URI and MONGO_TEST_DB_NAME must both be set for live Phase 3B-3 integration tests.")
def test_live_mongodb_phase3b3_isolated_test_db(tmp_path):
    if _LIVE_DB == mongo.DEFAULT_DB_NAME:
        pytest.fail("Refusing to run destructive live integration test against production database name.")
    db_name = f"{_LIVE_DB}_{uuid.uuid4().hex[:6]}"
    cfg = mongo.MongoConfig(uri=_LIVE_URI, db_name=db_name)
    with mongo.MongoManager(cfg) as mgr:
        mgr.init_database()
        try:
            now = datetime.now(timezone.utc)
            mgr.db["areas"].insert_one({
                "area_id": "AREA-WARD-DEMO",
                "ward_code": "Ward Demo",
                "name": "Test Ward",
                "center": {"type": "Point", "coordinates": [77.59, 12.97]},
                "dispatch_radius_meters": 3000,
                "supervisor_ids": [],
                "technician_ids": [],
                "active": True,
                "updated_at": now,
            })
            mgr.db["risk_policies"].insert_one({
                "policy_id": "POLICY-DEFAULT",
                "version": 1,
                "weights": dict(risk.WEIGHTS),
                "bands": {"Low": [0, 24], "Medium": [25, 49], "High": [50, 74], "Critical": [75, 100]},
                "legacy_teams": [{"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 3}],
                "updated_at": now,
            })
            for lid, uid, uname, role, src, team in (
                (2, "USR-00002", "liveemp", "employee", "employee", None),
                (3, "USR-00003", "liveadm", "admin", "admin", None),
                (4, "USR-00004", "livetech", "technician", "technician", "Electrical crew"),
            ):
                mgr.db["users"].insert_one({
                    "user_id": uid, "legacy_user_id": lid, "username": uname, "full_name": uname,
                    "password_hash": generate_password_hash("password123"), "role": role, "source_role": src,
                    "status": "active", "assigned_area_ids": ["AREA-WARD-DEMO"], "skills": [],
                    "availability_status": "available", "workload_capacity": 3, "active_order_count": 0,
                    "legacy_team_name": team, "created_at": now, "updated_at": now,
                })
            mgr.db["assets"].insert_one({
                "asset_id": "SL-901", "asset_type": "streetlight", "poc_deep_focus": True,
                "asset_name": "Live Pole", "location_name": "Main St", "ward": "Ward Demo",
                "area_id": "AREA-WARD-DEMO", "location": {"type": "Point", "coordinates": [77.59, 12.97]},
                "installed_on": now, "replaced_on": None, "expected_life_years": 10, "criticality": 3,
                "exposed_location": False, "location_risk_factor": 0.0, "status": "active",
                "condition_rating": 3, "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
                "last_inspected_at": now, "next_inspection_due": now + timedelta(days=90),
                "latest_risk": {"score": 20, "band": "Low", "recurring_failure": False, "criticality_floor_applied": False, "calculated_at": now, "explanation": "Low"},
                "open_make_safe_count": 0, "created_at": now, "updated_at": now,
            })
            mgr.db["work_orders"].insert_one({
                "work_order_id": "WO-00001", "legacy_order_id": 1, "asset_id": "SL-901",
                "area_id": "AREA-WARD-DEMO", "work_order_type": "repair", "legacy_kind": "Corrective repair",
                "is_active_standard_order": True, "source": "complaint", "source_complaint_ids": [],
                "priority": "Medium", "risk_score_at_creation": 30, "risk_band_at_creation": "Medium",
                "reason": "Live test", "safety_hazard": False, "escalated": False, "is_overdue": False,
                "status": "queued", "progress_updates": [], "verification": {"supervisor_approval_required": False},
                "rejection_history": [], "created_at": now, "due_date": now + timedelta(days=5),
            })
            app = create_app(tmp_path, storage_backend="mongodb", mongo_config=cfg)
            try:
                adm_c, _ = _login(app, "liveadm", "password123")
                tech_c, _ = _login(app, "livetech", "password123")
                emp_c, _ = _login(app, "liveemp", "password123")
                assert adm_c.post("/api/orders/1/assign", json={"team": "Electrical crew"}, headers=H).status_code == 200
                assert tech_c.post("/api/orders/1/submit", data={"note": "Live repair", "photo": (io.BytesIO(_make_png_bytes(size=(50, 50))), "p.png")}, headers=H).status_code == 200
                assert emp_c.post("/api/orders/1/verify", json={"approved": True, "replaced": False}, headers=H).status_code == 200
            finally:
                close_app_storage(app)
        finally:
            mgr.client.drop_database(db_name)

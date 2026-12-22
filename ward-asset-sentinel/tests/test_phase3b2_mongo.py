"""Comprehensive Phase 3B-2 tests for MongoDB complaints, GridFS photos, inspections,
confirmed failures, internal risk/dispatch side effects, RBAC, and transactional safety.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import io
import os
import threading
import uuid

from gridfs.errors import NoFile
from PIL import Image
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
from ward import mongo, risk
from ward.app import close_app_storage, create_app
from ward.repositories import MongoWorkflowService


class FakeGridFSBucket:
    """In-memory GridFSBucket double supporting streams, metadata, deletion, and failure injection."""

    def __init__(self):
        self._files: dict[str, dict] = {}
        self._names: dict[str, str] = {}
        self._lock = threading.Lock()
        self.fail_upload_with: Exception | None = None
        self.fail_delete_with: Exception | None = None
        self.deleted_ids: list[str] = []

    def upload_from_stream(self, filename: str, source, *, metadata: dict | None = None) -> str:
        if self.fail_upload_with is not None:
            raise self.fail_upload_with
        raw = source.read() if hasattr(source, "read") else bytes(source)
        fid = uuid.uuid4().hex[:24]
        with self._lock:
            self._files[fid] = {"_id": fid, "filename": filename, "data": raw, "metadata": dict(metadata or {})}
            self._names[filename] = fid
        return fid

    def open_download_stream(self, file_id):
        key = str(file_id)
        with self._lock:
            rec = self._files.get(key)
        if rec is None:
            raise NoFile(f"No file for id {key}")
        return io.BytesIO(rec["data"])

    def open_download_stream_by_name(self, filename: str):
        with self._lock:
            fid = self._names.get(filename)
            rec = self._files.get(fid) if fid else None
        if rec is None:
            raise NoFile(f"No file for filename {filename}")
        return io.BytesIO(rec["data"])

    def delete(self, file_id):
        if self.fail_delete_with is not None:
            raise self.fail_delete_with
        key = str(file_id)
        with self._lock:
            rec = self._files.pop(key, None)
            if rec is None:
                raise NoFile(f"Cannot delete missing file {key}")
            if self._names.get(rec["filename"]) == key:
                self._names.pop(rec["filename"], None)
            self.deleted_ids.append(key)


def _make_png_bytes(*, exif_bytes: bytes | None = None, size=(1600, 900)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, (34, 139, 34))
    kwargs = {"exif": exif_bytes} if exif_bytes else {}
    img.save(buf, format="JPEG" if exif_bytes else "PNG", **kwargs)
    return buf.getvalue()


def _seed_phase3b2_extras(db: StrictInMemoryDatabase, bucket: FakeGridFSBucket):
    now = datetime.now(timezone.utc)
    today_dt = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    # Add civil technician (different team from SL-014 Electrical crew) & second citizen for RBAC isolation
    for lid, uid, uname, fname, pw, role, src_role, team, skills in (
        (5, "USR-00005", "civil", "Civil tech", "tech12345", "technician", "technician", "Civil crew", ["civil"]),
        (6, "USR-00006", "citizen2", "Other Citizen", "citizen123", "citizen", "public", None, []),
    ):
        db["users"].insert_one({
            "user_id": uid,
            "legacy_user_id": lid,
            "username": uname,
            "full_name": fname,
            "password_hash": generate_password_hash(pw),
            "role": role,
            "source_role": src_role,
            "status": "active",
            "supervisor_id": "USR-00002" if role == "technician" else None,
            "assigned_area_ids": ["AREA-WARD-DEMO"],
            "skills": skills,
            "availability_status": "available",
            "workload_capacity": 3 if role == "technician" else 0,
            "active_order_count": 0,
            "legacy_team_name": team,
            "created_at": now,
            "updated_at": now,
        })

    # Seed an existing migrated attachment & GridFS photo linked to migrated complaint CMP-000001 on SL-014
    mig_bytes = _make_png_bytes(size=(80, 60))
    mig_sha = hashlib.sha256(mig_bytes).hexdigest()
    mig_fid = bucket.upload_from_stream(
        "migrated_photo_01.jpg",
        mig_bytes,
        metadata={"attachment_id": "ATT-00001", "sha256": mig_sha, "size_bytes": len(mig_bytes), "mime_type": "image/jpeg"},
    )
    db["attachments"].insert_one({
        "attachment_id": "ATT-00001",
        "storage_key": "migrated_photo_01.jpg",
        "storage_backend": "gridfs",
        "entity_type": "complaint",
        "entity_id": "CMP-000001",
        "asset_id": "SL-014",
        "area_id": "AREA-WARD-DEMO",
        "photo_role": "before_complaint",
        "mime_type": "image/jpeg",
        "size_bytes": len(mig_bytes),
        "sha256": mig_sha,
        "gridfs_file_id": mig_fid,
        "uploaded_by": "USR-00001",
        "uploaded_at": today_dt - timedelta(days=22),
    })
    db["complaints"].update_one(
        {"complaint_id": "CMP-000001"},
        {
            "$set": {
                "legacy_complaint_id": 1,
                "legacy_complaint_code": "C-1",
                "photo_attachment_ids": ["ATT-00001"],
                "legacy_photo_key": "migrated_photo_01.jpg",
            }
        },
    )
    for idx, c_doc in enumerate(list(db["complaints"].docs)):
        c_doc.setdefault("legacy_complaint_id", idx + 1)
        c_doc.setdefault("legacy_complaint_code", f"C-{idx + 1}")

    # Counters pre-seeded at Phase 2 migrated baseline
    for cname, seq in (("CMP", 15), ("WO", 8), ("ATT", 2), ("INSP", 10), ("MNT", 16), ("FAIL", 16), ("AGL", 16)):
        db["counters"].find_one_and_update({"_id": cname}, {"$max": {"seq": seq}}, upsert=True)


@pytest.fixture
def phase3b2_env(tmp_path, monkeypatch):
    for var in ("MONGO_URI", "MONGO_DB_NAME", "MONGO_TEST_URI", "MONGO_TEST_DB_NAME", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    db = StrictInMemoryDatabase()
    bucket = FakeGridFSBucket()
    _seed_migrated_baseline(db)
    _seed_phase3b2_extras(db, bucket)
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
# Complaints, Coordinates, Counters & Status Labels
# ---------------------------------------------------------------------------


def test_mongo_complaint_submission_retrieval_gps_and_counters(phase3b2_env):
    app, db, _, _, tmp_path = phase3b2_env
    cit1, _ = _login(app, "citizen", "citizen123")
    cit2, _ = _login(app, "citizen2", "citizen123")
    emp, _ = _login(app, "officer", "officer123")

    # Rejects missing asset, missing text, sentinel (0,0), and half-GPS cleanly
    assert cit1.post("/api/complaints", json={"asset_id": "MISSING-99", "text": "Broken"}, headers=H).status_code == 400
    assert cit1.post("/api/complaints", json={"asset_id": "SL-022", "text": ""}, headers=H).status_code == 400
    assert cit1.post("/api/complaints", json={"asset_id": "SL-022", "text": "Bad GPS", "lat": 0, "lng": 0}, headers=H).status_code == 400
    assert cit1.post("/api/complaints", json={"asset_id": "SL-022", "text": "Half GPS", "lat": 12.97}, headers=H).status_code == 400

    # Valid complaint WITH GPS on SL-022 -> CMP-000016, id=16, omits nothing when valid GPS, dispatches Electrical crew!
    res_gps = cit1.post(
        "/api/complaints",
        json={"asset_id": "SL-022", "text": "Flickering lamp near gate", "lat": 12.971234, "lng": 77.591234},
        headers=H,
    )
    assert res_gps.status_code == 201
    assert res_gps.get_json() == {"id": 16, "complaint_id": "CMP-000016"}

    stored_16 = db["complaints"].find_one({"complaint_id": "CMP-000016"})
    assert stored_16["citizen_id"] == "USR-00001"
    assert stored_16["location"] == {"type": "Point", "coordinates": [77.591234, 12.971234]}
    assert stored_16["coordinate_provenance"] == "citizen_gps"
    assert stored_16["match_review_required"] is False
    assert stored_16["canonical_complaint_id"] == "CMP-000016"
    assert stored_16["category"] == "Lighting & electrical fault"
    assert stored_16["ai_urgency"] in ("low", "medium", "high")

    # Valid complaint WITHOUT GPS from cit2 -> omits location completely cleanly, CMP-000017
    res_nogps = cit2.post(
        "/api/complaints",
        json={"asset_id": "SL-022", "text": "Dark corner"},
        headers=H,
    )
    assert res_nogps.status_code == 201 and res_nogps.get_json()["id"] == 17
    stored_17 = db["complaints"].find_one({"complaint_id": "CMP-000017"})
    assert "location" not in stored_17
    assert stored_17["coordinate_provenance"] == "missing_gps"

    # Citizen isolation: cit2 sees ONLY C-17, never C-16 or C-1..C-3; employee sees all 5
    cit2_list = cit2.get("/api/complaints").get_json()
    assert [c["id"] for c in cit2_list] == [17]
    assert cit2_list[0]["lat"] is None and cit2_list[0]["lng"] is None
    assert cit2_list[0]["status"] in ("Received", "Team assigned")

    emp_list = emp.get("/api/complaints").get_json()
    assert len(emp_list) == 5
    assert emp_list[0]["complaint_id"] == "CMP-000017"
    assert {"id", "asset_id", "asset_name", "place", "text", "created_on", "lat", "lng", "ai_category", "ai_urgency", "status", "photo"}.issubset(emp_list[0].keys())

    # Internal dispatch created WO-00009 (Complaint check) on SL-022 and assigned Electrical crew
    wo_sl022 = db["work_orders"].find_one({"asset_id": "SL-022", "is_active_standard_order": True})
    assert wo_sl022 is not None and wo_sl022["work_order_id"] == "WO-00009" and wo_sl022["status"] == "assigned"
    assert wo_sl022["legacy_team_name"] == "Electrical crew"
    assert set(wo_sl022["source_complaint_ids"]) >= {"CMP-000016", "CMP-000017"}
    assert not (tmp_path / "ward.db").exists()


# ---------------------------------------------------------------------------
# GridFS Photo Upload, EXIF Stripping, Migrated Retrieval, RBAC & Cleanup
# ---------------------------------------------------------------------------


def test_mongo_gridfs_upload_exif_strip_migrated_compat_and_rbac(phase3b2_env):
    app, db, bucket, _, tmp_path = phase3b2_env
    cit1, _ = _login(app, "citizen", "citizen123")
    cit2, _ = _login(app, "citizen2", "citizen123")
    emp, _ = _login(app, "officer", "officer123")
    elec, _ = _login(app, "electric", "tech12345")
    civil, _ = _login(app, "civil", "tech12345")

    # Bad non-image upload rejected before DB write
    bad_res = cit1.post(
        "/api/complaints",
        data={"asset_id": "SL-022", "text": "Bad file", "photo": (io.BytesIO(b"not an image"), "evil.jpg")},
        headers=H,
    )
    assert bad_res.status_code == 400
    assert db["complaints"].find_one({"description": "Bad file"}) is None

    # Create JPEG with EXIF Artist tag & large dimensions to verify resizing + EXIF stripping + GridFS upload
    exif = Image.Exif()
    exif[0x013B] = "Sensitive Photographer GPS Metadata"
    raw_img = _make_png_bytes(exif_bytes=exif.tobytes(), size=(1920, 1080))
    ok_res = cit1.post(
        "/api/complaints",
        data={"asset_id": "SL-022", "text": "Photo attached", "photo": (io.BytesIO(raw_img), "../../user_evil.png")},
        headers=H,
    )
    assert ok_res.status_code == 201
    cid = ok_res.get_json()["complaint_id"]
    c_doc = db["complaints"].find_one({"complaint_id": cid})
    assert len(c_doc["photo_attachment_ids"]) == 1
    att = db["attachments"].find_one({"attachment_id": c_doc["photo_attachment_ids"][0]})
    assert att["storage_backend"] == "gridfs" and att["photo_role"] == "before_complaint"
    assert att["storage_key"].endswith(".jpg") and "evil" not in att["storage_key"]

    # No file written to local disk uploads/ directory in MongoDB mode
    assert list((tmp_path / "uploads").iterdir()) == []

    # Downloaded JPEG has dimensions <= 1280 and EXIF stripped cleanly
    dl = cit1.get(f"/api/photos/{att['storage_key']}")
    assert dl.status_code == 200
    assert dl.mimetype == "image/jpeg"
    assert "no-store" in dl.headers.get("Cache-Control", "")
    parsed = Image.open(io.BytesIO(dl.data))
    assert max(parsed.size) <= 1280
    assert not parsed.getexif().get(0x013B)

    # RBAC on GridFS photo: owner + staff allowed; cit2 denied (404); unassigned Civil tech denied (404)
    assert emp.get(f"/api/photos/{att['storage_key']}").status_code == 200
    assert cit2.get(f"/api/photos/{att['storage_key']}").status_code == 404
    assert civil.get(f"/api/photos/{att['storage_key']}").status_code == 404
    # Once SL-022 complaint raised an assigned Electrical crew order, electric tech can inspect SL-022 photo!
    assert elec.get(f"/api/photos/{att['storage_key']}").status_code == 200

    # Existing migrated attachment remains readable cleanly
    assert cit1.get("/api/photos/migrated_photo_01.jpg").status_code == 200
    assert elec.get("/api/photos/migrated_photo_01.jpg").status_code == 200
    assert cit2.get("/api/photos/migrated_photo_01.jpg").status_code == 404
    assert cit1.get("/api/photos/does_not_exist.jpg").status_code == 404
    assert cit1.get("/api/photos/..%2F..%2Fsecret.key").status_code == 404

    # Oversized > 6 MB multipart payload rejected cleanly with HTTP 413
    too_big = cit1.post(
        "/api/complaints",
        data={"asset_id": "SL-022", "text": "Huge", "photo": (io.BytesIO(b"x" * (6 * 1024 * 1024 + 64)), "big.jpg")},
        headers=H,
    )
    assert too_big.status_code == 413


def test_gridfs_upload_compensation_on_db_failure_and_orphan_logging(phase3b2_env):
    app, db, bucket, mgr, _ = phase3b2_env
    cit1, _ = _login(app, "citizen", "citizen123")
    before_files = set(bucket._files.keys())
    before_complaints = len(db["complaints"].docs)
    before_atts = len(db["attachments"].docs)

    # Inject DB failure during audit write AFTER GridFS upload
    db["audit_logs"].fail_with = OperationFailure("audit down during complaint")
    try:
        res = cit1.post(
            "/api/complaints",
            data={"asset_id": "SL-022", "text": "Should clean GridFS", "photo": (io.BytesIO(_make_png_bytes(size=(50, 50))), "p.png")},
            headers=H,
        )
        assert res.status_code == 503
        assert set(bucket._files.keys()) == before_files  # staged orphan removed, migrated untouched!
        assert len(bucket.deleted_ids) == 1
        assert len(db["complaints"].docs) == before_complaints
        assert len(db["attachments"].docs) == before_atts
    finally:
        db["audit_logs"].fail_with = None

    # Standalone compensation (tx_factory=None) + simulated bucket.delete failure logs orphan to agent_logs
    standalone = MongoWorkflowService(db, bucket=bucket)
    actor = {"user_id": "USR-00001", "role": "public", "name": "Demo citizen", "username": "citizen"}
    db["audit_logs"].fail_with = OperationFailure("db fail")
    bucket.fail_delete_with = RuntimeError("gridfs delete failed")
    try:
        upload_obj = type("U", (), {"filename": "x.png", "stream": io.BytesIO(_make_png_bytes(size=(40, 40)))})()
        with pytest.raises(OperationFailure):
            standalone.submit_complaint(asset_id="SL-022", description="Orphan log test", actor=actor, photo_upload=upload_obj)
        assert len(db["complaints"].docs) == before_complaints
        assert len(db["attachments"].docs) == before_atts
        assert any("Orphan GridFS cleanup failed" in row["message"] for row in db["agent_logs"].docs)
    finally:
        db["audit_logs"].fail_with = None
        bucket.fail_delete_with = None


# ---------------------------------------------------------------------------
# Inspections, Confirmed Failures, Condition Scale, Recurrence & Make-Safe
# ---------------------------------------------------------------------------


def test_mongo_inspection_and_confirmed_failure_rules_and_condition_scale(phase3b2_env):
    app, db, _, _, _ = phase3b2_env
    emp, _ = _login(app, "officer", "officer123")
    cit1, _ = _login(app, "citizen", "citizen123")
    tech, _ = _login(app, "electric", "tech12345")

    # RBAC preserved & missing asset rejected cleanly
    assert cit1.post("/api/assets/SL-022/inspections", json={"condition": 2, "findings": "Crack"}, headers=H).status_code == 403
    assert tech.post("/api/assets/SL-022/failures", json={"text": "Dead"}, headers=H).status_code == 403
    assert emp.post("/api/assets/SL-022/inspections", json={"condition": 9, "findings": "Bad"}, headers=H).status_code == 400
    assert emp.post("/api/assets/NO-ASSET/inspections", json={"condition": 3, "findings": "X"}, headers=H).status_code == 400
    assert emp.post("/api/assets/NO-ASSET/failures", json={"text": "X"}, headers=H).status_code == 400

    # Ordinary poor inspection (UI condition=2 -> canonical 4, follow_up_required) MUST NOT manufacture confirmed_failure
    fails_before = len([m for m in db["maintenance_history"].docs if m["record_type"] == "confirmed_failure"])
    insp_res = emp.post("/api/assets/SL-022/inspections", json={"condition": 2, "findings": "Corroded pole base"}, headers=H)
    assert insp_res.status_code == 200
    assert len([m for m in db["maintenance_history"].docs if m["record_type"] == "confirmed_failure"]) == fails_before

    insp_doc = db["inspections"].find_one({"asset_id": "SL-022"})
    assert insp_doc["inspection_id"] == "INSP-00011"
    assert insp_doc["condition_rating"] == 4 and insp_doc["inspection_status"] == "follow_up_required"
    assert db["assets"].find_one({"asset_id": "SL-022"})["condition_rating"] == 4

    # Reset SL-022 back to good condition=5 (canonical 1) then verify Worst(5) never improves on failure & Rule A upgrades order
    assert emp.post("/api/assets/SL-022/inspections", json={"condition": 5, "findings": "Cleaned"}, headers=H).status_code == 200
    assert db["assets"].find_one({"asset_id": "SL-022"})["condition_rating"] == 1

    f1 = emp.post("/api/assets/SL-022/failures", json={"text": "Driver burnt out"}, headers=H)
    assert f1.status_code == 200
    sl022_after = db["assets"].find_one({"asset_id": "SL-022"})
    assert sl022_after["condition_rating"] == 4  # degraded once from Best(1) -> Poor(4), equals UI 2
    det = emp.get("/api/assets/SL-022").get_json()
    assert det["condition"] == 2 and det["condition_rating"] == 4

    fail_doc = db["maintenance_history"].find_one({"asset_id": "SL-022", "record_type": "confirmed_failure"})
    assert fail_doc["failure_id"] == "FAIL-00017" and fail_doc["maintenance_id"] == "MNT-00017"
    assert fail_doc["source_type"] == "field_report" and fail_doc["counts_toward_recurrence"] is True

    # Already-Worst condition (UI 1 / canonical 5) remains 5 after confirmed failure (never improves to 4)
    assert emp.post("/api/assets/SL-022/inspections", json={"condition": 1, "findings": "Exposed wiring"}, headers=H).status_code == 200
    assert emp.post("/api/assets/SL-022/failures", json={"text": "Second relay trip"}, headers=H).status_code == 200
    assert db["assets"].find_one({"asset_id": "SL-022"})["condition_rating"] == 5
    assert emp.post("/api/assets/SL-022/failures", json={"text": "Third relay trip"}, headers=H).status_code == 200
    det3 = emp.get("/api/assets/SL-022").get_json()
    assert det3["risk"]["recurring"] is True and det3["risk"]["rule_a_triggered"] is True
    assert det3["order"]["kind"] == risk.KINDS[3]

    # Open 'Preventive inspection' work order transitions to 'review' on passing inspection (condition >= 3) and updates complaint label
    adm, _ = _login(app, "admin", "admin123")
    prev_aid = adm.post("/api/assets", json={"type": "Road segment", "name": "Lane P", "place": "Main", "criticality": 2, "map_x": 80, "map_y": 80}, headers=H).get_json()["id"]
    now = datetime.now(timezone.utc)
    db["work_orders"].insert_one({
        "work_order_id": "WO-00050",
        "legacy_order_id": 50,
        "asset_id": prev_aid,
        "area_id": "AREA-WARD-DEMO",
        "work_order_type": "preventive_maintenance",
        "legacy_kind": risk.KINDS[0],
        "is_active_standard_order": True,
        "source": "scheduler",
        "source_complaint_ids": [],
        "priority": "Low",
        "risk_score_at_creation": 10,
        "risk_band_at_creation": "Low",
        "reason": "Routine due",
        "safety_hazard": False,
        "escalated": False,
        "is_overdue": False,
        "status": "assigned",
        "progress_updates": [],
        "verification": {"supervisor_approval_required": False},
        "rejection_history": [],
        "created_at": now,
        "due_date": now + timedelta(days=7),
    })
    db["complaints"].insert_one({
        "complaint_id": "CMP-000099",
        "legacy_complaint_id": 99,
        "legacy_complaint_code": "C-99",
        "citizen_id": "USR-00001",
        "asset_id": prev_aid,
        "area_id": "AREA-WARD-DEMO",
        "location_name": "Main",
        "ward": "Ward Demo",
        "description": "Routine check check",
        "match_review_required": False,
        "safety_hazard": False,
        "linked_work_order_id": "WO-00050",
        "photo_attachment_ids": [],
        "status": "in_progress",
        "reported_at": now,
        "resolved_at": None,
    })
    assert emp.post(f"/api/assets/{prev_aid}/inspections", json={"condition": 4, "findings": "Minor wear only"}, headers=H).status_code == 200
    assert db["work_orders"].find_one({"work_order_id": "WO-00050"})["status"] == "review"
    prev_cmp = next(c for c in cit1.get("/api/complaints").get_json() if c["asset_id"] == prev_aid)
    assert prev_cmp["status"] == "Work done, being checked"


def test_make_safe_coexistence_team_capacity_and_503_boundaries(phase3b2_env):
    app, db, _, _, _ = phase3b2_env
    cit1, _ = _login(app, "citizen", "citizen123")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")
    tech, _ = _login(app, "electric", "tech12345")

    # Safety hazard complaint on SL-014 (which ALREADY has active standard order WO-00001) creates coexisting Make-safe task!
    haz = cit1.post(
        "/api/complaints",
        json={"asset_id": "SL-014", "text": "Live sparking wire on pole", "safety_hazard": True},
        headers=H,
    )
    assert haz.status_code == 201
    std_orders = [w for w in db["work_orders"].docs if w["asset_id"] == "SL-014" and w["is_active_standard_order"]]
    ms_orders = [w for w in db["work_orders"].docs if w["asset_id"] == "SL-014" and w["work_order_type"] == "make_safe"]
    assert len(std_orders) == 1 and std_orders[0]["work_order_id"] == "WO-00001"
    assert len(ms_orders) == 1 and ms_orders[0]["is_active_standard_order"] is False and ms_orders[0]["safety_hazard"] is True
    assert db["assets"].find_one({"asset_id": "SL-014"})["open_make_safe_count"] == 1

    # Team capacity check: Electrical crew capacity=3. Exhaust remaining slots and verify extra stays queued
    extra = adm.post("/api/assets", json={"type": "Streetlight", "name": "SL-Extra", "place": "P", "criticality": 5, "map_x": 50, "map_y": 50}, headers=H).get_json()["id"]
    assert emp.post(f"/api/assets/{extra}/failures", json={"text": "Failure"}, headers=H).status_code == 200
    wo_extra = db["work_orders"].find_one({"asset_id": extra, "is_active_standard_order": True})
    assert wo_extra is not None
    assigned_elec = [w for w in db["work_orders"].docs if w.get("legacy_team_name") == "Electrical crew" and w["status"] == "assigned"]
    assert len(assigned_elec) <= 3  # never exceeds configured Electrical crew capacity

    # Unsupported check-photo stays HTTP 503 in MongoDB mode; triage/planning/chat actions are active
    assert adm.post("/api/orders/1/check-photo", json={}, headers=H).status_code == 503
    triage_res = adm.post("/api/agent/chat", json={"action": {"tool": "record_triage", "args": {"complaint_id": 1, "category": "Lighting", "urgency": "high"}}}, headers=H)
    assert triage_res.status_code in (200, 404)
    assert adm.post("/api/agent/run", json={}, headers=H).status_code == 200
    assert adm.post("/api/agent/chat", json={"action": {"tool": "run_planning_cycle", "args": {}}}, headers=H).status_code == 200
    assert adm.post("/api/agent/chat", json={"message": "Hello"}, headers=H).status_code == 200


def test_concurrent_complaints_and_inspections_preserve_single_active_order(phase3b2_env):
    app, db, _, _, _ = phase3b2_env
    wf = MongoWorkflowService(db)
    actor = {"user_id": "USR-00001", "role": "public", "name": "Demo citizen", "username": "citizen"}
    staff = {"user_id": "USR-00002", "role": "employee", "name": "Ward officer", "username": "officer"}

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(wf.submit_complaint, asset_id="SL-022", description=f"Concurrent C{i}", actor=actor)
            for i in range(5)
        ] + [
            pool.submit(wf.record_inspection, asset_id="SL-022", condition=2, findings=f"Inspect {i}", actor=staff)
            for i in range(3)
        ]
        for fut in futs:
            fut.result()

    active_std = [w for w in db["work_orders"].docs if w["asset_id"] == "SL-022" and w["is_active_standard_order"]]
    assert len(active_std) == 1
    cmp_ids = [c["complaint_id"] for c in db["complaints"].find({"asset_id": "SL-022"})]
    assert len(cmp_ids) == 5 and len(set(cmp_ids)) == 5


# ---------------------------------------------------------------------------
# Phase 3B-2A: Structured /api/agent/chat Bridge & Role Parity Tests
# ---------------------------------------------------------------------------


def test_structured_chat_actions_bridge_to_mongo_and_preserve_rbac(phase3b2_env, monkeypatch):
    import json
    from ward import agent as ward_agent
    from ward import db as sqlite_db

    app, db, bucket, _, tmp_path = phase3b2_env

    # Guard against accidental fallthrough to SQLite or agent.py external LLM calls in MongoDB mode
    monkeypatch.setattr(ward_agent, "run_chat_tool", lambda *a, **k: pytest.fail("agent.run_chat_tool must not run in MongoDB mode"))
    monkeypatch.setattr(ward_agent, "chat_for_user", lambda *a, **k: pytest.fail("agent.chat_for_user must not run in MongoDB mode"))
    monkeypatch.setattr(ward_agent, "call_model", lambda *a, **k: pytest.fail("External LLM must not be called in MongoDB mode"))
    monkeypatch.setattr(sqlite_db, "connect", lambda *a, **k: pytest.fail("SQLite connect must not run in MongoDB mode"))

    cit1, _ = _login(app, "citizen", "citizen123")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")
    tech, _ = _login(app, "electric", "tech12345")

    # 1. Citizen wizard submit_complaint (multipart with photo + GPS) -> GridFS + MongoDB + exact chat response shape
    res_cit = cit1.post(
        "/api/agent/chat",
        data={
            "action": json.dumps({"tool": "submit_complaint", "args": {"asset_id": "sl-022", "text": "Lamp out via wizard"}}),
            "photo": (io.BytesIO(_make_png_bytes(size=(100, 80))), "wiz.png"),
            "lat": "12.9715",
            "lng": "77.5945",
        },
        headers=H,
    )
    assert res_cit.status_code == 200
    body_cit = res_cit.get_json()
    assert body_cit["result"]["asset_id"] == "SL-022"
    assert body_cit["result"]["complaint_id"] == 16
    assert body_cit["actions"] == ["Filed Complaint C-16 on SL-022"]
    assert "Complaint C-16" in body_cit["reply"]
    assert list((tmp_path / "uploads").iterdir()) == []
    c16 = db["complaints"].find_one({"complaint_id": "CMP-000016"})
    assert len(c16["photo_attachment_ids"]) == 1 and c16["location"]["coordinates"] == [77.5945, 12.9715]

    # 2. Technician preserves submit_complaint capability via chat action bridge, while complaint list remains 403
    res_tech = tech.post(
        "/api/agent/chat",
        json={"action": {"tool": "submit_complaint", "args": {"asset_id": "SL-022", "text": "Tech field observation"}}},
        headers=H,
    )
    assert res_tech.status_code == 200 and res_tech.get_json()["result"]["complaint_id"] == 17
    assert tech.get("/api/complaints").status_code == 403
    assert tech.post("/api/complaints", json={"asset_id": "SL-022", "text": "Direct denied"}, headers=H).status_code == 403

    # 3. Officer/Admin structured record_inspection & report_failure execute via MongoWorkflowService
    res_insp = emp.post(
        "/api/agent/chat",
        json={"action": {"tool": "record_inspection", "args": {"asset_id": "SL-022", "condition": 2, "findings": "Loose wire"}}},
        headers=H,
    )
    assert res_insp.status_code == 200
    assert res_insp.get_json()["actions"] == ["Recorded inspection (2/5) on SL-022"]
    assert db["assets"].find_one({"asset_id": "SL-022"})["condition_rating"] == 4

    res_fail = emp.post(
        "/api/agent/chat",
        json={"action": {"tool": "report_failure", "args": {"asset_id": "SL-022", "text": "Relay burnt"}}},
        headers=H,
    )
    assert res_fail.status_code == 200
    assert res_fail.get_json()["result"]["status"] == "failure_recorded"
    assert db["maintenance_history"].find_one({"asset_id": "SL-022", "record_type": "confirmed_failure"}) is not None

    # 4. Staff-only actions enforce existing permissions (citizen and technician denied with 400)
    assert cit1.post("/api/agent/chat", json={"action": {"tool": "record_inspection", "args": {"asset_id": "SL-022", "condition": 5, "findings": "x"}}}, headers=H).status_code == 400
    assert tech.post("/api/agent/chat", json={"action": {"tool": "record_inspection", "args": {"asset_id": "SL-022", "condition": 5, "findings": "x"}}}, headers=H).status_code == 400
    assert cit1.post("/api/agent/chat", json={"action": {"tool": "report_failure", "args": {"asset_id": "SL-022", "text": "x"}}}, headers=H).status_code == 400
    assert tech.post("/api/agent/chat", json={"action": {"tool": "report_failure", "args": {"asset_id": "SL-022", "text": "x"}}}, headers=H).status_code == 400

    # 5. Operational triage and asset-registration actions now work cleanly in MongoDB mode with RBAC enforced
    assert adm.post("/api/agent/chat", json={"action": {"tool": "record_triage", "args": {"complaint_id": 16, "category": "Lighting", "urgency": "high"}}}, headers=H).status_code == 200
    assert adm.post("/api/agent/chat", json={"action": {"tool": "register_asset", "args": {"type": "Streetlight", "name": "New", "place": "P", "criticality": 2, "exposed": False}}}, headers=H).status_code == 200
    assert adm.post("/api/agent/chat", json={"action": {"tool": "run_planning_cycle", "args": {}}}, headers=H).status_code == 200
    assert emp.post("/api/agent/chat", json={"action": {"tool": "create_or_update_work_order", "args": {"asset_id": "SL-022", "kind": "Corrective repair", "days": 5, "reason": "x"}}}, headers=H).status_code == 200
    assert emp.post("/api/agent/chat", json={"action": {"tool": "assign_team", "args": {"order_id": 1, "team": "Electrical crew"}}}, headers=H).status_code == 400
    assert cit1.post("/api/agent/chat", json={"action": {"tool": "verify_work_order", "args": {"order_id": 1, "approved": True}}}, headers=H).status_code == 400
    assert adm.post("/api/agent/chat", json={"action": {"tool": "unknown_tool", "args": {}}}, headers=H).status_code == 400

    # 6. Free-form natural-language chat operates in read-only Phase 3B-4B mode and never triggers mutations
    cmps_before = len(db["complaints"].docs)
    free_res = cit1.post("/api/agent/chat", json={"message": "File a complaint on SL-022: free form test"}, headers=H)
    assert free_res.status_code == 200
    assert free_res.get_json()["actions"] == []
    assert free_res.get_json()["reply"]
    assert len(db["complaints"].docs) == cmps_before

    # 7. Scheduler remains inactive and .env production credentials stay un-loaded
    assert app.config["SCHEDULER_ACTIVE"] is False
    assert "MONGO_URI" not in os.environ

    # 8. Exact multipart Report form payload (asset_id, text, photo, lat, lng) & spoofing resistance
    spoof_res = cit1.post(
        "/api/complaints",
        data={
            "asset_id": "SL-022",
            "text": "Direct report form payload",
            "photo": (io.BytesIO(_make_png_bytes(size=(90, 90))), "lamp.png"),
            "lat": "12.971234",
            "lng": "77.591234",
            "citizen_id": "USR-00003",
            "user_id": "USR-00003",
            "role": "admin",
            "status": "resolved",
        },
        headers=H,
    )
    assert spoof_res.status_code == 201
    c_spoof = db["complaints"].find_one({"complaint_id": spoof_res.get_json()["complaint_id"]})
    assert c_spoof["citizen_id"] == "USR-00001"
    assert c_spoof["status"] != "resolved"
    assert cit1.post(
        "/api/complaints",
        json={"asset_id": "SL-022", "text": "Bad hazard", "safety_hazard": "invalid"},
        headers=H,
    ).status_code == 400
    assert cit1.post(
        "/api/agent/chat",
        json={"action": {"tool": "submit_complaint", "args": {"asset_id": "SL-022", "text": "Bad hazard", "safety_hazard": "invalid", "citizen_id": "USR-00003"}}},
        headers=H,
    ).status_code == 400


# ---------------------------------------------------------------------------
# Gated Live Integration Test (Requires BOTH MONGO_TEST_URI & MONGO_TEST_DB_NAME)
# ---------------------------------------------------------------------------

_LIVE_URI = os.environ.get("MONGO_TEST_URI", "").strip()
_LIVE_DB = os.environ.get("MONGO_TEST_DB_NAME", "").strip()


@pytest.mark.skipif(not (_LIVE_URI and _LIVE_DB), reason="MONGO_TEST_URI and MONGO_TEST_DB_NAME must both be set for live Phase 3B-2 integration tests.")
def test_live_mongodb_phase3b2_isolated_test_db(tmp_path):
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
            mgr.db["users"].insert_one({
                "user_id": "USR-00001",
                "legacy_user_id": 1,
                "username": "livecit",
                "full_name": "Live Citizen",
                "password_hash": generate_password_hash("password123"),
                "role": "citizen",
                "source_role": "public",
                "status": "active",
                "supervisor_id": None,
                "assigned_area_ids": ["AREA-WARD-DEMO"],
                "skills": [],
                "availability_status": "available",
                "workload_capacity": 0,
                "active_order_count": 0,
                "created_at": now,
                "updated_at": now,
            })
            mgr.db["assets"].insert_one({
                "asset_id": "SL-900",
                "asset_type": "streetlight",
                "poc_deep_focus": True,
                "asset_name": "Live Lamp",
                "location_name": "Main Rd",
                "ward": "Ward Demo",
                "area_id": "AREA-WARD-DEMO",
                "location": {"type": "Point", "coordinates": [77.59, 12.97]},
                "installed_on": now,
                "replaced_on": None,
                "expected_life_years": 10,
                "criticality": 3,
                "exposed_location": False,
                "location_risk_factor": 0.0,
                "status": "active",
                "condition_rating": 1,
                "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
                "last_inspected_at": now,
                "next_inspection_due": now + timedelta(days=90),
                "latest_risk": {
                    "score": 10,
                    "band": "Low",
                    "recurring_failure": False,
                    "criticality_floor_applied": False,
                    "calculated_at": now,
                    "explanation": "Low risk (10/100)",
                },
                "open_make_safe_count": 0,
                "created_at": now,
                "updated_at": now,
            })
            app = create_app(tmp_path, storage_backend="mongodb", mongo_config=cfg)
            try:
                c, res = _login(app, "livecit", "password123")
                assert res.status_code == 200
                up = c.post(
                    "/api/complaints",
                    data={"asset_id": "SL-900", "text": "Live photo test", "photo": (io.BytesIO(_make_png_bytes(size=(40, 40))), "p.png")},
                    headers=H,
                )
                assert up.status_code == 201
            finally:
                close_app_storage(app)
        finally:
            mgr.client.drop_database(db_name)

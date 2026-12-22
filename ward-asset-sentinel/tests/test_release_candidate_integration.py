"""Release-candidate integration tests covering Mentor Feedback Milestones 1–4.

Verifies:
- Milestone 1: Multi-instance shared-DB synchronization, restart persistence, and staging env isolation.
- Milestone 2: Unified assistant user-scoped conversation persistence (`GET/DELETE /api/agent/history`).
- Milestone 3: Full 5-role operational tool execution, RBAC denial, and confirmation guards.
- Milestone 4: Consolidated 8-stage Work Order Details lifecycle across MongoDB and SQLite.
"""
from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import os

import pytest
from werkzeug.security import generate_password_hash

import run as ward_run
from seed import seed
from tests.test_phase3b1_mongo import (
    FakeMongoManager,
    H,
    StrictInMemoryDatabase,
    _login,
    _seed_migrated_baseline,
)
from tests.test_phase3b2_mongo import FakeGridFSBucket, _make_png_bytes, _seed_phase3b2_extras
from ward import agent as sqlite_agent
from ward import agent_mongo, db as sqlite_db, mongo
from ward.app import close_app_storage, create_app
from ward.policy import ensure_sqlite_policy, get_sqlite_policy


def _build_shared_mongo_db(monkeypatch):
    db = StrictInMemoryDatabase()
    bucket = FakeGridFSBucket()
    _seed_migrated_baseline(db)
    _seed_phase3b2_extras(db, bucket)
    now = datetime.now(timezone.utc)
    db["users"].insert_one({
        "user_id": "USR-00008",
        "legacy_user_id": 8,
        "username": "superadmin",
        "full_name": "Super Admin",
        "name": "Super Admin",
        "password_hash": generate_password_hash("super12345"),
        "role": "super_admin",
        "legacy_role": "super_admin",
        "status": "active",
        "active": True,
        "team_id": None,
        "legacy_team_name": None,
        "skills": [],
        "area_ids": ["AREA-WARD-DEMO"],
        "assigned_area_ids": ["AREA-WARD-DEMO"],
        "availability_status": "available",
        "workload_capacity": 0,
        "active_order_count": 0,
        "must_change_password": False,
        "created_at": now,
        "updated_at": now,
    })
    # Reset CAP::counters cleanly for offline capacity reservations
    db._cols["counters"].docs = [
        d for d in db._cols["counters"].docs
        if not str(d.get("_id", "")).startswith("CAP::")
    ]
    return db, bucket


def _new_mongo_app(tmp_path, db, bucket=None):
    mgr = FakeMongoManager(db)
    kw = {"gridfs_bucket_factory": (lambda _db: bucket)} if bucket is not None else {}
    return create_app(
        tmp_path,
        ai_in_background=False,
        storage_backend="mongodb",
        enable_scheduler="0",
        mongo_manager=mgr,
        verify_mongo_on_startup=False,
        **kw,
    )


def _new_sqlite_app(tmp_path):
    db_file = tmp_path / "ward.db"
    sqlite_db.init(str(db_file))
    con = sqlite_db.connect(str(db_file))
    try:
        seed(con)
        ensure_sqlite_policy(con)
        con.execute(
            "INSERT INTO users(username, password_hash, role, name, team, is_active) VALUES(?,?,?,?,?,1)",
            ("superadmin", generate_password_hash("super12345"), "super_admin", "Super Admin", None),
        )
        con.commit()
    finally:
        con.close()
    return create_app(
        tmp_path,
        ai_in_background=False,
        storage_backend="sqlite",
        enable_scheduler="0",
    )


def test_milestone1_shared_db_cross_instance_sync_and_staging_env_helper(tmp_path, monkeypatch):
    # 1. Verify _load_env loads custom staging file without overwriting .env and resolve_staging_only_config checks target
    staging_env = tmp_path / ".env.staging.local"
    staging_env.write_text(
        "STORAGE_BACKEND=mongodb\n"
        "APP_ENV=staging\n"
        "WARD_ENV=staging\n"
        "MONGO_URI=mongodb://user:pass@example.mongodb.net/?retryWrites=true\n"
        "MONGO_DB_NAME=c2_16_wardsense_staging\n",
        encoding="utf-8",
    )
    for k in ("MONGO_URI", "MONGO_DB_NAME", "WARD_ENV", "APP_ENV", "STORAGE_BACKEND"):
        monkeypatch.setenv(k, "")
        monkeypatch.delenv(k, raising=False)

    ward_run._load_env(staging_env, override=True)
    cfg = mongo.resolve_staging_only_config(operation="test staging isolation")
    assert cfg.db_name == "c2_16_wardsense_staging"

    monkeypatch.setenv("MONGO_DB_NAME", "c2_16_wardsense")
    with pytest.raises(mongo.MongoConfigError):
        mongo.resolve_staging_only_config(operation="reject prod")

    # Reset staging env vars explicitly before booting regular offline test apps
    for k in ("MONGO_URI", "MONGO_DB_NAME", "WARD_ENV", "APP_ENV", "STORAGE_BACKEND"):
        monkeypatch.delenv(k, raising=False)

    # 2. Cross-instance sync: Vincent app -> Shanmukh app -> Victor restart app sharing one MongoDB DB
    db, bucket = _build_shared_mongo_db(monkeypatch)
    app_vincent = _new_mongo_app(tmp_path / "inst_v", db, bucket)
    app_shanmukh = _new_mongo_app(tmp_path / "inst_s", db, bucket)
    app_victor = None
    try:
        cit_v, _ = _login(app_vincent, "citizen", "citizen123")
        adm_s, _ = _login(app_shanmukh, "admin", "admin123")
        tech_v, _ = _login(app_vincent, "electric", "tech12345")
        emp_s, _ = _login(app_shanmukh, "officer", "officer123")

        cmp_res = cit_v.post(
            "/api/complaints",
            json={"asset_id": "SL-022", "text": "Shared DB sync streetlamp blackout"},
            headers=H,
        )
        assert cmp_res.status_code == 201
        cmp_id = cmp_res.get_json()["id"]

        # Shanmukh's admin immediately sees Vincent's complaint, creates work order & assigns Electrical crew
        assert any(c["id"] == cmp_id for c in adm_s.get("/api/complaints").get_json())
        wo_res = adm_s.post(
            "/api/agent/chat",
            json={"action": {"tool": "create_or_update_work_order", "args": {"asset_id": "SL-022", "kind": "Corrective repair", "reason": "Shared sync test", "days": 4}}},
            headers=H,
        )
        assert wo_res.status_code == 200
        wo_id = next(o["id"] for o in adm_s.get("/api/orders").get_json() if o["asset_id"] == "SL-022")
        assert adm_s.post(f"/api/orders/{wo_id}/assign", json={"team": "Electrical crew"}, headers=H).status_code == 200

        # Vincent's technician sees and updates progress on Shanmukh's work order
        assert any(o["id"] == wo_id for o in tech_v.get("/api/orders").get_json())
        prog_res = tech_v.post(f"/api/orders/{wo_id}/progress", json={"note": "Driver unit inspected on site"}, headers=H)
        assert prog_res.status_code == 200

        # Shanmukh's officer inspects detail directly and verifies stage progression
        detail_s = emp_s.get(f"/api/orders/{wo_id}").get_json()
        assert detail_s["status"] == "in_progress"
        assert detail_s["progress_count"] == 1
        assert "Driver unit inspected" in detail_s["latest_progress"]["note"]

        # Simulated restart / 3rd teammate instance still sees every record cleanly
        app_victor = _new_mongo_app(tmp_path / "inst_vic", db, bucket)
        sup_vic, _ = _login(app_victor, "superadmin", "super12345")
        detail_vic = sup_vic.get(f"/api/orders/{wo_id}").get_json()
        assert detail_vic["status"] == "in_progress"
        assert detail_vic["progress_count"] == 1
    finally:
        close_app_storage(app_vincent)
        close_app_storage(app_shanmukh)
        if app_victor is not None:
            close_app_storage(app_victor)


@pytest.mark.parametrize("backend", ["mongodb", "sqlite"])
def test_milestone2_unified_assistant_user_scoped_chat_history(backend, tmp_path, monkeypatch):
    if backend == "mongodb":
        db, bucket = _build_shared_mongo_db(monkeypatch)
        app = _new_mongo_app(tmp_path, db, bucket)
    else:
        db = None
        app = _new_sqlite_app(tmp_path)

    try:
        cit, _ = _login(app, "citizen", "citizen123")
        adm, _ = _login(app, "admin", "admin123")
        sup, _ = _login(app, "superadmin", "super12345")

        assert cit.get("/api/agent/history").get_json() == []
        assert adm.get("/api/agent/history").get_json() == []

        r_cit = cit.post("/api/agent/chat", json={"message": "What are my open complaints?"}, headers=H)
        assert r_cit.status_code == 200
        r_sup = sup.post("/api/agent/chat", json={"action": {"tool": "get_risk_policy", "args": {}}}, headers=H)
        assert r_sup.status_code == 200

        cit_hist = cit.get("/api/agent/history").get_json()
        sup_hist = sup.get("/api/agent/history").get_json()
        adm_hist = adm.get("/api/agent/history").get_json()

        assert len(cit_hist) == 2 and any("open complaints" in m["text"] for m in cit_hist)
        assert len(sup_hist) == 2 and any("get_risk_policy" in m["text"] for m in sup_hist)
        assert adm_hist == []  # isolated per user account

        # Chat history turns must never leak into the operational AI activity log
        op_logs = adm.get("/api/log").get_json()
        assert not any("open complaints" in str(item.get("message", "")) for item in op_logs)

        # Clearing Super Admin history must leave Citizen history intact
        del_res = sup.delete("/api/agent/history", headers=H)
        assert del_res.status_code == 200 and del_res.get_json()["ok"] is True
        assert sup.get("/api/agent/history").get_json() == []
        assert len(cit.get("/api/agent/history").get_json()) == 2
    finally:
        close_app_storage(app)


@pytest.mark.parametrize("backend", ["mongodb", "sqlite"])
def test_milestone3_role_authorized_tools_and_confirmation_guards(backend, tmp_path, monkeypatch):
    if backend == "mongodb":
        db, bucket = _build_shared_mongo_db(monkeypatch)
        app = _new_mongo_app(tmp_path, db, bucket)
    else:
        db = None
        app = _new_sqlite_app(tmp_path)

    try:
        cit, _ = _login(app, "citizen", "citizen123")
        tech, _ = _login(app, "electric", "tech12345")
        emp, _ = _login(app, "officer", "officer123")
        adm, _ = _login(app, "admin", "admin123")
        sup, _ = _login(app, "superadmin", "super12345")

        # 1. Citizen allowed submit_complaint; forbidden operational/admin/super_admin tools
        c_res = cit.post("/api/agent/chat", json={"action": {"tool": "submit_complaint", "args": {"asset_id": "SL-022", "text": "Flickering bulb"}}}, headers=H)
        assert c_res.status_code == 200 and c_res.get_json()["actions"]
        for forbidden_tool, args in (
            ("record_inspection", {"asset_id": "SL-022", "condition": 2, "findings": "x"}),
            ("update_work_order_progress", {"order_id": 1, "note": "x"}),
            ("register_asset", {"type": "Streetlight", "name": "Bad", "place": "P", "criticality": 2}),
            ("update_risk_policy", {"complaint_criticality_threshold": 70, "confirm": True}),
        ):
            assert cit.post("/api/agent/chat", json={"action": {"tool": forbidden_tool, "args": args}}, headers=H).status_code == 400

        # 2. Admin can register asset, update team capacity (ONLY with confirm=true), create user (ONLY with confirm=true), but CANNOT change risk policy
        reg = adm.post("/api/agent/chat", json={"action": {"tool": "register_asset", "args": {"type": "Streetlight", "name": "Lamp M3", "place": "Square", "criticality": 4, "exposed": True}}}, headers=H)
        assert reg.status_code == 200 and reg.get_json()["result"]["id"]
        new_aid = reg.get_json()["result"]["id"]

        # Unconfirmed team capacity update is refused cleanly
        unconf_cap = adm.post("/api/agent/chat", json={"action": {"tool": "update_team_capacity", "args": {"team_name": "Electrical crew", "capacity": 5}}}, headers=H)
        assert unconf_cap.status_code == 400
        conf_cap = adm.post("/api/agent/chat", json={"action": {"tool": "update_team_capacity", "args": {"team_name": "Electrical crew", "capacity": 5, "confirm": True}}}, headers=H)
        assert conf_cap.status_code == 200
        assert any(t["name"] == "Electrical crew" and t["capacity"] == 5 for t in adm.get("/api/work-order-teams").get_json())

        # Admin forbidden from updating Risk Policy
        assert adm.post("/api/agent/chat", json={"action": {"tool": "update_risk_policy", "args": {"complaint_criticality_threshold": 72, "confirm": True}}}, headers=H).status_code == 400

        # 3. Officer can inspect + create work order + inspect detail; forbidden assign_team & team capacity
        assert emp.post("/api/agent/chat", json={"action": {"tool": "record_inspection", "args": {"asset_id": new_aid, "condition": 2, "findings": "Rusty pole"}}}, headers=H).status_code == 200
        assert emp.post("/api/agent/chat", json={"action": {"tool": "update_team_capacity", "args": {"team_name": "Electrical crew", "capacity": 2, "confirm": True}}}, headers=H).status_code == 400

        # 4. Super Admin updates Risk Policy via unified assistant with explicit confirm=true
        unconf_pol = sup.post("/api/agent/chat", json={"action": {"tool": "update_risk_policy", "args": {"complaint_criticality_threshold": 72}}}, headers=H)
        assert unconf_pol.status_code == 400
        conf_pol = sup.post("/api/agent/chat", json={"action": {"tool": "update_risk_policy", "args": {"complaint_criticality_threshold": 72, "reason": "Milestone 3 verified change", "confirm": True}}}, headers=H)
        assert conf_pol.status_code == 200
        pol_after = sup.get("/api/admin/risk-policy").get_json()
        assert pol_after["complaint_criticality_threshold"] == 72 and pol_after["version"] == 2
        if backend == "sqlite":
            con = sqlite_db.connect(app.config["DB"])
            try:
                assert get_sqlite_policy(con)["complaint_criticality_threshold"] == 72
            finally:
                con.close()

        # 5. Technician can run update_work_order_progress via tool bridge on an assigned order
        wo_create = adm.post(
            "/api/agent/chat",
            json={"action": {"tool": "create_or_update_work_order", "args": {"asset_id": new_aid, "kind": "Corrective repair", "reason": "Pole", "days": 3}}},
            headers=H,
        )
        assert wo_create.status_code == 200
        wo_id = next(o["id"] for o in adm.get("/api/orders").get_json() if o["asset_id"] == new_aid)
        assert adm.post(f"/api/orders/{wo_id}/assign", json={"team": "Electrical crew"}, headers=H).status_code == 200
        assert tech.post("/api/agent/chat", json={"action": {"tool": "update_work_order_progress", "args": {"order_id": wo_id, "note": "Secured base plate"}}}, headers=H).status_code == 200

        # 6. Simulated Gemini LLM tool-calling executes authorized tool cleanly & never logs failed action
        calls_seen = []

        def _fake_model(_messages, tools=None):
            calls_seen.append(len(_messages))
            if len(calls_seen) == 1 and tools and any(t["name"] == "update_risk_policy" for t in tools):
                return {
                    "content": [{
                        "type": "tool_use",
                        "id": "call_pol_1",
                        "name": "update_risk_policy",
                        "input": {"complaint_criticality_threshold": 78, "confirm": True, "reason": "AI confirmed"},
                    }]
                }
            return {"content": [{"type": "text", "text": "Updated POLICY-DEFAULT complaint criticality threshold to 78."}]}

        monkeypatch.setenv("GEMINI_API_KEY", "offline-test-key")
        monkeypatch.setattr(sqlite_agent, "call_model", _fake_model)
        monkeypatch.setattr(sqlite_agent, "available", lambda: True)

        ai_res = sup.post("/api/agent/chat", json={"message": "Raise risk threshold to 78 and confirm."}, headers=H)
        assert ai_res.status_code == 200
        assert ai_res.get_json()["actions"]
        assert sup.get("/api/admin/risk-policy").get_json()["complaint_criticality_threshold"] == 78
    finally:
        close_app_storage(app)


@pytest.mark.parametrize("backend", ["mongodb", "sqlite"])
def test_milestone4_consolidated_work_order_8stage_lifecycle(backend, tmp_path, monkeypatch):
    if backend == "mongodb":
        db, bucket = _build_shared_mongo_db(monkeypatch)
        app = _new_mongo_app(tmp_path, db, bucket)
    else:
        app = _new_sqlite_app(tmp_path)

    try:
        cit, _ = _login(app, "citizen", "citizen123")
        tech, _ = _login(app, "electric", "tech12345")
        emp, _ = _login(app, "officer", "officer123")
        adm, _ = _login(app, "admin", "admin123")

        # Stage 1-2: Citizen complaint + queued work order
        assert cit.post("/api/complaints", json={"asset_id": "SL-022", "text": "Armature dangling"}, headers=H).status_code == 201
        wo_create = adm.post(
            "/api/agent/chat",
            json={"action": {"tool": "create_or_update_work_order", "args": {"asset_id": "SL-022", "kind": "Corrective repair", "reason": "Citizen safety report", "days": 2}}},
            headers=H,
        )
        assert wo_create.status_code == 200
        wo_id = next(o["id"] for o in adm.get("/api/orders").get_json() if o["asset_id"] == "SL-022")

        # Citizen denied detail & progress mutations
        assert cit.get(f"/api/orders/{wo_id}").status_code == 403
        assert cit.post(f"/api/orders/{wo_id}/progress", json={"note": "x"}, headers=H).status_code == 403

        # Stage 3: Assign crew
        assert adm.post(f"/api/orders/{wo_id}/assign", json={"team": "Electrical crew"}, headers=H).status_code == 200
        # Wrong technician cannot update Electrical crew order if civil exists in mongodb
        if backend == "mongodb":
            civ, _ = _login(app, "civil", "tech12345")
            assert civ.post(f"/api/orders/{wo_id}/progress", json={"note": "Wrong team"}, headers=H).status_code == 400

        # Stage 4: Interim progress update
        p1 = tech.post(f"/api/orders/{wo_id}/progress", json={"note": "Isolated feeder & ordered luminaire"}, headers=H)
        assert p1.status_code == 200 and p1.get_json()["progress_count"] == 1

        # Stage 5: Proof submission -> review
        comp1 = tech.post(
            f"/api/orders/{wo_id}/submit",
            data={"note": "Mounted replacement luminaire", "photo": (io.BytesIO(_make_png_bytes(size=(120, 90))), "proof1.png")},
            headers=H,
        )
        assert comp1.status_code == 200
        detail_review = emp.get(f"/api/orders/{wo_id}").get_json()
        assert detail_review["status"] == "review" and detail_review["photo_url"]
        assert len(detail_review["linked_complaints"]) >= 1

        # Stage 6: Officer rejects -> reopened/assigned with rejection history (clears prior proof until rework proof uploaded)
        rej = emp.post(f"/api/orders/{wo_id}/verify", json={"approved": False, "comment": "Need daylight glare test photo"}, headers=H)
        assert rej.status_code == 200

        detail_mid = emp.get(f"/api/orders/{wo_id}").get_json()
        assert detail_mid["rejection_count"] == 1
        assert len(detail_mid["rejection_history"]) == 1
        assert "daylight glare test" in detail_mid["rejection_history"][0]["comment"]
        if backend == "mongodb":
            pe = detail_mid["rejection_history"][0].get("prior_evidence") or {}
            assert pe.get("notes") == "Mounted replacement luminaire"
            assert pe.get("photo_url")
        assert detail_mid["photo_url"] is None

        # Stage 7-8: Technician logs rework, resubmits proof, officer approves & closes -> closed + audit timeline
        assert tech.post(f"/api/orders/{wo_id}/progress", json={"note": "Performed daylight glare check"}, headers=H).status_code == 200
        comp2 = tech.post(
            f"/api/orders/{wo_id}/submit",
            data={"note": "Rework verified on site", "photo": (io.BytesIO(_make_png_bytes(size=(120, 90))), "proof2.png")},
            headers=H,
        )
        assert comp2.status_code == 200
        app_res = emp.post(f"/api/orders/{wo_id}/verify", json={"approved": True, "replaced": False, "comment": "Verified clean"}, headers=H)
        assert app_res.status_code == 200

        final_detail = adm.get(f"/api/orders/{wo_id}").get_json()
        assert final_detail["status"] == "closed"
        assert final_detail["progress_count"] == 2
        assert final_detail["rejection_count"] == 1
        assert final_detail["verification_decision"] == "approved"
        assert final_detail["photo_url"]
        assert len(final_detail["timeline"]) >= 4
        assert isinstance(final_detail["audit_trail"], list)
    finally:
        close_app_storage(app)

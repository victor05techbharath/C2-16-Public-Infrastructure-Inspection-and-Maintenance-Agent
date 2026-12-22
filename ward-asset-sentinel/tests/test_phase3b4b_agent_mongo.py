"""Comprehensive Phase 3B-4B tests for MongoDB Asset Intelligence & Read-Only AI Chat Foundation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest
import requests

from tests.test_phase3b1_mongo import (
    FakeMongoManager,
    H,
    StrictInMemoryDatabase,
    _login,
    _seed_migrated_baseline,
)
from tests.test_phase3b2_mongo import FakeGridFSBucket, _seed_phase3b2_extras
from tests.test_phase3b3_mongo import _seed_phase3b3_orders
from ward import agent, db as sqlite_db, policy, risk
from ward.app import close_app_storage, create_app
from ward.provision import provision_super_admin_mongo


@pytest.fixture
def phase3b4b_env(tmp_path, monkeypatch):
    for var in ("MONGO_URI", "MONGO_DB_NAME", "MONGO_TEST_URI", "MONGO_TEST_DB_NAME", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    mdb = StrictInMemoryDatabase()
    bucket = FakeGridFSBucket()
    _seed_migrated_baseline(mdb)
    _seed_phase3b2_extras(mdb, bucket)
    _seed_phase3b3_orders(mdb)

    # Seed realistic Phase 3B-4B inspection, repair maintenance, historical v1 assessment, and missing-field asset
    now = datetime.now(timezone.utc)
    mdb["inspections"].insert_one({
        "inspection_id": "INSP-00001",
        "asset_id": "SL-014",
        "area_id": "AREA-WARD-DEMO",
        "inspector_id": "USR-00002",
        "work_order_id": None,
        "inspection_date": now - timedelta(days=12),
        "raw_notes": "Pole wiring corroded near base plate",
        "structured_findings": None,
        "condition_rating": 4,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "inspection_status": "follow_up_required",
        "next_inspection_due": now + timedelta(days=18),
        "photo_attachment_ids": [],
        "created_at": now - timedelta(days=12),
    })
    mdb["maintenance_history"].insert_one({
        "maintenance_id": "MNT-REPAIR-01",
        "failure_id": None,
        "asset_id": "SL-014",
        "area_id": "AREA-WARD-DEMO",
        "record_type": "repair",
        "work_order_id": "WO-00001",
        "occurred_at": now - timedelta(days=20),
        "safety_hazard": False,
        "counts_toward_recurrence": False,
        "summary": "Replaced ballast fuse temporarily",
    })
    mdb["risk_assessments"].insert_one({
        "risk_score_id": "RS-00001",
        "asset_id": "SL-014",
        "area_id": "AREA-WARD-DEMO",
        "trigger_type": "complaint",
        "calculated_at": now - timedelta(days=5),
        "risk_score": 78,
        "risk_band": "Critical",
        "weights_used": dict(risk.WEIGHTS),
        "factors_norm": {k: 0.5 for k in risk.WEIGHTS},
        "recurring_failure_flag": True,
        "criticality_floor_applied": False,
        "policy_id": "POLICY-DEFAULT",
        "policy_version": 1,
        "complaint_criticality_threshold": 60,
        "explanation": "Historical v1 snapshot",
    })
    mdb["assets"].insert_one({
        "asset_id": "RD-MISS",
        "asset_type": "road",
        "poc_deep_focus": False,
        "asset_name": "Missing Meta Road",
        "location_name": "North Bypass",
        "ward": "Ward Demo",
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [77.60, 12.98]},
        "coordinate_provenance": "synthetic_grid",
        "installed_on": now - timedelta(days=100),
        "replaced_on": None,
        "expected_life_years": 10,
        "criticality": 2,
        "exposed_location": False,
        "location_risk_factor": 0.0,
        "status": "active",
        "condition_rating": 1,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "last_inspected_at": now - timedelta(days=10),
        "next_inspection_due": now + timedelta(days=90),
        "latest_risk": {
            "score": 6,
            "band": "Low",
            "recurring_failure": False,
            "criticality_floor_applied": False,
            "calculated_at": now,
            "explanation": "Low risk",
        },
        "open_make_safe_count": 0,
        "created_at": now,
        "updated_at": now,
    })
    # Remove optional expected_life_years on RD-MISS doc directly to verify missing-vs-zero distinction
    rd_doc = next(d for d in mdb["assets"].docs if d["asset_id"] == "RD-MISS")
    rd_doc.pop("expected_life_years", None)

    provision_super_admin_mongo(
        mdb,
        username="superboss",
        name="Super Boss",
        password="SuperAdmin!Pass123",
    )
    mgr = FakeMongoManager(mdb)
    app = create_app(
        tmp_path,
        ai_in_background=False,
        storage_backend="mongodb",
        enable_scheduler="0",
        mongo_manager=mgr,
        verify_mongo_on_startup=False,
        gridfs_bucket_factory=lambda _db: bucket,
    )
    yield app, mdb, mgr, tmp_path
    close_app_storage(app)


def test_asset_intelligence_context_lifecycle_missing_fields_and_policy_traceability(phase3b4b_env):
    app, mdb, _, _ = phase3b4b_env
    emp, _ = _login(app, "officer", "officer123")
    sup, _ = _login(app, "superboss", "SuperAdmin!Pass123")

    # Full lifecycle retrieval via get_asset_history read-only chat tool
    r_hist = emp.post("/api/agent/chat", json={"action": {"tool": "get_asset_history", "args": {"asset_id": "SL-014"}}}, headers=H)
    assert r_hist.status_code == 200
    body = r_hist.get_json()
    assert body["actions"] == []
    dossier = body["result"]

    assert dossier["asset"]["asset_id"] == "SL-014"
    assert dossier["asset"]["installed_on"] is not None
    assert dossier["asset"]["replaced_on"] is None
    assert dossier["asset"]["expected_life_years"] == 10
    assert dossier["asset"]["risk"]["recurring"] is True
    assert dossier["active_policy"]["policy_id"] == "POLICY-DEFAULT"
    assert dossier["active_policy"]["version"] == 1
    assert dossier["active_policy"]["complaint_criticality_threshold"] == 60

    assert len(dossier["inspections"]) == 1
    assert dossier["inspections"][0]["inspection_id"] == "INSP-00001"
    assert len(dossier["confirmed_failures"]) >= 3
    assert len(dossier["maintenance_history"]) == 1
    assert dossier["maintenance_history"][0]["maintenance_id"] == "MNT-REPAIR-01"
    assert len(dossier["complaints"]) >= 3
    assert all("complaint_criticality" in c for c in dossier["complaints"])
    assert len(dossier["work_orders"]) >= 1
    assert len(dossier["risk_assessments"]) >= 1
    assert dossier["risk_assessments"][0]["policy_version"] == 1
    assert isinstance(dossier["teams"], list) and len(dossier["teams"]) >= 2

    # Missing expected_life_years stays None (never fabricated as 0 or default) and genuine 0 counts remain 0
    r_miss = emp.post("/api/agent/chat", json={"action": {"tool": "get_asset_history", "args": {"asset_id": "RD-MISS"}}}, headers=H)
    assert r_miss.status_code == 200
    miss_dossier = r_miss.get_json()["result"]
    assert miss_dossier["asset"]["expected_life_years"] is None
    assert miss_dossier["asset"]["replaced_on"] is None
    assert miss_dossier["inspections"] == []
    assert miss_dossier["confirmed_failures"] == []
    assert miss_dossier["complaints"] == []

    # Dynamic policy update alters subsequent complaint classification while keeping historical assessment v1 intact
    mdb["complaints"].update_one({"complaint_id": "CMP-000001"}, {"$set": {"ai_urgency": "medium"}})
    sup.patch("/api/admin/risk-policy", json={"complaint_criticality_threshold": 35}, headers=H)
    r_hist_v2 = emp.post("/api/agent/chat", json={"action": {"tool": "get_asset_history", "args": {"asset_id": "SL-014"}}}, headers=H)
    dossier_v2 = r_hist_v2.get_json()["result"]
    assert dossier_v2["active_policy"]["version"] == 2
    assert dossier_v2["active_policy"]["complaint_criticality_threshold"] == 35
    cmp1 = next(c for c in dossier_v2["complaints"] if c["complaint_id"] == "CMP-000001")
    assert cmp1["complaint_criticality"]["is_critical"] is True
    assert dossier_v2["risk_assessments"][-1]["policy_version"] == 1


def test_role_scoped_read_only_tools_isolation_technician_parity_and_bounds(phase3b4b_env):
    app, mdb, _, _ = phase3b4b_env
    anon = app.test_client()
    cit1, _ = _login(app, "citizen", "citizen123")
    cit2, _ = _login(app, "citizen2", "citizen123")
    elec, _ = _login(app, "electric", "tech12345")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")
    sup, _ = _login(app, "superboss", "SuperAdmin!Pass123")

    # Seed a complaint specifically for citizen2 so we verify citizen isolation
    cit2_res = cit2.post("/api/complaints", json={"asset_id": "SL-022", "text": "Private citizen2 report"}, headers=H)
    assert cit2_res.status_code == 201

    # Unauthenticated blocked 401
    assert anon.post("/api/agent/chat", json={"message": "List assets"}, headers=H).status_code == 401

    # list_ward_assets works for all authenticated roles and respects bounded limit + rejects invalid limit
    for c in (cit1, elec, emp, adm, sup):
        r = c.post("/api/agent/chat", json={"action": {"tool": "list_ward_assets", "args": {"limit": 2}}}, headers=H)
        assert r.status_code == 200
        res_items = r.get_json()["result"]
        assert len(res_items) == 2
        assert all("password_hash" not in item for item in res_items)

    assert cit1.post("/api/agent/chat", json={"action": {"tool": "list_ward_assets", "args": {"limit": True}}}, headers=H).status_code == 400
    assert cit1.post("/api/agent/chat", json={"action": {"tool": "list_ward_assets", "args": {"limit": 0}}}, headers=H).status_code == 400

    # Citizen isolation on list_complaints: cit1 never sees cit2's private report; cit2 sees only own
    c1_list = cit1.post("/api/agent/chat", json={"action": {"tool": "list_complaints", "args": {}}}, headers=H).get_json()["result"]
    c2_list = cit2.post("/api/agent/chat", json={"action": {"tool": "list_complaints", "args": {}}}, headers=H).get_json()["result"]
    assert all("Private citizen2 report" not in c["text"] for c in c1_list)
    assert len(c2_list) == 1 and c2_list[0]["text"] == "Private citizen2 report"

    # Technician parity: GET /api/complaints stays 403, chat tool list_complaints succeeds (non-PII summary) matching SQLite COMMON_CHAT_TOOLS,
    # list_my_work_orders succeeds, and get_asset_history is strictly forbidden (400) for citizen & technician
    assert elec.get("/api/complaints").status_code == 403
    tech_cmps = elec.post("/api/agent/chat", json={"action": {"tool": "list_complaints", "args": {}}}, headers=H)
    assert tech_cmps.status_code == 200
    assert all("citizen_id" not in c and "password_hash" not in c for c in tech_cmps.get_json()["result"])
    assert elec.post("/api/agent/chat", json={"action": {"tool": "list_my_work_orders", "args": {}}}, headers=H).status_code == 200

    assert cit1.post("/api/agent/chat", json={"action": {"tool": "get_asset_history", "args": {"asset_id": "SL-014"}}}, headers=H).status_code == 400
    assert elec.post("/api/agent/chat", json={"action": {"tool": "get_asset_history", "args": {"asset_id": "SL-014"}}}, headers=H).status_code == 400

    # Staff/Admin/Super Admin can all run get_asset_history
    for staff_client in (emp, adm, sup):
        assert staff_client.post("/api/agent/chat", json={"action": {"tool": "get_asset_history", "args": {"asset_id": "SL-014"}}}, headers=H).status_code == 200


def test_spoofed_identity_and_role_rejected_everywhere(phase3b4b_env):
    app, _, _, _ = phase3b4b_env
    cit, _ = _login(app, "citizen", "citizen123")

    # Top-level spoofed role/user_id rejected cleanly
    for bad_body in (
        {"message": "Show SL-014", "role": "admin"},
        {"message": "Show SL-014", "user_id": "USR-00003"},
        {"message": "Show SL-014", "actor_id": "USR-00003"},
        {"message": "Show SL-014", "team": "Electrical crew"},
        {"message": "Show SL-014", "permissions": ["super_admin"]},
    ):
        r = cit.post("/api/agent/chat", json=bad_body, headers=H)
        assert r.status_code == 400

    # Tool args spoofing rejected cleanly
    for bad_args in (
        {"citizen_id": "USR-00006"},
        {"role": "admin"},
        {"user_id": "USR-00002"},
    ):
        r = cit.post("/api/agent/chat", json={"action": {"tool": "list_complaints", "args": bad_args}}, headers=H)
        assert r.status_code == 400


def test_ai_chat_model_loop_isolation_and_provider_unavailable_circuit_fallback(phase3b4b_env, monkeypatch):
    app, mdb, mgr, tmp_path = phase3b4b_env
    cit, _ = _login(app, "citizen", "citizen123")
    elec, _ = _login(app, "electric", "tech12345")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")

    # Forbid any SQLite access during MongoDB chat workflows
    def _no_sqlite(*_a, **_kw):
        raise AssertionError("SQLite unexpectedly called in MongoDB mode")

    monkeypatch.setattr(sqlite_db, "connect", _no_sqlite)
    monkeypatch.setattr(agent, "chat_for_user", _no_sqlite)
    monkeypatch.setattr(agent, "run", _no_sqlite)

    # 1. No API key configured -> immediate deterministic role-scoped rule summary (200)
    r_cit = cit.post("/api/agent/chat", json={"message": "What is my complaint status?"}, headers=H)
    r_tech = elec.post("/api/agent/chat", json={"message": "My tasks?"}, headers=H)
    r_emp = emp.post("/api/agent/chat", json={"message": "Inspect SL-014"}, headers=H)
    assert r_cit.status_code == 200 and "complaint" in r_cit.get_json()["reply"].lower()
    assert r_tech.status_code == 200 and "Electrical crew" in r_tech.get_json()["reply"]
    assert r_emp.status_code == 200 and "SL-014" in r_emp.get_json()["reply"] and "POLICY-DEFAULT" in r_emp.get_json()["reply"]
    assert mgr.transaction_count == 0
    assert not (tmp_path / "ward.db").exists()

    # 2. Active provider with tool loop + rejection of unauthorized tool attempts + zero transactions
    monkeypatch.setenv("GEMINI_API_KEY", "offline-test-key")
    calls_seen = []

    def fake_model_ok(messages, tools=None):
        calls_seen.append(len(messages))
        if len(calls_seen) == 1:
            return {
                "content": [
                    {"type": "tool_use", "id": "c1", "name": "get_asset_history", "input": {"asset_id": "SL-014"}},
                    {"type": "tool_use", "id": "c2", "name": "update_risk_policy", "input": {"complaint_criticality_threshold": 75, "confirm": True}},
                ]
            }
        # Inspect tool_result sent back to verify unauthorized tool (admin -> update_risk_policy) was blocked
        last_results = messages[-1]["content"]
        blocked = next(x for x in last_results if x["tool_use_id"] == "c2")
        assert blocked["is_error"] is True
        ok_res = next(x for x in last_results if x["tool_use_id"] == "c1")
        assert ok_res["is_error"] is False
        parsed = json.loads(ok_res["content"])
        assert parsed["asset"]["asset_id"] == "SL-014"
        return {"content": [{"type": "text", "text": "SL-014 is Critical with 3 failures under POLICY-DEFAULT v1."}]}

    monkeypatch.setattr(agent, "call_model", fake_model_ok)
    r_live = adm.post("/api/agent/chat", json={"message": "Explain SL-014 risk and policy"}, headers=H)
    assert r_live.status_code == 200
    assert "SL-014" in r_live.get_json()["reply"]
    assert r_live.get_json()["actions"] == []
    assert mgr.transaction_count == 0

    # 3. Provider failure trips circuit breaker: returns 200 rule fallback, logs safely, and does not hammer down provider
    fail_count = 0

    def fake_model_down(messages, tools=None):
        nonlocal fail_count
        fail_count += 1
        raise requests.ConnectionError("provider down secret=should_not_log")

    monkeypatch.setattr(agent, "call_model", fake_model_down)
    logs_before = len(mdb["agent_logs"].docs)
    r_fb1 = adm.post("/api/agent/chat", json={"message": "Explain SL-014"}, headers=H)
    r_fb2 = adm.post("/api/agent/chat", json={"message": "Any high risk assets?"}, headers=H)
    assert r_fb1.status_code == 200 and "AI service unavailable" in r_fb1.get_json()["reply"]
    assert r_fb2.status_code == 200 and "AI service unavailable" in r_fb2.get_json()["reply"]
    assert fail_count == 1  # Cooldown prevented repeated provider calls!
    new_logs = mdb["agent_logs"].docs[logs_before:]
    assert len(new_logs) == 1
    assert new_logs[0]["message"] == "AI chat fallback: ConnectionError"
    assert "should_not_log" not in new_logs[0]["message"]


def test_empty_database_and_existing_structured_tools_remain_functional(tmp_path, monkeypatch):
    for var in ("MONGO_URI", "MONGO_DB_NAME", "MONGO_TEST_URI", "MONGO_TEST_DB_NAME", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    mdb = StrictInMemoryDatabase()
    _seed_migrated_baseline(mdb)
    for col in ("assets", "complaints", "work_orders", "inspections", "maintenance_history", "risk_assessments"):
        mdb[col].docs.clear()
    mgr = FakeMongoManager(mdb)
    app = create_app(
        tmp_path,
        ai_in_background=False,
        storage_backend="mongodb",
        enable_scheduler="0",
        mongo_manager=mgr,
        verify_mongo_on_startup=False,
    )
    try:
        emp, _ = _login(app, "officer", "officer123")
        cit, _ = _login(app, "citizen", "citizen123")
        r1 = emp.post("/api/agent/chat", json={"message": "Summarize ward assets"}, headers=H)
        r2 = cit.post("/api/agent/chat", json={"message": "My complaints?"}, headers=H)
        assert r1.status_code == 200 and "No infrastructure assets" in r1.get_json()["reply"]
        assert r2.status_code == 200 and "0 submitted complaints" in r2.get_json()["reply"]
        # record_triage is active (400 validation for nonexistent complaint, not 503); unsupported check-photo remains 503
        assert emp.post("/api/agent/chat", json={"action": {"tool": "record_triage", "args": {"complaint_id": 1, "category": "x", "urgency": "high"}}}, headers=H).status_code == 400
        assert emp.post("/api/orders/1/check-photo", json={}, headers=H).status_code == 503
    finally:
        close_app_storage(app)

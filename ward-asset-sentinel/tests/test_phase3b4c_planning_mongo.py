"""Comprehensive Phase 3B-4C tests for MongoDB Maintenance Planning and Controlled Execution."""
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
from ward import agent, db as sqlite_db, risk, service
from ward.app import close_app_storage, create_app
from ward.provision import provision_super_admin_mongo


@pytest.fixture
def phase3b4c_env(tmp_path, monkeypatch):
    for var in (
        "MONGO_URI",
        "MONGO_DB_NAME",
        "MONGO_TEST_URI",
        "MONGO_TEST_DB_NAME",
        "GEMINI_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    mdb = StrictInMemoryDatabase()
    bucket = FakeGridFSBucket()
    _seed_migrated_baseline(mdb)
    _seed_phase3b2_extras(mdb, bucket)
    _seed_phase3b3_orders(mdb)

    now = datetime.now(timezone.utc)
    # Seed a healthy low-risk road asset for preventive inspection & evidence-free escalation checks
    mdb["assets"].insert_one({
        "asset_id": "RD-HEALTHY",
        "asset_type": "road",
        "poc_deep_focus": False,
        "asset_name": "Civic Plaza Road",
        "location_name": "Civic Plaza",
        "ward": "Ward Demo",
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [77.61, 12.97]},
        "coordinate_provenance": "synthetic_grid",
        "installed_on": now - timedelta(days=90),
        "replaced_on": None,
        "expected_life_years": 8,
        "criticality": 2,
        "exposed_location": False,
        "location_risk_factor": 0.0,
        "status": "active",
        "condition_rating": 1,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "last_inspected_at": now - timedelta(days=10),
        "next_inspection_due": now + timedelta(days=90),
        "latest_risk": {
            "score": 5,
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
    # Seed an overdue low-risk streetlight with no open order yet for deterministic planning pickup
    mdb["assets"].insert_one({
        "asset_id": "SL-OVERDUE",
        "asset_type": "streetlight",
        "poc_deep_focus": True,
        "asset_name": "Overdue Lamp",
        "location_name": "Park Corner",
        "ward": "Ward Demo",
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [77.62, 12.97]},
        "coordinate_provenance": "synthetic_grid",
        "installed_on": now - timedelta(days=300),
        "replaced_on": None,
        "expected_life_years": 10,
        "criticality": 2,
        "exposed_location": False,
        "location_risk_factor": 0.0,
        "status": "active",
        "condition_rating": 1,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "last_inspected_at": now - timedelta(days=150),
        "next_inspection_due": now - timedelta(days=60),
        "latest_risk": {
            "score": 8,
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


def test_manual_planning_cycle_rbac_capacity_and_no_sqlite(phase3b4c_env, monkeypatch):
    app, mdb, mgr, tmp_path = phase3b4c_env
    monkeypatch.setattr(sqlite_db, "connect", lambda *a, **k: pytest.fail("SQLite must not run in MongoDB mode"))

    cit, _ = _login(app, "citizen", "citizen123")
    tech, _ = _login(app, "electric", "tech12345")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")
    sup, _ = _login(app, "superboss", "SuperAdmin!Pass123")

    # RBAC: citizen, technician, officer forbidden; admin & super_admin permitted
    assert app.test_client().post("/api/agent/run", json={}, headers=H).status_code == 401
    assert cit.post("/api/agent/run", json={}, headers=H).status_code == 403
    assert tech.post("/api/agent/run", json={}, headers=H).status_code == 403
    assert emp.post("/api/agent/run", json={}, headers=H).status_code == 403
    assert emp.post("/api/agent/chat", json={"action": {"tool": "run_planning_cycle", "args": {}}}, headers=H).status_code == 400

    # Manual planning cycle with no AI key runs deterministically, enforces capacity, logs activity
    r_run = adm.post("/api/agent/run", json={}, headers=H)
    assert r_run.status_code == 200
    data = r_run.get_json()
    assert data["created"] >= 1
    assert any(a["asset_id"] == "SL-014" for a in data["recurring_high_risk_assets"])
    assert any(o["asset_id"] == "SL-OVERDUE" for o in data["overdue_inspections"])
    assert mdb["work_orders"].find_one({"asset_id": "SL-OVERDUE", "is_active_standard_order": True}) is not None

    # Enforce active-order uniqueness per asset and team capacity bounds
    for doc in mdb["assets"].docs:
        aid = doc["asset_id"]
        std_open = [w for w in mdb["work_orders"].docs if w["asset_id"] == aid and w.get("is_active_standard_order")]
        assert len(std_open) <= 1

    elec_cap = next(
        t["capacity"]
        for t in mdb["risk_policies"].find_one({"policy_id": "POLICY-DEFAULT"})["legacy_teams"]
        if t["legacy_team_name"] == "Electrical crew"
    )
    elec_active = [
        w
        for w in mdb["work_orders"].docs
        if w.get("legacy_team_name") == "Electrical crew"
        and w.get("status") in ("assigned", "in_progress", "partial_blocked", "review")
    ]
    assert len(elec_active) <= elec_cap
    assert any("Planning cycle" in log["message"] for log in mdb["agent_logs"].docs)
    assert not (tmp_path / "ward.db").exists()

    # Super Admin can also invoke structured run_planning_cycle idempotently
    r_sup = sup.post("/api/agent/chat", json={"action": {"tool": "run_planning_cycle", "args": {}}}, headers=H)
    assert r_sup.status_code == 200
    assert r_sup.get_json()["result"]["created"] == 0


def test_create_or_update_work_order_rules_priority_and_retry_idempotency(phase3b4c_env, monkeypatch):
    app, mdb, _, _ = phase3b4c_env
    monkeypatch.setattr(sqlite_db, "connect", lambda *a, **k: pytest.fail("SQLite must not run in MongoDB mode"))

    cit, _ = _login(app, "citizen", "citizen123")
    tech, _ = _login(app, "electric", "tech12345")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")

    assert cit.post("/api/agent/chat", json={"action": {"tool": "create_or_update_work_order", "args": {"asset_id": "SL-022", "kind": "Corrective repair", "days": 5, "reason": "x"}}}, headers=H).status_code == 400
    assert tech.post("/api/agent/chat", json={"action": {"tool": "create_or_update_work_order", "args": {"asset_id": "SL-022", "kind": "Corrective repair", "days": 5, "reason": "x"}}}, headers=H).status_code == 400

    # Attempt weak preventive 30-day order on recurring SL-014 -> deterministic engine refuses to weaken!
    r_sl14 = emp.post(
        "/api/agent/chat",
        json={
            "action": {
                "tool": "create_or_update_work_order",
                "args": {"asset_id": "SL-014", "kind": risk.KINDS[0], "days": 30, "reason": "Routine lamp check"},
            }
        },
        headers=H,
    )
    assert r_sl14.status_code == 200
    wo_sl14 = r_sl14.get_json()["result"]["order"]
    assert wo_sl14["kind"] == risk.KINDS[3]
    assert wo_sl14["priority"] in ("High", "Critical")
    max_due = (datetime.now(timezone.utc).date() + timedelta(days=3)).isoformat()
    assert wo_sl14["due_on"] <= max_due
    raw_sl14 = mdb["work_orders"].find_one({"work_order_id": wo_sl14["work_order_id"]})
    assert raw_sl14["verification"]["supervisor_approval_required"] is True
    assert raw_sl14["status"] != "closed"

    # Create corrective order on SL-OVERDUE (starts with no open order), then test retry idempotency and downgrade guard
    r_new = emp.post(
        "/api/agent/chat",
        json={
            "action": {
                "tool": "create_or_update_work_order",
                "args": {"asset_id": "SL-OVERDUE", "kind": risk.KINDS[2], "days": 7, "reason": "Driver wiring burnt"},
            }
        },
        headers=H,
    )
    assert r_new.status_code == 200
    res1 = r_new.get_json()["result"]
    assert res1["created"] is True
    count_orders_before = len(mdb["work_orders"].docs)
    logs_before = len(mdb["agent_logs"].docs)

    # Exact duplicate retry creates no duplicate order or log
    r_retry = emp.post(
        "/api/agent/chat",
        json={
            "action": {
                "tool": "create_or_update_work_order",
                "args": {"asset_id": "SL-OVERDUE", "kind": risk.KINDS[2], "days": 7, "reason": "Driver wiring burnt"},
            }
        },
        headers=H,
    )
    assert r_retry.status_code == 200
    assert r_retry.get_json()["result"]["duplicate_prevented"] is True
    assert len(mdb["work_orders"].docs) == count_orders_before
    assert len(mdb["agent_logs"].docs) == logs_before

    # Trying to downgrade SL-OVERDUE back to Preventive inspection / 30 days keeps Corrective repair and <= 7d due_on
    r_downgrade = adm.post(
        "/api/agent/chat",
        json={
            "action": {
                "tool": "create_or_update_work_order",
                "args": {"asset_id": "SL-OVERDUE", "kind": risk.KINDS[0], "days": 30, "reason": "Relax schedule"},
            }
        },
        headers=H,
    )
    assert r_downgrade.status_code == 200
    o_after = r_downgrade.get_json()["result"]["order"]
    assert o_after["work_order_id"] == res1["order"]["work_order_id"]
    assert o_after["kind"] == risk.KINDS[2]
    assert o_after["due_on"] <= res1["order"]["due_on"]
    assert len(mdb["work_orders"].docs) == count_orders_before

    # Orders in 'review' must never be overwritten or closed by AI
    mdb["work_orders"].update_one({"work_order_id": o_after["work_order_id"]}, {"$set": {"status": "review"}})
    r_rev = adm.post(
        "/api/agent/chat",
        json={
            "action": {
                "tool": "create_or_update_work_order",
                "args": {"asset_id": "SL-OVERDUE", "kind": risk.KINDS[3], "days": 1, "reason": "Overwrite review"},
            }
        },
        headers=H,
    )
    assert r_rev.status_code == 200
    assert mdb["work_orders"].find_one({"work_order_id": o_after["work_order_id"]})["status"] == "review"


def test_schedule_inspection_intervals_policy_contradictions_and_dedup(phase3b4c_env):
    app, mdb, _, _ = phase3b4c_env
    emp, _ = _login(app, "officer", "officer123")
    sup, _ = _login(app, "superboss", "SuperAdmin!Pass123")

    # Invalid schedule parameters rejected
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "days": 0, "reason": "x"}}}, headers=H).status_code == 400
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "days": True, "reason": "x"}}}, headers=H).status_code == 400
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "days": 200, "reason": "Exceeds 120d road interval"}}}, headers=H).status_code == 400
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "due_date": "2020-01-01", "reason": "Past date"}}}, headers=H).status_code == 400
    # Recurring / High-risk SL-014 cannot be weakened into routine inspection
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "SL-014", "days": 20, "reason": "Bypass"}}}, headers=H).status_code == 400
    # Overdue asset cannot postpone beyond 7 days
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "SL-OVERDUE", "days": 30, "reason": "Push back overdue"}}}, headers=H).status_code == 400

    # Valid scheduling on RD-HEALTHY updates next_inspection_due, events, audits, and dedups retry
    r_ok = emp.post(
        "/api/agent/chat",
        json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "days": 14, "reason": "Routine surface check"}}},
        headers=H,
    )
    assert r_ok.status_code == 200
    s_res = r_ok.get_json()["result"]
    assert s_res["created"] is True
    expected_due = (datetime.now(timezone.utc).date() + timedelta(days=14)).isoformat()
    assert s_res["due_on"] == expected_due
    assert mdb["assets"].find_one({"asset_id": "RD-HEALTHY"})["next_inspection_due"].date().isoformat() == expected_due
    assert any(ev["event_type"] == "inspection" for ev in mdb["asset_events"].find({"asset_id": "RD-HEALTHY"}))
    assert any(au["action"] == "inspection_logged" for au in mdb["audit_logs"].find({"target_id": s_res["order"]["work_order_id"]}))

    # Duplicate equivalent schedule retry is idempotent (no duplicate work orders)
    wo_count = len(mdb["work_orders"].docs)
    r_dup = emp.post(
        "/api/agent/chat",
        json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "due_date": expected_due, "reason": "Routine surface check"}}},
        headers=H,
    )
    assert r_dup.status_code == 200
    assert r_dup.get_json()["result"]["duplicate_prevented"] is True
    assert len(mdb["work_orders"].docs) == wo_count

    # Postponing an already closer active inspection is rejected
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "days": 45, "reason": "Delay"}}}, headers=H).status_code == 400

    # Dynamic complaint criticality policy escalation prevents routine inspection bypass
    cit, _ = _login(app, "citizen", "citizen123")
    mdb["assets"].update_one({"asset_id": "SL-022"}, {"$set": {"criticality": 4, "exposed_location": True}})
    cit.post("/api/complaints", json={"asset_id": "SL-022", "text": "Flicker near school"}, headers=H)
    mdb["complaints"].update_one({"asset_id": "SL-022", "description": "Flicker near school"}, {"$set": {"ai_urgency": "medium"}})
    sup.patch("/api/admin/risk-policy", json={"complaint_criticality_threshold": 35}, headers=H)
    r_bypass = emp.post(
        "/api/agent/chat",
        json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "SL-022", "days": 30, "reason": "Treat as routine"}}},
        headers=H,
    )
    assert r_bypass.status_code == 400


def test_escalation_evidence_severity_preservation_and_audit(phase3b4c_env):
    app, mdb, _, _ = phase3b4c_env
    emp, _ = _login(app, "officer", "officer123")

    # Schedule routine inspection on healthy RD-HEALTHY, then confirm evidence-free escalation is refused
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "days": 14, "reason": "Quarterly check"}}}, headers=H).status_code == 200
    r_no_ev = emp.post("/api/agent/chat", json={"action": {"tool": "escalate", "args": {"asset_id": "RD-HEALTHY", "reason": "Just in case"}}}, headers=H)
    assert r_no_ev.status_code == 400

    # Raise order on high-risk recurring SL-014 and escalate with evidence
    r_wo = emp.post("/api/agent/chat", json={"action": {"tool": "create_or_update_work_order", "args": {"asset_id": "SL-014", "kind": risk.KINDS[3], "days": 2, "reason": "Repeated blackout"}}}, headers=H)
    assert r_wo.status_code == 200
    prev_prio = r_wo.get_json()["result"]["order"]["priority"]

    r_esc = emp.post(
        "/api/agent/chat",
        json={"action": {"tool": "escalate", "args": {"asset_id": "SL-014", "reason": "Junction safety hazard near school crossing"}}},
        headers=H,
    )
    assert r_esc.status_code == 200
    esc = r_esc.get_json()["result"]
    assert esc["escalated"] is True
    assert esc["priority"] == "Critical"
    rank = {"Low": 0, "Medium": 1, "High": 2, "Critical": 3}
    assert rank[esc["priority"]] >= rank[prev_prio]

    wo_doc = mdb["work_orders"].find_one({"work_order_id": esc["work_order_id"]})
    assert wo_doc["escalated"] is True
    assert wo_doc["verification"]["supervisor_approval_required"] is True
    assert wo_doc["escalated_by_actor_id"] == "USR-00002"
    assert any(ev["event_type"] == "escalation" for ev in mdb["asset_events"].find({"asset_id": "SL-014"}))
    assert any(au["action"] == "task_escalated" for au in mdb["audit_logs"].find({"target_id": esc["work_order_id"]}))

    # Idempotent escalation retry does not duplicate audits
    audits_before = len(mdb["audit_logs"].docs)
    r_esc_dup = emp.post(
        "/api/agent/chat",
        json={"action": {"tool": "escalate", "args": {"asset_id": "SL-014", "reason": "Junction safety hazard near school crossing"}}},
        headers=H,
    )
    assert r_esc_dup.status_code == 200
    assert r_esc_dup.get_json()["result"]["already_escalated"] is True
    assert len(mdb["audit_logs"].docs) == audits_before


def test_tool_orchestration_dedup_spoof_tx_rollback_and_llm_failure_preservation(phase3b4c_env, monkeypatch):
    app, mdb, mgr, _ = phase3b4c_env
    adm, _ = _login(app, "admin", "admin123")
    emp, _ = _login(app, "officer", "officer123")

    # 1. Spoofed model args or top-level spoofed fields are rejected
    assert adm.post("/api/agent/run", json={"role": "super_admin"}, headers=H).status_code == 400
    assert emp.post(
        "/api/agent/chat",
        json={"action": {"tool": "create_or_update_work_order", "args": {"asset_id": "SL-022", "kind": risk.KINDS[2], "days": 5, "reason": "x", "approved": True}}},
        headers=H,
    ).status_code == 400

    # 2. Failed transaction mid-mutation rolls back cleanly without leaving partial records
    wf = app.extensions.get("workflow_service_override")
    # Inject a one-shot failure inside Asset update during upsert_work_order_from_agent
    orig_record_snap = None
    from ward.workflow_mongo import MongoWorkflowService
    orders_before = len(mdb["work_orders"].docs)
    events_before = len(mdb["asset_events"].docs)

    def _boom_snapshot(self, *args, **kwargs):
        if getattr(self, "_inject_boom", False):
            raise RuntimeError("Simulated write failure mid-transaction")
        return orig_record_snap(self, *args, **kwargs)

    orig_record_snap = MongoWorkflowService._record_risk_snapshot
    monkeypatch.setattr(MongoWorkflowService, "_record_risk_snapshot", _boom_snapshot)
    try:
        # Run directly via service instance tied to mgr
        svc = MongoWorkflowService(mdb, tx_factory=mgr.transaction)
        svc._inject_boom = True
        with pytest.raises(RuntimeError):
            svc.upsert_work_order_from_agent(
                asset_id="RD-HEALTHY",
                kind=risk.KINDS[2],
                days=5,
                reason="Should roll back",
                actor={"user_id": "USR-00002", "name": "Ward officer", "role": "employee"},
            )
    finally:
        monkeypatch.setattr(MongoWorkflowService, "_record_risk_snapshot", orig_record_snap)

    assert len(mdb["work_orders"].docs) == orders_before
    assert len(mdb["asset_events"].docs) == events_before

    # 3. Orchestration: dedup duplicate identical calls per turn, run call_model outside tx,
    #    block out-of-scope record_triage & spoofed args, and preserve round-1 commits if round-2 LLM fails!
    monkeypatch.setenv("GEMINI_API_KEY", "offline-test-key")
    round_num = 0
    tx_at_model_call: list[int] = []
    active_tx_at_model_call: list[int] = []

    def fake_planner_model(messages, tools=None):
        nonlocal round_num
        round_num += 1
        # External LLM calls must always occur OUTSIDE active MongoDB transactions
        tx_at_model_call.append(mgr.transaction_count)
        active_tx_at_model_call.append(mgr.active_transactions)
        assert any(t["name"] == "schedule_inspection" for t in tools)
        assert not any(t["name"] == "record_triage" for t in tools)
        if round_num == 1:
            return {
                "content": [
                    # Exact duplicate calls in the same turn -> second must be deduplicated
                    {"type": "tool_use", "id": "p1", "name": "schedule_inspection", "input": {"asset_id": "RD-HEALTHY", "days": 21, "reason": "Monsoon drain road pre-check"}},
                    {"type": "tool_use", "id": "p1_dup", "name": "schedule_inspection", "input": {"asset_id": "RD-HEALTHY", "days": 21, "reason": "Monsoon drain road pre-check"}},
                    # Disallowed out-of-scope tool and spoofed role arg must be safely rejected as tool errors
                    {"type": "tool_use", "id": "p2", "name": "record_triage", "input": {"complaint_id": 1, "category": "Lighting", "urgency": "high"}},
                    {"type": "tool_use", "id": "p3", "name": "create_or_update_work_order", "input": {"asset_id": "SL-022", "kind": risk.KINDS[2], "days": 3, "reason": "Spoof attempt", "role": "super_admin"}},
                ]
            }
        # Verify deduplication & rejections were reported cleanly, then raise transient provider failure
        tool_results = messages[-1]["content"]
        assert next(r for r in tool_results if r["tool_use_id"] == "p2")["is_error"] is True
        assert next(r for r in tool_results if r["tool_use_id"] == "p3")["is_error"] is True
        raise requests.Timeout("Simulated LLM timeout after round 1 commit")

    monkeypatch.setattr(agent, "call_model", fake_planner_model)
    tx_before_run = mgr.transaction_count
    r_plan = adm.post("/api/agent/run", json={}, headers=H)
    assert r_plan.status_code == 200
    plan_out = r_plan.get_json()
    assert plan_out["fallback_used"] is True
    assert "did not respond" in plan_out["summary"]
    # Verify transaction boundaries: model_caller always ran outside active txs, while deterministic cycle + round 1 committed via txs
    assert active_tx_at_model_call == [0, 0]
    assert tx_at_model_call[0] > tx_before_run
    assert tx_at_model_call[1] > tx_at_model_call[0]
    assert mgr.active_transactions == 0
    # Round-1 valid committed schedule for RD-HEALTHY MUST NOT be rolled back when round-2 LLM failed!
    rd_sched = mdb["work_orders"].find_one({"asset_id": "RD-HEALTHY", "is_active_standard_order": True})
    assert rd_sched is not None
    assert rd_sched["due_date"].date().isoformat() == (datetime.now(timezone.utc).date() + timedelta(days=21)).isoformat()
    # Deduplicated: only one inspection event & one action entry recorded for p1 + p1_dup
    assert sum(1 for a in plan_out["actions"] if "RD-HEALTHY" in a) == 1
    assert any("AI unavailable, rules kept: Timeout" in log["message"] for log in mdb["agent_logs"].docs)


def test_deterministic_cycle_priority_preservation_and_upgrade(phase3b4c_env):
    app, mdb, mgr, _ = phase3b4c_env
    adm, _ = _login(app, "admin", "admin123")
    from ward.workflow_mongo import MongoWorkflowService

    now = datetime.now(timezone.utc)
    today_dt = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)

    # 1. Seed existing Critical order on overdue Low-band SL-OVERDUE, plus High & Medium orders that must not downgrade,
    #    and a Low order on a newly deteriorated Critical asset that MUST upgrade to Critical.
    def _seed_order(oid: int, aid: str, prio: str, kind: str, wo_type: str, status: str = "queued", escalated: bool = False):
        mdb["work_orders"].insert_one({
            "work_order_id": f"WO-{oid:05d}",
            "legacy_order_id": oid,
            "asset_id": aid,
            "area_id": "AREA-WARD-DEMO",
            "work_order_type": wo_type,
            "legacy_kind": kind,
            "is_active_standard_order": True,
            "source": "scheduler",
            "legacy_source": "rules",
            "source_complaint_ids": [],
            "priority": prio,
            "risk_score_at_creation": 10,
            "risk_band_at_creation": prio,
            "reason": "Seeded order",
            "safety_hazard": False,
            "escalated": escalated,
            "is_overdue": False,
            "status": status,
            "assignee_id": None,
            "supervisor_id": "USR-00002",
            "legacy_team_name": None,
            "assignment_override": None,
            "progress_updates": [],
            "completion_evidence": None,
            "verification": {"supervisor_approval_required": True},
            "rejection_history": [],
            "created_at": now,
            "due_date": today_dt + timedelta(days=5),
            "resolved_at": None,
        })

    # Make RD-HEALTHY deteriorated (condition_rating=5 worst, overdue -> corrective kind upgrade triggers _upsert_internal_order)
    mdb["assets"].update_one({"asset_id": "RD-HEALTHY"}, {"$set": {"condition_rating": 5}})
    _seed_order(91, "RD-HEALTHY", "Critical", risk.KINDS[0], "preventive_maintenance", escalated=True)

    # Asset with High priority while band is Medium must stay High
    mdb["assets"].insert_one({
        "asset_id": "RD-HIGH",
        "asset_type": "road",
        "poc_deep_focus": False,
        "asset_name": "High Prio Road",
        "location_name": "East",
        "ward": "Ward Demo",
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [77.63, 12.97]},
        "coordinate_provenance": "synthetic_grid",
        "installed_on": now - timedelta(days=400),
        "replaced_on": None,
        "expected_life_years": 8,
        "criticality": 4,
        "exposed_location": False,
        "location_risk_factor": 0.0,
        "status": "active",
        "condition_rating": 4,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "last_inspected_at": now - timedelta(days=10),
        "next_inspection_due": now + timedelta(days=110),
        "latest_risk": {"score": 30, "band": "Medium", "recurring_failure": False, "criticality_floor_applied": False, "calculated_at": now, "explanation": "M"},
        "open_make_safe_count": 0,
        "created_at": now,
        "updated_at": now,
    })
    _seed_order(92, "RD-HIGH", "High", risk.KINDS[0], "preventive_maintenance", escalated=True)

    # Asset with Medium priority while band is Low must stay Medium
    _seed_order(93, "SL-OVERDUE", "Medium", risk.KINDS[0], "preventive_maintenance")

    # Asset with Low priority whose risk reaches Critical (recurring via 3 failures) must upgrade to Critical
    mdb["assets"].insert_one({
        "asset_id": "SL-UPGRADE",
        "asset_type": "streetlight",
        "poc_deep_focus": True,
        "asset_name": "Upgrade Lamp",
        "location_name": "South",
        "ward": "Ward Demo",
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [77.64, 12.97]},
        "coordinate_provenance": "synthetic_grid",
        "installed_on": now - timedelta(days=3650),
        "replaced_on": None,
        "expected_life_years": 10,
        "criticality": 5,
        "exposed_location": True,
        "location_risk_factor": 1.0,
        "status": "active",
        "condition_rating": 5,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "last_inspected_at": now - timedelta(days=100),
        "next_inspection_due": now - timedelta(days=10),
        "latest_risk": {"score": 10, "band": "Low", "recurring_failure": False, "criticality_floor_applied": False, "calculated_at": now, "explanation": "L"},
        "open_make_safe_count": 0,
        "created_at": now,
        "updated_at": now,
    })
    for idx in range(3):
        mdb["maintenance_history"].insert_one({
            "maintenance_id": f"MNT-UPG-{idx}",
            "failure_id": f"FAIL-UPG-{idx}",
            "asset_id": "SL-UPGRADE",
            "area_id": "AREA-WARD-DEMO",
            "record_type": "confirmed_failure",
            "work_order_id": None,
            "occurred_at": now - timedelta(days=10 + idx),
            "safety_hazard": False,
            "failure_status": "open",
            "counts_toward_recurrence": True,
            "summary": "Failure",
        })
    _seed_order(94, "SL-UPGRADE", "Low", risk.KINDS[2], "repair")

    # Existing review order must remain untouched
    mdb["assets"].insert_one({
        "asset_id": "RD-REV",
        "asset_type": "road",
        "poc_deep_focus": False,
        "asset_name": "Review Road",
        "location_name": "West",
        "ward": "Ward Demo",
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [77.65, 12.97]},
        "coordinate_provenance": "synthetic_grid",
        "installed_on": now - timedelta(days=300),
        "replaced_on": None,
        "expected_life_years": 8,
        "criticality": 5,
        "exposed_location": True,
        "location_risk_factor": 1.0,
        "status": "active",
        "condition_rating": 5,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "last_inspected_at": now - timedelta(days=10),
        "next_inspection_due": now + timedelta(days=110),
        "latest_risk": {"score": 50, "band": "High", "recurring_failure": False, "criticality_floor_applied": False, "calculated_at": now, "explanation": "H"},
        "open_make_safe_count": 0,
        "created_at": now,
        "updated_at": now,
    })
    _seed_order(95, "RD-REV", "Medium", risk.KINDS[0], "preventive_maintenance", status="review")

    svc = MongoWorkflowService(mdb, tx_factory=mgr.transaction)
    res = svc.run_deterministic_planning_cycle(
        actor={"user_id": "USR-00003", "name": "Admin", "role": "admin"},
        source="rules",
    )
    assert res is not None

    assert mdb["work_orders"].find_one({"legacy_order_id": 91})["priority"] == "Critical"
    assert mdb["work_orders"].find_one({"legacy_order_id": 91})["legacy_kind"] == risk.KINDS[2]
    assert mdb["work_orders"].find_one({"legacy_order_id": 92})["priority"] == "High"
    assert mdb["work_orders"].find_one({"legacy_order_id": 93})["priority"] == "Medium"
    assert mdb["work_orders"].find_one({"legacy_order_id": 94})["priority"] == "Critical"
    rev_wo = mdb["work_orders"].find_one({"legacy_order_id": 95})
    assert rev_wo["status"] == "review" and rev_wo["legacy_kind"] == risk.KINDS[0] and rev_wo["priority"] == "Medium"


def test_schedule_inspection_overdue_and_postponement_safeguards(phase3b4c_env):
    app, mdb, _, _ = phase3b4c_env
    emp, _ = _login(app, "officer", "officer123")
    now = datetime.now(timezone.utc)

    # 1. Overdue risk.due_date() with missing next_inspection_due -> days > 7 rejected, <= 7 accepted & restores next_inspection_due
    mdb["assets"].update_one(
        {"asset_id": "SL-OVERDUE"},
        {"$set": {"last_inspected_at": now - timedelta(days=120)}},
    )
    next(d for d in mdb["assets"].docs if d["asset_id"] == "SL-OVERDUE").pop("next_inspection_due", None)
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "SL-OVERDUE", "days": 14, "reason": "Late"}}}, headers=H).status_code == 400
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "SL-OVERDUE", "days": 5, "reason": "Within 7d"}}}, headers=H).status_code == 200

    # 2. Overdue risk.due_date() even when next_inspection_due is set in the future -> days > 7 rejected
    mdb["assets"].update_one(
        {"asset_id": "SL-022"},
        {"$set": {"next_inspection_due": now + timedelta(days=30), "last_inspected_at": now - timedelta(days=120)}},
    )
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "SL-022", "days": 14, "reason": "Bypass due_date"}}}, headers=H).status_code == 400

    # 3. Existing earlier next_inspection_due (+10d) with NO open work order cannot be postponed (+20d rejected, +6d accepted)
    mdb["assets"].update_one(
        {"asset_id": "RD-HEALTHY"},
        {"$set": {"next_inspection_due": now + timedelta(days=10), "last_inspected_at": now - timedelta(days=10)}},
    )
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "days": 20, "reason": "Postpone"}}}, headers=H).status_code == 400
    r_tight = emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "days": 6, "reason": "Earlier"}}}, headers=H)
    assert r_tight.status_code == 200 and r_tight.get_json()["result"]["created"] is True

    # 4. Existing earlier active preventive order (+6d) cannot be postponed (+12d rejected)
    assert emp.post("/api/agent/chat", json={"action": {"tool": "schedule_inspection", "args": {"asset_id": "RD-HEALTHY", "days": 12, "reason": "Postpone order"}}}, headers=H).status_code == 400


def test_malformed_model_responses_trip_circuit_and_fallback_safely(phase3b4c_env, monkeypatch):
    app, mdb, _, _ = phase3b4c_env
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")
    monkeypatch.setenv("GEMINI_API_KEY", "offline-secret-key")

    # 1. chat_for_user handles None, list, and non-list content safely without leaking prompt/secrets
    for bad_reply in (None, ["unexpected"], {"content": "not-a-list"}):
        app.extensions["agent_provider_circuit"].reset()
        monkeypatch.setattr(agent, "call_model", lambda *_a, _ret=bad_reply, **_k: _ret)
        logs_before = len(mdb["agent_logs"].docs)
        res = emp.post("/api/agent/chat", json={"message": "Status of SL-014?"}, headers=H)
        assert res.status_code == 200
        body = res.get_json()
        assert body["actions"] == []
        assert "AI service unavailable" in body["reply"]
        new_log = mdb["agent_logs"].docs[logs_before:]
        assert len(new_log) == 1 and new_log[0]["message"] == "AI chat fallback: MalformedModelResponse"
        assert "offline-secret-key" not in new_log[0]["message"]

    # 2. plan_all_for_user preserves round-1 committed work orders if round-2 returns malformed non-mapping response
    app.extensions["agent_provider_circuit"].reset()
    turn = 0

    def _malformed_on_round2(messages, tools=None):
        nonlocal turn
        turn += 1
        if turn == 1:
            return {
                "content": [
                    {"type": "tool_use", "id": "m1", "name": "schedule_inspection", "input": {"asset_id": "RD-HEALTHY", "days": 15, "reason": "Pre-monsoon check"}}
                ]
            }
        return ["malformed", "list"]

    monkeypatch.setattr(agent, "call_model", _malformed_on_round2)
    r_plan = adm.post("/api/agent/run", json={}, headers=H)
    assert r_plan.status_code == 200
    p_json = r_plan.get_json()
    assert p_json["fallback_used"] is True
    assert "did not respond" in p_json["summary"]
    assert mdb["work_orders"].find_one({"asset_id": "RD-HEALTHY", "is_active_standard_order": True}) is not None
    assert any("AI unavailable, rules kept: MalformedModelResponse" in d["message"] for d in mdb["agent_logs"].docs)

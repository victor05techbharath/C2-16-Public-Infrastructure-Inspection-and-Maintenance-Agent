"""Regression tests for Visakhapatnam staging compatibility, string work-order IDs, AI runtime, and security hardening."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io

from PIL import Image
import pytest
from werkzeug.security import generate_password_hash

from tests.test_phase3b1_mongo import FakeMongoManager, H, StrictInMemoryDatabase, _login
from tests.test_phase3b2_mongo import FakeGridFSBucket
from ward import agent, mongo, risk
from ward.agent_mongo import MongoAgentCoordinator
from ward.app import close_app_storage, create_app
from ward.repositories import UserRepo


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), (30, 144, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _seed_visakhapatnam_db(db: StrictInMemoryDatabase) -> None:
    now = datetime.now(timezone.utc)
    today_dt = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)

    db["areas"].insert_one({
        "area_id": "AREA-WARD-13",
        "ward_code": "Ward 13",
        "name": "MVP Colony Sector 2",
        "center": {"type": "Point", "coordinates": [83.33, 17.74]},
        "dispatch_radius_meters": 3500,
        "supervisor_ids": ["USR-0002"],
        "technician_ids": ["USR-0033"],
        "active": True,
        "updated_at": now,
    })

    # POLICY-DEFAULT WITHOUT legacy_teams (matches live Visakhapatnam staging schema)
    db["risk_policies"].insert_one({
        "policy_id": "POLICY-DEFAULT",
        "version": 1,
        "complaint_criticality_threshold": 60,
        "weights": dict(risk.WEIGHTS),
        "bands": {"critical": 75, "high": 50, "medium": 25},
        "inspection_intervals_days": {"Street Light": 120},
        "criticality_floor_types": ["Street Light", "Bridge"],
        "updated_by": "SYSTEM",
        "updated_at": now,
    })

    users = [
        ("USR-0001", "admin", "Admin User", "admin", "admin1234", "active", [], 0),
        ("USR-0002", "officer", "Ward Officer", "employee", "officer123", "active", [], 0),
        ("USR-0003", "citizen", "Citizen User", "citizen", "citizen123", "active", [], 0),
        # Synthetic disabled technician imported from Visakhapatnam CSV (no legacy_team_name)
        ("USR-0033", "staging_usr-0033", "Synthetic Tech", "technician", "disabled", "disabled", ["electrical", "lighting"], 3),
        # Active Visakhapatnam-style technician provisioned without legacy_team_name
        ("USR-0038", "tech_vizag", "Active Vizag Tech", "technician", "tech12345", "active", ["electrical"], 4),
        # Second active technician in another trade
        ("USR-0039", "tech_roads", "Active Roads Tech", "technician", "tech12345", "active", ["roads"], 4),
    ]
    for uid, uname, fname, role, pw, status, skills, cap in users:
        db["users"].insert_one({
            "user_id": uid,
            "legacy_user_id": None,
            "username": uname,
            "full_name": fname,
            "password_hash": generate_password_hash(pw) if status == "active" else "!disabled",
            "role": role,
            "source_role": role,
            "status": status,
            "supervisor_id": "USR-0002" if role == "technician" else None,
            "assigned_area_ids": ["AREA-WARD-13"],
            "skills": skills,
            "availability_status": "available",
            "workload_capacity": cap,
            "active_order_count": 0,
            "legacy_team_name": None,
            "created_by": "SEED",
            "created_at": now,
            "updated_at": now,
        })

    db["assets"].insert_one({
        "asset_id": "PE-0111",
        "asset_type": "streetlight",
        "poc_deep_focus": True,
        "asset_name": "MVP Double Road Lamp 111",
        "location_name": "MVP Colony Sector 2",
        "ward": "Ward 13",
        "area_id": "AREA-WARD-13",
        "location": {"type": "Point", "coordinates": [83.331, 17.741]},
        "coordinate_provenance": "gps",
        "installed_on": today_dt - timedelta(days=400),
        "replaced_on": None,
        "expected_life_years": 10,
        "criticality": 4,
        "exposed_location": True,
        "location_risk_factor": 1.0,
        "status": "active",
        "condition_rating": 4,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "last_inspected_at": today_dt - timedelta(days=150),
        "next_inspection_due": today_dt - timedelta(days=10),
        "open_make_safe_count": 0,
        "latest_risk": {
            "score": 65,
            "band": "High",
            "recurring_failure": False,
            "criticality_floor_applied": False,
            "calculated_at": now,
            "explanation": "High risk (65/100)",
        },
        "active_standard_order": {
            "work_order_id": "WO-00001",
            "legacy_order_id": None,
            "work_order_type": "repair",
            "status": "in_progress",
            "due_date": today_dt + timedelta(days=3),
            "escalated": False,
        },
        "created_at": now,
        "updated_at": now,
    })

    # Visakhapatnam string work order with legacy_order_id=None and legacy_team_name=None
    db["work_orders"].insert_one({
        "work_order_id": "WO-00001",
        "legacy_order_id": None,
        "asset_id": "PE-0111",
        "area_id": "AREA-WARD-13",
        "work_order_type": "repair",
        "is_active_standard_order": True,
        "status": "in_progress",
        "priority": "High",
        "risk_score_at_creation": 65,
        "risk_band_at_creation": "High",
        "due_date": today_dt + timedelta(days=3),
        "is_overdue": False,
        "escalated": False,
        "safety_hazard": False,
        "source": "scheduler",
        "source_complaint_ids": [],
        "reason": "Broken LED driver unit",
        "assignee_id": "USR-0038",
        "supervisor_id": "USR-0002",
        "legacy_team_name": None,
        "progress_updates": [],
        "verification": {"supervisor_approval_required": False},
        "rejection_history": [],
        "created_at": now,
    })

    db["work_orders"].insert_one({
        "work_order_id": "WO-00002",
        "legacy_order_id": None,
        "asset_id": "PE-0111",
        "area_id": "AREA-WARD-13",
        "work_order_type": "preventive_maintenance",
        "is_active_standard_order": False,
        "status": "queued",
        "priority": "Medium",
        "risk_score_at_creation": 45,
        "risk_band_at_creation": "Medium",
        "due_date": today_dt + timedelta(days=5),
        "is_overdue": False,
        "escalated": False,
        "safety_hazard": False,
        "source": "scheduler",
        "source_complaint_ids": [],
        "reason": "Routine pole inspection",
        "assignee_id": None,
        "supervisor_id": "USR-0002",
        "legacy_team_name": None,
        "progress_updates": [],
        "verification": {"supervisor_approval_required": False},
        "rejection_history": [],
        "created_at": now,
    })


@pytest.fixture()
def vizag_env(tmp_path):
    db = StrictInMemoryDatabase()
    _seed_visakhapatnam_db(db)
    mgr = FakeMongoManager(db)
    bucket = FakeGridFSBucket()
    app = create_app(
        data_dir=tmp_path,
        ai_in_background=False,
        storage_backend="mongodb",
        enable_scheduler=False,
        mongo_manager=mgr,
        verify_mongo_on_startup=False,
        gridfs_bucket_factory=lambda _db: bucket,
    )
    yield app, db, bucket
    close_app_storage(app)


def test_visakhapatnam_string_work_order_ids_and_skill_teams_end_to_end(vizag_env):
    app, db, _ = vizag_env
    adm, _ = _login(app, "admin", "admin1234")
    emp, _ = _login(app, "officer", "officer123")
    cit, _ = _login(app, "citizen", "citizen123")
    tech, _ = _login(app, "tech_vizag", "tech12345")
    roads_tech, _ = _login(app, "tech_roads", "tech12345")

    # Disabled synthetic technician must never log in
    assert app.test_client().post("/api/login", json={"username": "staging_usr-0033", "password": "disabled"}, headers=H).status_code == 401

    # Skill-derived teams populate /api/work-order-teams without legacy_teams
    teams = adm.get("/api/work-order-teams").get_json()
    assert any(t["name"] == "Electrical Team" and t["skill"] == "Electrical" for t in teams)

    # Admin provisioning via POST /api/users resolves skill teams cleanly without legacy_teams
    created_res = adm.post(
        "/api/users",
        json={"username": "new_elec", "name": "New Elec", "password": "password123", "role": "technician", "team": "Electrical Team"},
        headers=H,
    )
    assert created_res.status_code == 201
    new_doc = db["users"].find_one({"username": "new_elec"})
    assert new_doc["skills"] == ["electrical"] and new_doc["status"] == "active"

    # Technician sees string WO-00001 via assignee_id even with legacy_team_name=None
    tech_orders = tech.get("/api/orders").get_json()
    assert any(o["id"] == "WO-00001" and o["work_order_id"] == "WO-00001" and o["team"] == "Electrical Team" for o in tech_orders)

    # Admin assigns queued WO-00002 to Electrical Team; synthetic disabled user USR-0033 is skipped
    assert adm.post("/api/orders/WO-00002/assign", json={"team": "Roads Team"}, headers=H).status_code == 400
    assign_res = adm.post("/api/orders/WO-00002/assign", json={"team": "Electrical Team"}, headers=H)
    assert assign_res.status_code == 200
    wo2 = db["work_orders"].find_one({"work_order_id": "WO-00002"})
    assert wo2["status"] == "assigned" and wo2["assignee_id"] != "USR-0033"

    # Wrong technician cannot submit WO-00001; assigned technician CAN submit in-progress WO-00001
    assert roads_tech.post(
        "/api/orders/WO-00001/submit",
        data={"note": "Tried wrong tech", "photo": (io.BytesIO(_png_bytes()), "p.png")},
        headers=H,
    ).status_code == 400
    assert tech.post(
        "/api/orders/WO-00001/submit",
        data={"note": "Replaced LED driver", "photo": (io.BytesIO(_png_bytes()), "p.png")},
        headers=H,
    ).status_code == 200

    # Check-photo keeps RBAC and returns 503 (never 404) on string WO-00001
    assert cit.post("/api/orders/WO-00001/check-photo", json={}, headers=H).status_code == 403
    assert emp.post("/api/orders/WO-00001/check-photo", json={}, headers=H).status_code == 503

    # Verify reject returns WO-00001 to 'assigned' (via assignee_id), then re-submit & approve closes cleanly
    rej = emp.post("/api/orders/WO-00001/verify", json={"approved": False, "comment": "Retake photo"}, headers=H)
    assert rej.status_code == 200
    assert db["work_orders"].find_one({"work_order_id": "WO-00001"})["status"] == "assigned"

    assert tech.post(
        "/api/orders/WO-00001/submit",
        data={"note": "Clear daylight photo", "photo": (io.BytesIO(_png_bytes()), "p2.png")},
        headers=H,
    ).status_code == 200
    app_res = emp.post("/api/orders/WO-00001/verify", json={"approved": True, "comment": "Verified"}, headers=H)
    assert app_res.status_code == 200
    assert db["work_orders"].find_one({"work_order_id": "WO-00001"})["status"] == "closed"


def test_chatbot_structured_actions_and_rbac_with_string_order_ids(vizag_env):
    app, db, _ = vizag_env
    adm, _ = _login(app, "admin", "admin1234")
    emp, _ = _login(app, "officer", "officer123")
    cit, _ = _login(app, "citizen", "citizen123")
    tech, _ = _login(app, "tech_vizag", "tech12345")

    # Citizen cannot assign or complete orders via chatbot
    assert cit.post("/api/agent/chat", json={"action": {"tool": "assign_team", "args": {"order_id": "WO-00002", "team": "Electrical Team"}}}, headers=H).status_code == 400
    assert cit.post("/api/agent/chat", json={"action": {"tool": "list_ward_assets", "args": {}}}, headers=H).status_code == 200

    # Admin assigns queued WO-00002 via chatbot structured action and agent coordinator using string ID
    res_assign = adm.post("/api/agent/chat", json={"action": {"tool": "assign_team", "args": {"order_id": "WO-00002", "team": "Electrical Team"}}}, headers=H)
    assert res_assign.status_code == 200
    assert "WO-00002" in res_assign.get_json()["reply"]
    assert "WO-WO-" not in res_assign.get_json()["reply"]

    # Technician lists and completes WO-00001 via chatbot structured action
    assert tech.post("/api/agent/chat", json={"action": {"tool": "list_my_work_orders", "args": {}}}, headers=H).status_code == 200
    res_comp = tech.post(
        "/api/agent/chat",
        data={
            "action": '{"tool":"complete_work_order","args":{"order_id":"WO-00001","note":"Done in chat"}}',
            "photo": (io.BytesIO(_png_bytes()), "chat.png"),
        },
        headers=H,
    )
    assert res_comp.status_code == 200
    assert "WO-00001" in res_comp.get_json()["reply"]

    # Employee verifies WO-00001 via chatbot structured action
    res_ver = emp.post("/api/agent/chat", json={"action": {"tool": "verify_work_order", "args": {"order_id": "WO-00001", "approved": True}}}, headers=H)
    assert res_ver.status_code == 200
    assert db["work_orders"].find_one({"work_order_id": "WO-00001"})["status"] == "closed"

    # Coordinator assign_team accepts string order_id directly
    coord = MongoAgentCoordinator(db)
    out = coord._execute_planning_tool(
        tool="assign_team",
        args={"order_id": "WO-00002", "team": "Electrical Team"},
        actor={"user_id": "USR-0001", "name": "Admin", "role": "admin"},
        ai_actions=[],
    )
    assert out["work_order_id"] == "WO-00002"


def test_security_sanitized_test_mongo_reset_demo_guard_and_health(tmp_path, monkeypatch):
    # 1. SQLite staging blocks reset-demo and handles invalid string order_id safely
    monkeypatch.setenv("WARD_ENV", "staging")
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("SECRET_KEY", "test-staging-secret-key-0123456789abcdef")
    app = create_app(data_dir=tmp_path, storage_backend="sqlite", ai_in_background=False)
    try:
        from seed import seed as seed_sqlite
        from ward import db as sqlite_db

        con = sqlite_db.connect(app.config["DB"])
        seed_sqlite(con)
        con.execute(
            "INSERT INTO users(username,name,password_hash,role,team) VALUES(?,?,?,?,?)",
            ("superadmin", "Super Admin", generate_password_hash("superadmin123"), "super_admin", None),
        )
        con.commit()
        con.close()

        sup, _ = _login(app, "superadmin", "superadmin123")
        tech, _ = _login(app, "electric", "tech12345")
        assert sup.post("/api/settings/reset-demo", json={}, headers=H).status_code == 400
        assert tech.post("/api/orders/WO-00001/submit", data={"note": "bad", "photo": (io.BytesIO(_png_bytes()), "p.png")}, headers=H).status_code == 400

        # 2. Sanitized test-mongo never leaks URI/hostname/exception strings
        monkeypatch.setenv("MONGO_URI", "mongodb+srv://secret_user:secret_pass@secret-cluster.example.mongodb.net/c2_16_wardsense_staging")
        monkeypatch.setattr(mongo, "create_client", lambda _cfg: (_ for _ in ()).throw(RuntimeError("secret_pass@secret-cluster.example.mongodb.net auth failed")))
        tm = sup.post("/api/settings/test-mongo", json={}, headers=H)
        assert tm.status_code == 200
        body = tm.get_json()
        assert body["ok"] is False
        assert "secret_pass" not in body["error"] and "secret-cluster" not in body["error"]

        # 3. Health probes + HttpOnly cookie remain intact
        assert sup.get("/api/health/live").status_code == 200
        assert sup.get("/api/health/ready").status_code == 200
        assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    finally:
        close_app_storage(app)


def test_ai_with_ai_runtime_and_openrouter_fallback(monkeypatch):
    agent.reset_provider_state()
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with agent.with_ai_runtime(model="gemini-3-flash-preview", sim_mode="429"):
        with pytest.raises(agent.AIQuotaError):
            agent.call_model([{"role": "user", "content": "hi"}])

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-or-key")
    monkeypatch.setattr(
        agent,
        "_call_openrouter",
        lambda msgs, tools=None: {"content": [{"type": "text", "text": "Fallback OK"}], "_provider": "openrouter", "_model": "fallback", "_attempts": 1},
    )
    with agent.with_ai_runtime(model="gemini-3-flash-preview", sim_mode="429"):
        out = agent.call_model([{"role": "user", "content": "hi"}])
    assert out["content"][0]["text"] == "Fallback OK"
    agent.reset_provider_state()

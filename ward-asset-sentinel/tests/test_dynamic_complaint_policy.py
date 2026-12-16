"""Comprehensive tests for Dynamic Complaint Criticality & Super Admin Backend (SQLite + MongoDB)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import sqlite3

from pymongo.errors import OperationFailure
import pytest

from seed import seed
from tests.test_phase3b1_mongo import FakeMongoManager, H, StrictInMemoryDatabase, _login as mongo_login, _seed_migrated_baseline
from tests.test_phase3b2_mongo import FakeGridFSBucket, _seed_phase3b2_extras
from ward import db as sqlite_db, mongo, policy, risk
from ward.app import close_app_storage, create_app
from ward.provision import provision_super_admin_mongo, provision_super_admin_sqlite


def _login_sqlite(app, username: str, password: str):
    c = app.test_client()
    r = c.post("/api/login", json={"username": username, "password": password}, headers=H)
    return c, r


@pytest.fixture
def sqlite_policy_env(tmp_path, monkeypatch):
    for var in ("MONGO_URI", "MONGO_DB_NAME", "MONGO_TEST_URI", "MONGO_TEST_DB_NAME", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    app = create_app(tmp_path, ai_in_background=False, storage_backend="sqlite", enable_scheduler="0")
    con = sqlite_db.connect(app.config["DB"])
    seed(con)
    con.commit()
    con.close()
    sup = provision_super_admin_sqlite(
        app.config["DB"],
        username="superboss",
        name="Super Admin Boss",
        password="SuperAdmin!Pass123",
    )
    yield app, tmp_path, sup
    close_app_storage(app)


@pytest.fixture
def mongo_policy_env(tmp_path, monkeypatch):
    for var in ("MONGO_URI", "MONGO_DB_NAME", "MONGO_TEST_URI", "MONGO_TEST_DB_NAME", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    mdb = StrictInMemoryDatabase()
    bucket = FakeGridFSBucket()
    _seed_migrated_baseline(mdb)
    _seed_phase3b2_extras(mdb, bucket)
    sup = provision_super_admin_mongo(
        mdb,
        username="superboss",
        name="Super Admin Boss",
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
    yield app, mdb, mgr, tmp_path, sup
    close_app_storage(app)


# ---------------------------------------------------------------------------
# 1. Pure Deterministic Complaint Criticality Engine Tests
# ---------------------------------------------------------------------------


def test_deterministic_complaint_scoring_and_unchanged_baseline_parity():
    today = date(2026, 12, 15)
    asset = {
        "asset_id": "SL-100",
        "type": "Streetlight",
        "condition": 4,
        "criticality": 4,
        "exposed": 1,
        "installed_on": "2020-01-01",
        "last_inspected": "2026-12-01",
    }
    # Baseline routine complaint without urgency/hazard: crit(16) + exposed(5) = 21 (< default 60)
    routine = {"id": 1, "created_on": "2026-12-10"}
    eval_default = risk.score_complaint(routine, asset)
    assert eval_default["score"] == 21
    assert eval_default["threshold"] == 60
    assert eval_default["is_critical"] is False

    # Same inputs with lowered threshold (20) turns routine complaint critical -> boosts asset complaint contribution
    eval_low_cutoff = risk.score_complaint(routine, asset, threshold=20)
    assert eval_low_cutoff["is_critical"] is True

    # Verify default policy matches legacy bare-date baseline identically
    r_dates = risk.score(asset, [], [date(2026, 12, 10)], today)
    r_routine_default = risk.score(asset, [], [routine], today)
    assert r_dates["score"] == r_routine_default["score"]
    assert r_routine_default["critical_complaints"] == 0

    # With ai_urgency='medium' -> 21 + 20 = 41
    med_comp = {"id": 2, "created_on": "2026-12-10", "ai_urgency": "medium"}
    assert risk.score_complaint(med_comp, asset)["score"] == 41

    r_high_cutoff = risk.score(asset, [], [med_comp], today, complaint_criticality_threshold=60)
    r_low_cutoff = risk.score(asset, [], [med_comp], today, complaint_criticality_threshold=40)
    f_comp_high = next(f for f in r_high_cutoff["factors"] if f["key"] == "citizen_complaints")
    f_comp_low = next(f for f in r_low_cutoff["factors"] if f["key"] == "citizen_complaints")
    assert f_comp_high["contribution"] == 5.0
    assert f_comp_low["contribution"] == 10.0
    assert r_low_cutoff["critical_complaints"] == 1
    assert r_low_cutoff["score"] > r_high_cutoff["score"]

    # Hard ceiling check: even 3 critical complaints cap citizen_complaints at 15.0 / 100
    many_critical = [{"id": idx, "created_on": "2026-12-10", "safety_hazard": True, "ai_urgency": "high"} for idx in range(4)]
    r_capped = risk.score(asset, [], many_critical, today, complaint_criticality_threshold=20)
    f_comp_cap = next(f for f in r_capped["factors"] if f["key"] == "citizen_complaints")
    assert f_comp_cap["contribution"] == 15.0
    assert f_comp_cap["normalized"] == 1.0
    assert sum(f["weight"] for f in r_capped["factors"]) == 100


# ---------------------------------------------------------------------------
# 2. Super Admin Provisioning, Registration Guard & SQLite Upgrade
# ---------------------------------------------------------------------------


def test_sqlite_legacy_schema_upgrades_cleanly_for_super_admin(tmp_path):
    legacy_db = tmp_path / "legacy.db"
    con = sqlite3.connect(legacy_db)
    con.executescript(
        """
        CREATE TABLE teams(name TEXT PRIMARY KEY, skill TEXT NOT NULL, capacity INTEGER NOT NULL);
        CREATE TABLE users(
          id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT NOT NULL, password_hash TEXT NOT NULL,
          role TEXT NOT NULL CHECK(role IN ('public','employee','technician','admin')), team TEXT REFERENCES teams(name));
        INSERT INTO users(username, name, password_hash, role, team) VALUES('admin', 'Old Admin', 'h', 'admin', NULL);
        """
    )
    con.commit()
    con.close()

    with pytest.raises(Exception):
        provision_super_admin_sqlite(legacy_db, username="short", name="Short", password="short")

    res = provision_super_admin_sqlite(
        legacy_db,
        username="super2",
        name="Super Two",
        password="VeryStrong!Password12",
    )
    assert res["role"] == "super_admin"

    con2 = sqlite_db.connect(str(legacy_db))
    rows = {r["username"]: r["role"] for r in con2.execute("SELECT username, role FROM users")}
    assert rows["admin"] == "admin"
    assert rows["super2"] == "super_admin"
    assert con2.execute("SELECT complaint_criticality_threshold FROM risk_policies WHERE policy_id='POLICY-DEFAULT'").fetchone()[0] == 60
    con2.close()


# ---------------------------------------------------------------------------
# 3. RBAC, Registration & Privilege Escalation Guards (SQLite & MongoDB)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend", ["sqlite", "mongodb"])
def test_super_admin_rbac_and_privilege_escalation_blocked(backend, sqlite_policy_env, mongo_policy_env):
    if backend == "sqlite":
        app, _, _ = sqlite_policy_env
        login_fn = _login_sqlite
    else:
        app, _, _, _, _ = mongo_policy_env
        login_fn = mongo_login

    anon = app.test_client()
    cit, _ = login_fn(app, "citizen", "citizen123")
    tech, _ = login_fn(app, "electric", "tech12345")
    emp, _ = login_fn(app, "officer", "officer123")
    adm, _ = login_fn(app, "admin", "admin123")
    sup, r_sup = login_fn(app, "superboss", "SuperAdmin!Pass123")
    assert r_sup.status_code == 200
    assert r_sup.get_json()["user"]["role"] == "super_admin"

    # Unauthenticated -> 401; citizen, technician, officer, and ordinary admin -> 403
    for path in ("/api/admin/risk-policy", "/api/admin/risk-policy/audit"):
        assert anon.get(path).status_code == 401
        for forbidden_client in (cit, tech, emp, adm):
            assert forbidden_client.get(path).status_code == 403

    assert anon.patch("/api/admin/risk-policy", json={"complaint_criticality_threshold": 50}, headers=H).status_code == 401
    for forbidden_client in (cit, tech, emp, adm):
        res = forbidden_client.patch("/api/admin/risk-policy", json={"complaint_criticality_threshold": 50}, headers=H)
        assert res.status_code == 403

    # Super Admin has access -> 200
    assert sup.get("/api/admin/risk-policy").status_code == 200
    assert sup.get("/api/admin/risk-policy/audit").status_code == 200

    # Ordinary admin cannot create/promote super_admin via /api/users -> 403
    r_esc = adm.post(
        "/api/users",
        json={"username": "forgedsuper", "name": "Forged", "password": "Password1234", "role": "super_admin"},
        headers=H,
    )
    assert r_esc.status_code == 403

    # Super Admin can create a peer super_admin via /api/users -> 201
    r_ok_sup = sup.post(
        "/api/users",
        json={"username": "peersuper", "name": "Peer Super", "password": "Password1234", "role": "super_admin"},
        headers=H,
    )
    assert r_ok_sup.status_code == 201

    # Public registration ignores forged role -> always public/citizen
    reg_client = app.test_client()
    r_reg = reg_client.post(
        "/api/register",
        json={"username": "sneakypub", "name": "Sneaky", "password": "Password1234", "role": "super_admin"},
        headers=H,
    )
    assert r_reg.status_code == 200
    assert r_reg.get_json()["user"]["role"] == "public"
    assert reg_client.get("/api/admin/risk-policy").status_code == 403


# ---------------------------------------------------------------------------
# 4. Policy Validation, Persistence Across Restarts, Audit & Scoring Impact
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend", ["sqlite", "mongodb"])
def test_policy_validation_persistence_audit_and_scoring_effect(backend, sqlite_policy_env, mongo_policy_env):
    if backend == "sqlite":
        app, tmp_path, _ = sqlite_policy_env
        login_fn = _login_sqlite
        mdb = None
        mgr = None
    else:
        app, mdb, mgr, tmp_path, _ = mongo_policy_env
        login_fn = mongo_login

    sup, _ = login_fn(app, "superboss", "SuperAdmin!Pass123")
    emp, _ = login_fn(app, "officer", "officer123")
    cit, _ = login_fn(app, "citizen", "citizen123")

    # 1. Default policy state
    r_def = sup.get("/api/admin/risk-policy")
    assert r_def.status_code == 200
    pol = r_def.get_json()
    assert pol["policy_id"] == "POLICY-DEFAULT"
    assert pol["version"] == 1
    assert pol["complaint_criticality_threshold"] == 60
    assert pol["weights"] == risk.WEIGHTS
    assert pol["complaint_scoring"]["max_asset_risk_contribution"] == 15

    # 2. Strict payload validation: reject booleans, out-of-range ints, floats, strings, unknown fields
    bad_payloads = [
        {},
        {"complaint_criticality_threshold": True},
        {"complaint_criticality_threshold": False},
        {"complaint_criticality_threshold": 0},
        {"complaint_criticality_threshold": -10},
        {"complaint_criticality_threshold": 101},
        {"complaint_criticality_threshold": 45.5},
        {"complaint_criticality_threshold": "45"},
        {"complaint_criticality_threshold": None},
        {"complaint_criticality_threshold": 40, "weights": {"citizen_complaints": 99}},
        {"complaint_criticality_threshold": 40, "reason": 12345},
    ]
    for bad in bad_payloads:
        res_bad = sup.patch("/api/admin/risk-policy", json=bad, headers=H)
        assert res_bad.status_code == 400, f"Expected 400 for {bad!r}, got {res_bad.status_code}"

    # Verify version stayed 1 and zero spurious audit entries created
    assert sup.get("/api/admin/risk-policy").get_json()["version"] == 1
    assert sup.get("/api/admin/risk-policy/audit").get_json() == []

    # 3. Measure asset baseline risk with a medium-urgency complaint before lowering threshold
    # Add an open complaint with ai_urgency='medium' on SL-022 (criticality=2 -> 8 pts + medium 20 = 28)
    if backend == "sqlite":
        con = sqlite_db.connect(app.config["DB"])
        con.execute("UPDATE assets SET criticality=4, exposed=1 WHERE id='SL-022'")
        con.execute(
            "INSERT INTO complaints(asset_id, user_id, text, created_on, ai_urgency) VALUES('SL-022', 1, 'Flickering lamp', ?, 'medium')",
            (date.today().isoformat(),),
        )
        con.commit()
        con.close()
    else:
        mdb["assets"].update_one({"asset_id": "SL-022"}, {"$set": {"criticality": 4, "exposed_location": True}})
        r_cmp = cit.post("/api/complaints", json={"asset_id": "SL-022", "text": "Flickering lamp"}, headers=H)
        assert r_cmp.status_code == 201
        cid_str = r_cmp.get_json()["complaint_id"]
        mdb["complaints"].update_one({"complaint_id": cid_str}, {"$set": {"ai_urgency": "medium"}})

    # Complaint criticality score on SL-022: crit(4->16) + exposed(5) + medium(20) = 41
    before_asset = emp.get("/api/assets/SL-022").get_json()
    before_comp_contrib = next(f for f in before_asset["risk"]["factors"] if f["key"] == "citizen_complaints")["contribution"]
    assert before_comp_contrib == 5.0
    assert before_asset["risk"]["critical_complaints"] == 0
    assert before_asset["risk"]["policy_version"] == 1

    # Snapshot existing MongoDB risk_assessments before policy change to verify historical immutability
    if backend == "mongodb":
        hist_assessments_before = list(mdb["risk_assessments"].find({}, {"_id": 0}))
        assert hist_assessments_before[-1]["policy_version"] == 1
        assert hist_assessments_before[-1]["complaint_criticality_threshold"] == 60

    # 4. Super Admin updates policy threshold from 60 -> 35
    r_upd = sup.patch(
        "/api/admin/risk-policy",
        json={"complaint_criticality_threshold": 35, "reason": "Prioritize medium urgency lights near schools"},
        headers=H,
    )
    assert r_upd.status_code == 200
    upd = r_upd.get_json()
    assert upd["version"] == 2
    assert upd["complaint_criticality_threshold"] == 35
    assert upd["updated_by_role"] == "super_admin"
    assert len(upd["audit_history"]) == 1
    audit0 = upd["audit_history"][0]
    assert audit0["previous_threshold"] == 60
    assert audit0["new_threshold"] == 35
    assert audit0["previous_version"] == 1
    assert audit0["new_version"] == 2
    assert audit0["actor_role"] == "super_admin"
    assert set(audit0.keys()) == {
        "audit_id",
        "actor_id",
        "actor_role",
        "action",
        "target_id",
        "previous_threshold",
        "new_threshold",
        "previous_version",
        "new_version",
        "reason",
        "timestamp",
    }
    assert str(audit0["audit_id"]).startswith("AUD-")
    assert audit0["action"] == "config_updated"
    assert audit0["target_id"] == "POLICY-DEFAULT"
    assert str(audit0["timestamp"]).endswith("Z")

    # 5. Subsequent asset & complaint evaluations immediately reflect active threshold 35 (v2)
    after_asset = emp.get("/api/assets/SL-022").get_json()
    after_comp_contrib = next(f for f in after_asset["risk"]["factors"] if f["key"] == "citizen_complaints")["contribution"]
    assert after_comp_contrib == 10.0
    assert after_asset["risk"]["critical_complaints"] == 1
    assert after_asset["risk"]["complaint_criticality_threshold"] == 35
    assert after_asset["risk"]["policy_version"] == 2
    assert after_asset["risk"]["score"] == before_asset["risk"]["score"] + 5

    # Complaint listing also returns live score + is_critical under v2
    comp_list = emp.get("/api/complaints").get_json()
    sl22_cmp = next(c for c in comp_list if c["asset_id"] == "SL-022" and c.get("ai_urgency") == "medium")
    assert sl22_cmp["complaint_criticality"]["score"] == 41
    assert sl22_cmp["complaint_criticality"]["threshold"] == 35
    assert sl22_cmp["complaint_criticality"]["is_critical"] is True

    # New assessment in MongoDB records v2, while historical v1 record stays untouched
    if backend == "mongodb":
        cit.post("/api/complaints", json={"asset_id": "SL-022", "text": "Follow-up lamp note"}, headers=H)
        all_assessments = list(mdb["risk_assessments"].find({}, {"_id": 0}))
        assert all_assessments[len(hist_assessments_before) - 1] == hist_assessments_before[-1]
        assert all_assessments[-1]["policy_version"] == 2
        assert all_assessments[-1]["complaint_criticality_threshold"] == 35

    # 6. Restart persistence check: spin up brand new app instance against the same database
    close_app_storage(app)
    if backend == "sqlite":
        app2 = create_app(tmp_path, ai_in_background=False, storage_backend="sqlite", enable_scheduler="0")
    else:
        # Preserve legacy_teams untouched in risk_policies during policy update
        assert len(mdb["risk_policies"].find_one({"policy_id": "POLICY-DEFAULT"})["legacy_teams"]) >= 2
        app2 = create_app(
            tmp_path,
            ai_in_background=False,
            storage_backend="mongodb",
            enable_scheduler="0",
            mongo_manager=FakeMongoManager(mdb),
            verify_mongo_on_startup=False,
        )
    try:
        sup2, _ = login_fn(app2, "superboss", "SuperAdmin!Pass123")
        pol2 = sup2.get("/api/admin/risk-policy").get_json()
        assert pol2["version"] == 2
        assert pol2["complaint_criticality_threshold"] == 35
        assert len(pol2["audit_history"]) == 1
    finally:
        close_app_storage(app2)


# ---------------------------------------------------------------------------
# 5. MongoDB Strict Schema Validation Compatibility
# ---------------------------------------------------------------------------


def test_mongodb_strict_schema_enforces_complaint_criticality_threshold():
    schemas = mongo.build_collection_schemas()
    assert "risk_policies" in schemas
    props = schemas["risk_policies"]["properties"]
    assert "complaint_criticality_threshold" in props
    assert props["complaint_criticality_threshold"]["minimum"] == 1
    assert props["complaint_criticality_threshold"]["maximum"] == 100

    mdb = StrictInMemoryDatabase()
    repo = policy.RiskPolicyRepo(mdb)
    doc = repo.get_policy()
    assert doc["complaint_criticality_threshold"] == 60

    # Strict validator rejects out-of-range or wrong-type writes on risk_policies directly
    for bad_val in (0, 101, "50", True):
        with pytest.raises(AssertionError):
            mdb["risk_policies"].update_one(
                {"policy_id": "POLICY-DEFAULT"},
                {"$set": {"complaint_criticality_threshold": bad_val}},
            )


# ---------------------------------------------------------------------------
# 6. Threshold Boundaries (1, 100, exact == vs -1), Audit Key Parity,
#    Asset Create/Update Snapshot Traceability & Promotion Rollback
# ---------------------------------------------------------------------------


def test_threshold_boundaries_1_100_equality_and_one_below():
    today = date(2026, 12, 15)
    asset_low = {
        "asset_id": "SL-MIN",
        "type": "Streetlight",
        "condition": 5,
        "criticality": 1,
        "exposed": 0,
        "installed_on": "2025-01-01",
        "last_inspected": "2026-12-01",
    }
    # Min score = crit(1->4) + no hazard/urgency/exposure = 4
    c_min = {"id": 1, "created_on": "2026-12-10"}
    assert risk.score_complaint(c_min, asset_low, threshold=1)["is_critical"] is True
    assert risk.score_complaint(c_min, asset_low, threshold=4)["is_critical"] is True
    assert risk.score_complaint(c_min, asset_low, threshold=5)["is_critical"] is False

    # Score = crit(4->16) + exposed(5) + medium(20) = 41
    asset_41 = {
        "asset_id": "SL-41",
        "type": "Streetlight",
        "condition": 4,
        "criticality": 4,
        "exposed": 1,
        "installed_on": "2022-01-01",
        "last_inspected": "2026-12-01",
    }
    c_41 = {"id": 2, "created_on": "2026-12-10", "ai_urgency": "medium"}
    assert risk.score_complaint(c_41, asset_41, threshold=41)["is_critical"] is True
    assert risk.score_complaint(c_41, asset_41, threshold=42)["is_critical"] is False
    r_eq = risk.score(asset_41, [], [c_41], today, complaint_criticality_threshold=41)
    r_below = risk.score(asset_41, [], [c_41], today, complaint_criticality_threshold=42)
    assert r_eq["critical_complaints"] == 1 and r_below["critical_complaints"] == 0
    assert next(f for f in r_eq["factors"] if f["key"] == "citizen_complaints")["contribution"] == 10.0
    assert next(f for f in r_below["factors"] if f["key"] == "citizen_complaints")["contribution"] == 5.0

    # Max threshold 100: score 99 vs 100 (Water pump crit=5 -> 20, floor exposure -> 5, ai_urgency=high -> 35, safety_hazard -> 40)
    asset_max = {
        "asset_id": "WP-MAX",
        "type": "Water pump",
        "condition": 5,
        "criticality": 5,
        "exposed": 1,
        "installed_on": "2025-01-01",
        "last_inspected": "2026-12-01",
    }
    c_100 = {"id": 3, "created_on": "2026-12-10", "safety_hazard": True, "ai_urgency": "high"}
    c_not_100 = {"id": 4, "created_on": "2026-12-10", "safety_hazard": True, "ai_urgency": "medium"}  # score = 85
    assert risk.score_complaint(c_100, asset_max, threshold=100)["is_critical"] is True
    assert risk.score_complaint(c_not_100, asset_max, threshold=100)["is_critical"] is False


def test_sqlite_and_mongodb_audit_history_parity_and_boundaries(sqlite_policy_env, mongo_policy_env):
    sql_app, _, _ = sqlite_policy_env
    m_app, _, _, _, _ = mongo_policy_env
    sql_sup, _ = _login_sqlite(sql_app, "superboss", "SuperAdmin!Pass123")
    m_sup, _ = mongo_login(m_app, "superboss", "SuperAdmin!Pass123")

    # Exercise valid boundary thresholds 1 and 100 on both backends via HTTP API
    for thresh in (1, 100):
        r_s = sql_sup.patch("/api/admin/risk-policy", json={"complaint_criticality_threshold": thresh}, headers=H)
        r_m = m_sup.patch("/api/admin/risk-policy", json={"complaint_criticality_threshold": thresh}, headers=H)
        assert r_s.status_code == 200 and r_m.status_code == 200
        js, jm = r_s.get_json(), r_m.get_json()
        assert js["complaint_criticality_threshold"] == jm["complaint_criticality_threshold"] == thresh
        assert set(js.keys()) == set(jm.keys())
        assert len(js["audit_history"]) == len(jm["audit_history"])
        for row_s, row_m in zip(js["audit_history"], jm["audit_history"]):
            assert set(row_s.keys()) == set(row_m.keys())
            assert isinstance(row_s["audit_id"], str) and row_s["audit_id"].startswith("AUD-")
            assert isinstance(row_m["audit_id"], str) and row_m["audit_id"].startswith("AUD-")
            assert isinstance(row_s["timestamp"], str) and row_s["timestamp"].endswith("Z")
            assert isinstance(row_m["timestamp"], str) and row_m["timestamp"].endswith("Z")
            assert row_s["action"] == row_m["action"] == "config_updated"
            assert row_s["target_id"] == row_m["target_id"] == "POLICY-DEFAULT"
            assert row_s["previous_threshold"] == row_m["previous_threshold"]
            assert row_s["new_threshold"] == row_m["new_threshold"]
            assert row_s["previous_version"] == row_m["previous_version"]
            assert row_s["new_version"] == row_m["new_version"]


def test_mongo_asset_create_and_update_persist_active_policy_snapshots(mongo_policy_env):
    app, mdb, _, _, _ = mongo_policy_env
    sup, _ = mongo_login(app, "superboss", "SuperAdmin!Pass123")
    adm, _ = mongo_login(app, "admin", "admin123")
    cit, _ = mongo_login(app, "citizen", "citizen123")

    # Baseline SL-022 open complaint with ai_urgency='medium' -> score 41 (< 60 default)
    mdb["assets"].update_one({"asset_id": "SL-022"}, {"$set": {"criticality": 4, "exposed_location": True}})
    r_cmp = cit.post("/api/complaints", json={"asset_id": "SL-022", "text": "Dim pole 22"}, headers=H)
    assert r_cmp.status_code == 201
    mdb["complaints"].update_one({"complaint_id": r_cmp.get_json()["complaint_id"]}, {"$set": {"ai_urgency": "medium"}})

    v1_snaps_before = list(mdb["risk_assessments"].find({}, {"_id": 0}))
    assert v1_snaps_before[-1]["policy_version"] == 1

    # Super Admin updates threshold 60 -> 35
    r_patch_pol = sup.patch("/api/admin/risk-policy", json={"complaint_criticality_threshold": 35}, headers=H)
    assert r_patch_pol.status_code == 200 and r_patch_pol.get_json()["version"] == 2

    # Admin updates existing asset SL-022 -> persisted risk_assessments and latest_risk must use 35 (v2)
    r_upd = adm.patch("/api/assets/SL-022", json={"place": "School Lane 6 Updated"}, headers=H)
    assert r_upd.status_code == 200
    upd_dto = r_upd.get_json()
    assert upd_dto["risk"]["complaint_criticality_threshold"] == 35
    assert upd_dto["risk"]["policy_version"] == 2
    assert upd_dto["risk"]["critical_complaints"] == 1
    assert next(f for f in upd_dto["risk"]["factors"] if f["key"] == "citizen_complaints")["contribution"] == 10.0

    persisted_sl22 = mdb["assets"].find_one({"asset_id": "SL-022"})
    assert persisted_sl22["latest_risk"]["score"] == upd_dto["risk"]["score"]
    assert persisted_sl22["latest_risk"]["policy_version"] == 2
    assert persisted_sl22["latest_risk"]["complaint_criticality_threshold"] == 35

    detail_dto = adm.get("/api/assets/SL-022").get_json()
    assert detail_dto["risk"]["score"] == persisted_sl22["latest_risk"]["score"]

    latest_upd_snap = list(mdb["risk_assessments"].find({"asset_id": "SL-022"}, {"_id": 0}))[-1]
    assert latest_upd_snap["policy_id"] == "POLICY-DEFAULT"
    assert latest_upd_snap["policy_version"] == 2
    assert latest_upd_snap["complaint_criticality_threshold"] == 35
    assert latest_upd_snap["risk_score"] == upd_dto["risk"]["score"]

    # Historical v1 snapshots remain completely immutable
    assert list(mdb["risk_assessments"].find({}, {"_id": 0}))[: len(v1_snaps_before)] == v1_snaps_before

    # Admin creates a new asset under active policy v2 (threshold 35)
    r_new = adm.post(
        "/api/assets",
        json={"type": "Streetlight", "name": "New Pole", "place": "New Ave", "criticality": 3, "map_x": 150, "map_y": 200},
        headers=H,
    )
    assert r_new.status_code == 201
    new_aid = r_new.get_json()["id"]
    new_doc = mdb["assets"].find_one({"asset_id": new_aid})
    assert new_doc["latest_risk"]["policy_version"] == 2
    assert new_doc["latest_risk"]["complaint_criticality_threshold"] == 35
    new_snap = mdb["risk_assessments"].find_one({"asset_id": new_aid})
    assert new_snap["policy_id"] == "POLICY-DEFAULT"
    assert new_snap["policy_version"] == 2
    assert new_snap["complaint_criticality_threshold"] == 35


def test_provision_super_admin_mongo_promotion_and_rollback():
    # 1. Successful promotion with transaction
    mdb = StrictInMemoryDatabase()
    _seed_migrated_baseline(mdb)
    mgr = FakeMongoManager(mdb)
    pre_officer = mdb["users"].find_one({"username": "officer"})
    assert pre_officer["role"] == "employee"

    promoted = provision_super_admin_mongo(
        mdb,
        username="officer",
        name="Promoted Officer",
        password="NewStrong!Password99",
        tx_factory=mgr.transaction,
    )
    assert promoted["role"] == "super_admin"
    assert mdb["users"].find_one({"username": "officer"})["role"] == "super_admin"
    aud = mdb["audit_logs"].find_one({"target_id": pre_officer["user_id"], "action": "user_created"})
    assert aud is not None and aud["metadata"]["role"] == "super_admin"

    # 2. Simulated audit failure under tx_factory rolls back promotion cleanly
    mdb["audit_logs"].fail_with = OperationFailure("audit failure under tx")
    pre_adm = mdb["users"].find_one({"username": "admin"})
    with pytest.raises(OperationFailure):
        provision_super_admin_mongo(
            mdb,
            username="admin",
            name="Should Rollback",
            password="Rollback!Password123",
            tx_factory=mgr.transaction,
        )
    after_adm = mdb["users"].find_one({"username": "admin"})
    assert after_adm["role"] == "admin"
    assert after_adm["password_hash"] == pre_adm["password_hash"]
    assert after_adm["full_name"] == pre_adm["full_name"]

    # 3. Simulated audit failure in standalone mode (tx_factory=None) restores prior user state cleanly
    with pytest.raises(OperationFailure):
        provision_super_admin_mongo(
            mdb,
            username="admin",
            name="Should Compensate",
            password="Compensate!Password123",
            tx_factory=None,
        )
    after_comp = mdb["users"].find_one({"username": "admin"})
    assert after_comp["role"] == "admin"
    assert after_comp["password_hash"] == pre_adm["password_hash"]
    assert after_comp["full_name"] == pre_adm["full_name"]

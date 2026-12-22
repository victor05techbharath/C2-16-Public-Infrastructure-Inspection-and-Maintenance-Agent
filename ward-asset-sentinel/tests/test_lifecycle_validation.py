"""Comprehensive asset, inspection, complaint, and maintenance lifecycle validation tests."""
from datetime import datetime, timezone
import io
from pathlib import Path
import sys

from PIL import Image
import pytest
from pymongo.errors import DuplicateKeyError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from seed import seed  # noqa: E402
from ward import app as app_mod, db, mongo, risk, service  # noqa: E402
from ward.repositories import AreaAssetRepo, CounterRepo  # noqa: E402

H = {"X-Ward": "1"}


def _jpeg_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), (30, 120, 210)).save(buf, format="JPEG")
    buf.seek(0)
    return buf


@pytest.fixture
def seeded_app(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("WARD_ENV", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    app = app_mod.create_app(tmp_path, ai_in_background=False)
    con = db.connect(app.config["DB"])
    seed(con)
    con.commit()
    con.close()
    return app


def _login(app, username):
    c = app.test_client()
    pwd = "tech12345" if username in ("electric", "civil", "pump") else f"{username}123"
    res = c.post("/api/login", headers=H, json={"username": username, "password": pwd})
    assert res.status_code == 200
    return c


def test_missing_parent_asset_rejected_across_lifecycle(seeded_app):
    con = db.connect(seeded_app.config["DB"])
    try:
        admin = {"id": 1, "name": "Admin"}
        with pytest.raises(service.Refused, match="does not exist"):
            service.add_complaint(con, "AS-MISSING", admin, "Broken fixture")
        with pytest.raises(service.Refused, match="does not exist"):
            service.record_inspection(con, "AS-MISSING", 3, "Routine check", admin)
        with pytest.raises(service.Refused, match="does not exist"):
            service.report_failure(con, "AS-MISSING", "Power fault", admin)
    finally:
        con.close()


def test_single_open_standard_order_tightens_instead_of_duplicating(seeded_app):
    con = db.connect(seeded_app.config["DB"])
    try:
        # Non-recurring asset SL-022 tightens cleanly without duplicating open order
        oid_1 = service.upsert_order(con, "SL-022", "Preventive inspection", 30, "Scheduled")
        oid_2 = service.upsert_order(con, "SL-022", "Corrective repair", 3, "Urgent defect")
        open_orders = con.execute("SELECT * FROM orders WHERE asset_id='SL-022' AND status<>'closed'").fetchall()
        assert len(open_orders) == 1
        assert oid_1 == oid_2
        assert open_orders[0]["kind"] == "Corrective repair"

        # Recurring asset SL-014 auto-escalates to Detailed inspection / replacement
        service.upsert_order(con, "SL-014", "Preventive inspection", 30, "Scheduled")
        rec_orders = con.execute("SELECT * FROM orders WHERE asset_id='SL-014' AND status<>'closed'").fetchall()
        assert len(rec_orders) == 1
        assert rec_orders[0]["kind"] == risk.KINDS[3]
    finally:
        con.close()


def test_invalid_status_transitions_team_skills_and_photo_guard(seeded_app):
    con = db.connect(seeded_app.config["DB"])
    try:
        service.upsert_order(con, "SL-014", "Corrective repair", 5, "Lamp short-circuit")
        order = service.open_order(con, "SL-014")
        oid = order["id"]

        # Unassigned/queued order cannot be submitted as done
        tech_elec = {"id": 4, "name": "Electrician", "team": "Electrical crew"}
        tech_civil = {"id": 5, "name": "Civil technician", "team": "Civil crew"}
        sup = {"id": 2, "name": "Ward officer"}

        with pytest.raises(service.Refused, match="not assigned to your team"):
            service.submit_work(con, oid, "Done", "p.jpg", tech_elec)

        # Wrong team skill cannot be assigned
        with pytest.raises(service.Refused, match="Electrical team"):
            service.assign(con, oid, "Civil crew")

        # Valid assignment -> wrong team cannot submit -> missing photo rejected -> valid submit
        service.assign(con, oid, "Electrical crew")
        with pytest.raises(service.Refused, match="not assigned to your team"):
            service.submit_work(con, oid, "Done", "p.jpg", tech_civil)
        with pytest.raises(service.Refused, match="Attach a photo"):
            service.submit_work(con, oid, "Done", "", tech_elec)

        # Verify before review fails
        with pytest.raises(service.Refused, match="not waiting for verification"):
            service.verify(con, oid, True, False, "Ok", sup)

        service.submit_work(con, oid, "Replaced driver", "proof.jpg", tech_elec)
        # Reassigning order already in review fails
        with pytest.raises(service.Refused, match="Only queued or assigned"):
            service.assign(con, oid, "Electrical crew")

        # Reject and reopen clears photo and extends due date
        service.verify(con, oid, False, False, "Unclear photo", sup)
        reopened = service.get_order(con, oid)
        assert reopened["status"] == "assigned"
        assert reopened["photo"] is None

        # Resubmit and approve closes order and resolves open complaints on that asset
        service.add_complaint(con, "SL-014", {"id": 1, "name": "Demo citizen"}, "Still flickering")
        service.submit_work(con, oid, "Rewired", "proof2.jpg", tech_elec)
        service.verify(con, oid, True, False, "Verified", sup)
        closed = service.get_order(con, oid)
        assert closed["status"] == "closed"
        unresolved = con.execute("SELECT COUNT(*) FROM complaints WHERE asset_id='SL-014' AND resolved_on IS NULL").fetchone()[0]
        assert unresolved == 0
    finally:
        con.close()


def test_role_authorization_boundaries_across_endpoints(seeded_app):
    citizen = _login(seeded_app, "citizen")
    tech = _login(seeded_app, "electric")
    emp = _login(seeded_app, "officer")

    # Citizen cannot inspect, create assets, view all orders, or view users
    assert citizen.post("/api/assets", headers=H, json={"type": "Drain", "name": "D", "place": "P", "criticality": 2}).status_code == 403
    assert citizen.post("/api/assets/SL-014/inspections", headers=H, json={"condition": 4, "findings": "ok"}).status_code == 403
    assert citizen.get("/api/orders").status_code == 403
    assert citizen.get("/api/users").status_code == 403

    # Employee cannot register/retire assets or manage users
    assert emp.post("/api/assets", headers=H, json={"type": "Drain", "name": "D", "place": "P", "criticality": 2}).status_code == 403
    assert emp.post("/api/users", headers=H, json={"username": "u1", "password": "pw1", "name": "U", "role": "public"}).status_code == 403

    # Technician cannot verify work orders or inspect assets via staff endpoint
    assert tech.post("/api/orders/1/verify", headers=H, json={"approved": True}).status_code == 403
    assert tech.post("/api/assets/SL-014/inspections", headers=H, json={"condition": 4}).status_code == 403


def test_condition_scale_conversion_rejects_invalid_values():
    assert risk.convert_condition_rating(5, from_scale=risk.CONDITION_SCALE_LEGACY, to_scale=risk.CONDITION_SCALE_CANONICAL) == 1
    assert risk.convert_condition_rating(1, from_scale=risk.CONDITION_SCALE_LEGACY, to_scale=risk.CONDITION_SCALE_CANONICAL) == 5
    with pytest.raises(ValueError):
        risk.convert_condition_rating(0)
    with pytest.raises(ValueError):
        risk.convert_condition_rating(6)
    with pytest.raises(ValueError):
        risk.convert_condition_rating(True)


class _UpdateResult:
    def __init__(self, matched_count=1):
        self.matched_count = matched_count


class _FakeCursor(list):
    def sort(self, key_or_list, direction=1):
        if isinstance(key_or_list, list):
            for k, d in reversed(key_or_list):
                super().sort(key=lambda x: str(x.get(k, "")), reverse=(d < 0))
        else:
            super().sort(key=lambda x: str(x.get(key_or_list, "")), reverse=(direction < 0))
        return self


class _MiniColl:
    def __init__(self, unique_key=None):
        self.docs = []
        self.unique_key = unique_key

    @staticmethod
    def _match_val(val, expected):
        import re
        if isinstance(expected, dict):
            for op, arg in expected.items():
                if op == "$regex":
                    if not isinstance(val, str) or not re.search(arg, val):
                        return False
                elif op == "$in":
                    if val not in arg:
                        return False
                elif op == "$ne":
                    if val == arg:
                        return False
            return True
        return val == expected

    def find(self, query=None, projection=None):
        query = query or {}
        matched = [dict(d) for d in self.docs if all(self._match_val(d.get(k), v) for k, v in query.items())]
        if projection:
            keep = {k for k, v in projection.items() if v}
            out = []
            for d in matched:
                item = {k: d[k] for k in keep if k in d}
                if "_id" in d and projection.get("_id", 1) != 0:
                    item["_id"] = d["_id"]
                out.append(item)
            return _FakeCursor(out)
        return _FakeCursor(matched)

    def find_one(self, query=None, projection=None):
        res = self.find(query, projection)
        return res[0] if res else None

    def find_one_and_update(self, filt, upd, upsert=False, return_document=None):
        doc = self.find_one(filt)
        if not doc and upsert:
            doc = dict(filt, seq=0)
            self.docs.append(doc)
        for target in self.docs:
            if all(target.get(k) == v for k, v in filt.items()):
                if "$inc" in upd:
                    target["seq"] = target.get("seq", 0) + upd["$inc"]["seq"]
                if "$max" in upd:
                    target["seq"] = max(target.get("seq", 0), upd["$max"]["seq"])
                return dict(target)
        return None

    def insert_one(self, doc):
        if self.unique_key and any(d.get(self.unique_key) == doc.get(self.unique_key) for d in self.docs):
            raise DuplicateKeyError(f"Duplicate {self.unique_key}")
        self.docs.append(dict(doc))

    def update_one(self, filt, upd):
        for target in self.docs:
            if all(target.get(k) == v for k, v in filt.items()):
                if "$set" in upd:
                    target.update(upd["$set"])
                if "$unset" in upd:
                    for k in upd["$unset"]:
                        target.pop(k, None)
                return _UpdateResult(1)
        return _UpdateResult(0)

    def delete_one(self, filt):
        for idx, d in enumerate(self.docs):
            if all(d.get(k) == v for k, v in filt.items()):
                del self.docs[idx]
                return


class _ExplodingAuditColl(_MiniColl):
    def insert_one(self, doc):
        raise RuntimeError("Simulated audit write failure")


class _MiniMongoDB:
    def __init__(self, *, fail_audit=False):
        self.areas = _MiniColl("area_id")
        self.assets = _MiniColl("asset_id")
        self.inspections = _MiniColl("inspection_id")
        self.complaints = _MiniColl("complaint_id")
        self.work_orders = _MiniColl("work_order_id")
        self.risk_assessments = _MiniColl("risk_score_id")
        self.maintenance_history = _MiniColl("maintenance_id")
        self.asset_events = _MiniColl("history_id")
        self.audit_logs = _ExplodingAuditColl("audit_id") if fail_audit else _MiniColl("audit_id")
        self.risk_policies = _MiniColl("policy_id")
        self.agent_logs = _MiniColl("agent_log_id")
        self.counters = _MiniColl("_id")

    def __getitem__(self, name):
        return getattr(self, name)


def test_mongo_area_asset_repo_retire_and_compensating_unset_rollback():
    mdb = _MiniMongoDB(fail_audit=False)
    mdb.areas.insert_one({
        "area_id": "AREA-W01",
        "ward_code": "Ward 1",
        "name": "Ward 1",
        "center": {"type": "Point", "coordinates": [83.30, 17.75]},
        "dispatch_radius_meters": 5000,
        "supervisor_ids": [],
        "technician_ids": [],
        "active": True,
    })
    repo = AreaAssetRepo(mdb, CounterRepo(mdb))
    aid = repo.create_asset(
        asset_type="Streetlight",
        name="MVP Lamp 1",
        place="Main Road",
        criticality=4,
        exposed=True,
        lat=17.752,
        lng=83.304,
        area_id="AREA-W01",
        actor={"user_id": "U-1", "role": "admin", "name": "Admin"},
    )
    assert aid.startswith("AS-")
    assert mdb.assets.find_one({"asset_id": aid})["area_id"] == "AREA-W01"

    # Now induce failure on audit_logs during retirement (adds retired_on not previously in asset doc)
    mdb_fail = _MiniMongoDB(fail_audit=True)
    mdb_fail.areas.docs = list(mdb.areas.docs)
    mdb_fail.assets.docs = [dict(d) for d in mdb.assets.docs]
    mdb_fail.counters.docs = [dict(d) for d in mdb.counters.docs]
    repo_fail = AreaAssetRepo(mdb_fail, CounterRepo(mdb_fail))
    with pytest.raises(RuntimeError, match="Simulated audit write failure"):
        repo_fail.update_asset(aid, {"status": "retired"}, actor={"user_id": "U-1", "role": "admin"})

    rolled_back = mdb_fail.assets.find_one({"asset_id": aid})
    assert rolled_back["status"] == "active"
    assert "retired_on" not in rolled_back
    assert len(mdb_fail.risk_assessments.docs) == 0
    assert len(mdb_fail.asset_events.docs) == 0


def test_mongo_schema_and_partial_unique_index_contract():
    schemas = mongo.build_collection_schemas()
    indexes = mongo.build_collection_indexes()
    assert len(mongo.ALL_COLLECTIONS) == 14
    assert sum(len(v) for v in indexes.values()) == 58
    active_wo_idx = next(idx for idx in indexes["work_orders"] if idx.document["name"] == "uidx_work_orders_active_standard_per_asset")
    assert active_wo_idx.document["unique"] is True
    assert active_wo_idx.document["partialFilterExpression"] == {"is_active_standard_order": True}
    assert set(schemas["risk_policies"]["required"]) >= {"policy_id", "version", "weights", "bands", "updated_at"}


def test_health_endpoints_and_proxy_security_headers(tmp_path, monkeypatch):
    from werkzeug.middleware.proxy_fix import ProxyFix

    monkeypatch.setenv("STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("WARD_ENV", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("HTTPS", "1")
    monkeypatch.setenv("TRUST_PROXY", "1")
    app = app_mod.create_app(tmp_path, ai_in_background=False)
    assert isinstance(app.wsgi_app, ProxyFix)
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app.config["SESSION_COOKIE_SECURE"] is True

    client = app.test_client()
    r_live = client.get("/api/health/live")
    assert r_live.status_code == 200
    assert r_live.get_json()["status"] == "live"
    assert r_live.headers["X-Content-Type-Options"] == "nosniff"
    assert r_live.headers["Cache-Control"] == "no-store"

    r_ready = client.get("/api/health/ready")
    assert r_ready.status_code == 200
    assert r_ready.get_json()["ok"] is True

    r_compat = client.get("/api/health")
    assert r_compat.status_code == 200
    assert r_compat.get_json()["ok"] is True

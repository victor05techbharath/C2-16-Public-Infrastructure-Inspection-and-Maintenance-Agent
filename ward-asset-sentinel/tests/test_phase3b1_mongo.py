"""Comprehensive Phase 3B-1 tests for MongoDB authentication, users, areas, and assets."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
from datetime import date, datetime, timedelta, timezone
import importlib
import os
from pathlib import Path
import re
import threading
import uuid

import pytest
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError, OperationFailure
from werkzeug.security import generate_password_hash

from scripts.migrate_to_mongodb import validate_document_against_schema
from ward import mongo, risk, service
from ward.app import close_app_storage, create_app
from ward.repositories import AreaAssetRepo, CounterRepo, UserRepo


# ---------------------------------------------------------------------------
# Strict in-memory MongoDB engine enforcing $jsonSchema, unique indexes & $inc
# ---------------------------------------------------------------------------


class _FakeCursor:
    def __init__(self, docs: list[dict]):
        self._docs = docs

    def sort(self, key_or_list, direction=ASCENDING):
        if isinstance(key_or_list, str):
            specs = [(key_or_list, direction)]
        else:
            specs = list(key_or_list)
        result = list(self._docs)
        for field, order in reversed(specs):
            reverse = order == DESCENDING

            def _sort_key(d, _f=field):
                v = d.get(_f)
                if v is None:
                    return (1, 0, "")
                if isinstance(v, datetime):
                    v_utc = v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)
                    return (0, 0, v_utc.timestamp())
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    return (0, 1, v)
                return (0, 2, str(v))

            result.sort(key=_sort_key, reverse=reverse)
        return _FakeCursor(result)

    def limit(self, count: int):
        if count and count > 0:
            return _FakeCursor(self._docs[:count])
        return _FakeCursor(list(self._docs))

    def __iter__(self):
        return iter(self._docs)


def _matches_filter(doc: dict, query: dict) -> bool:
    for k, cond in query.items():
        if k == "$or":
            if not any(_matches_filter(doc, sub) for sub in cond):
                return False
            continue
        if "." in k and not isinstance(cond, dict):
            parts = k.split(".", 1)
            top = doc.get(parts[0])
            if isinstance(top, list):
                if not any(isinstance(el, dict) and el.get(parts[1]) == cond for el in top):
                    return False
                continue
        val = doc
        exists_flag = True
        for part in k.split("."):
            if isinstance(val, dict) and part in val:
                val = val.get(part)
            else:
                val = None
                exists_flag = False
                break
        if isinstance(cond, dict):
            if "$exists" in cond and bool(cond["$exists"]) != exists_flag:
                return False
            if "$ne" in cond:
                if isinstance(val, list):
                    if cond["$ne"] in val:
                        return False
                elif val == cond["$ne"]:
                    return False
            if "$in" in cond and val not in cond["$in"]:
                return False
            if "$lt" in cond and (val is None or not (val < cond["$lt"])):
                return False
            if "$lte" in cond and (val is None or not (val <= cond["$lte"])):
                return False
            if "$gt" in cond and (val is None or not (val > cond["$gt"])):
                return False
            if "$gte" in cond and (val is None or not (val >= cond["$gte"])):
                return False
            if "$regex" in cond:
                flags = re.IGNORECASE if "i" in cond.get("$options", "") else 0
                if not isinstance(val, str) or not re.search(cond["$regex"], val, flags):
                    return False
        else:
            if isinstance(val, list) and not isinstance(cond, list):
                if cond not in val:
                    return False
            elif val != cond:
                return False
    return True


def _apply_projection(doc: dict, proj: dict | None) -> dict:
    out = dict(doc)
    if not proj:
        return out
    includes = {k for k, v in proj.items() if v}
    excludes = {k for k, v in proj.items() if not v}
    if includes:
        res = {k: out[k] for k in includes if k in out}
        if "_id" in out and proj.get("_id", 1):
            res["_id"] = out["_id"]
        return res
    for k in excludes:
        out.pop(k, None)
    return out


def _apply_update_doc(base: dict, update: dict, *, is_insert: bool) -> dict:
    doc = dict(base)
    if is_insert and "$setOnInsert" in update:
        doc.update(copy.deepcopy(update["$setOnInsert"]))
    if "$set" in update:
        doc.update(copy.deepcopy(update["$set"]))
    for k, delta in update.get("$inc", {}).items():
        doc[k] = int(doc.get(k, 0)) + int(delta)
    for k, cap in update.get("$max", {}).items():
        cur = int(doc.get(k, 0))
        doc[k] = max(cur, int(cap))
    for k, spec in update.get("$addToSet", {}).items():
        arr = list(doc.get(k) or [])
        items = spec["$each"] if isinstance(spec, dict) and "$each" in spec else [spec]
        for item in items:
            if item not in arr:
                arr.append(item)
        doc[k] = arr
    for k, target in update.get("$pull", {}).items():
        arr = list(doc.get(k) or [])
        doc[k] = [el for el in arr if el != target]
    return doc


class StrictInMemoryCollection:
    def __init__(
        self,
        name: str,
        schema: dict,
        unique_fields: tuple[str, ...] = (),
        sparse_unique_fields: tuple[str, ...] = (),
    ):
        self.name = name
        self.schema = schema
        self.unique_fields = unique_fields
        self.sparse_unique_fields = set(sparse_unique_fields)
        self.docs: list[dict] = []
        self._lock = threading.Lock()
        self.fail_with: Exception | None = None

    def _validate(self, doc: dict):
        errs = validate_document_against_schema(doc, self.schema, path=self.name)
        if errs:
            raise AssertionError(f"$jsonSchema violation on {self.name}: {errs}")

    def _check_unique(self, doc: dict, ignore_idx: int | None = None):
        for field in self.unique_fields:
            val = doc.get(field)
            if val is None and field in self.sparse_unique_fields:
                continue
            for i, existing in enumerate(self.docs):
                if i == ignore_idx:
                    continue
                if existing.get(field) == val:
                    raise DuplicateKeyError(f"E11000 duplicate key on {self.name}.{field}: {val!r}")
        if self.name == "work_orders" and doc.get("is_active_standard_order") is True:
            for i, existing in enumerate(self.docs):
                if i != ignore_idx and existing.get("is_active_standard_order") is True and existing.get("asset_id") == doc.get("asset_id"):
                    raise DuplicateKeyError(f"E11000 duplicate active standard order on work_orders.asset_id: {doc.get('asset_id')!r}")

    def find_one(self, query: dict | None = None, projection: dict | None = None, *, session=None):
        if self.fail_with is not None:
            raise self.fail_with
        q = query or {}
        with self._lock:
            for d in self.docs:
                if _matches_filter(d, q):
                    return _apply_projection(d, projection)
        return None

    def find(self, query: dict | None = None, projection: dict | None = None, *, session=None):
        if self.fail_with is not None:
            raise self.fail_with
        q = query or {}
        with self._lock:
            matched = [_apply_projection(d, projection) for d in self.docs if _matches_filter(d, q)]
        return _FakeCursor(matched)

    def insert_one(self, doc: dict, *, session=None):
        if self.fail_with is not None:
            raise self.fail_with
        payload = dict(doc)
        payload.setdefault("_id", f"oid-{uuid.uuid4().hex[:12]}")
        self._validate(payload)
        with self._lock:
            self._check_unique(payload)
            self.docs.append(payload)
        return type("Res", (), {"inserted_id": payload["_id"]})()

    def update_one(self, query: dict, update: dict, *, session=None):
        if self.fail_with is not None:
            raise self.fail_with
        with self._lock:
            for i, existing in enumerate(self.docs):
                if _matches_filter(existing, query):
                    updated = _apply_update_doc(existing, update, is_insert=False)
                    self._validate(updated)
                    self._check_unique(updated, ignore_idx=i)
                    self.docs[i] = updated
                    return type("Res", (), {"modified_count": 1})()
        return type("Res", (), {"modified_count": 0})()

    def delete_one(self, query: dict, *, session=None):
        with self._lock:
            for i, existing in enumerate(self.docs):
                if _matches_filter(existing, query):
                    self.docs.pop(i)
                    return type("Res", (), {"deleted_count": 1})()
        return type("Res", (), {"deleted_count": 0})()

    def find_one_and_update(self, query: dict, update: dict, *, upsert: bool = False, return_document=ReturnDocument.AFTER, session=None):
        if self.fail_with is not None:
            raise self.fail_with
        with self._lock:
            for i, existing in enumerate(self.docs):
                if _matches_filter(existing, query):
                    new_doc = _apply_update_doc(existing, update, is_insert=False)
                    self._validate(new_doc)
                    self.docs[i] = new_doc
                    return dict(new_doc if return_document == ReturnDocument.AFTER else existing)
            if not upsert:
                return None
            seed = {k: v for k, v in query.items() if not isinstance(v, dict)}
            created = _apply_update_doc(seed, update, is_insert=True)
            self._validate(created)
            self.docs.append(created)
            return dict(created)


class StrictInMemoryDatabase:
    def __init__(self, name: str = "c2_16_test_unit"):
        self.name = name
        schemas = mongo.build_collection_schemas()
        unique_map = {
            "users": ("user_id", "username", "email"),
            "areas": ("area_id", "ward_code"),
            "assets": ("asset_id",),
            "inspections": ("inspection_id",),
            "complaints": ("complaint_id",),
            "attachments": ("attachment_id", "storage_key"),
            "maintenance_history": ("maintenance_id", "failure_id"),
            "work_orders": ("work_order_id", "legacy_order_id"),
            "risk_assessments": ("risk_score_id",),
            "asset_events": ("history_id",),
            "audit_logs": ("audit_id",),
            "risk_policies": ("policy_id",),
        }
        sparse_map = {
            "users": ("email",),
            "maintenance_history": ("failure_id",),
            "work_orders": ("legacy_order_id",),
        }
        self._cols = {
            c: StrictInMemoryCollection(c, schemas[c], unique_map.get(c, ()), sparse_map.get(c, ()))
            for c in mongo.ALL_COLLECTIONS
        }

    def list_collection_names(self):
        return list(self._cols.keys())

    def __getitem__(self, name: str) -> StrictInMemoryCollection:
        return self._cols[name]


class FakeMongoManager:
    def __init__(self, db: StrictInMemoryDatabase):
        self.db = db
        self.config = mongo.MongoConfig(uri="mongodb://localhost:27017/", db_name=db.name)
        self.closed = False
        self.transaction_count = 0
        self.active_transactions = 0

    def ping(self):
        return {"ok": True, "ping": 1, "is_replica_set": True, "set_name": "rs0", "db_name": self.db.name, "target": "***"}

    def health_check(self):
        return self.ping()

    @contextmanager
    def transaction(self, *, require_replica_set: bool = True):
        # Simulated rollback/commit snapshot for offline unit tests (preserves monotonic ID counters while rolling back CAP:: slots).
        self.transaction_count += 1
        self.active_transactions += 1
        snapshots = {
            name: copy.deepcopy(col.docs)
            for name, col in self.db._cols.items()
            if name != "counters"
        }
        cap_snapshots = copy.deepcopy([
            d for d in self.db._cols["counters"].docs
            if str(d.get("_id", "")).startswith("CAP::")
        ])
        try:
            yield object()
        except Exception:
            for name, docs in snapshots.items():
                self.db._cols[name].docs = docs
            non_cap = [
                d for d in self.db._cols["counters"].docs
                if not str(d.get("_id", "")).startswith("CAP::")
            ]
            self.db._cols["counters"].docs = non_cap + cap_snapshots
            raise
        finally:
            self.active_transactions -= 1

    def close(self):
        self.closed = True


def _seed_migrated_baseline(db: StrictInMemoryDatabase):
    now = datetime.now(timezone.utc)
    today_dt = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    ago_dt = lambda d: today_dt - timedelta(days=d)

    db["risk_policies"].insert_one({
        "policy_id": "POLICY-DEFAULT",
        "version": 1,
        "weights": dict(risk.WEIGHTS),
        "bands": {"Low": [0, 24], "Medium": [25, 49], "High": [50, 74], "Critical": [75, 100]},
        "legacy_teams": [
            {"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 3},
            {"legacy_team_name": "Civil crew", "skill": "Civil", "canonical_skill": "civil", "capacity": 3},
            {"legacy_team_name": "Pump mechanics", "skill": "Mechanical", "canonical_skill": "mechanical", "capacity": 2},
            {"legacy_team_name": "Sanitation team", "skill": "Sanitation", "canonical_skill": "sanitation", "capacity": 2},
            {"legacy_team_name": "Fire-safety officer", "skill": "Fire safety", "canonical_skill": "fire_safety", "capacity": 2},
        ],
        "updated_at": now,
    })
    db["areas"].insert_one({
        "area_id": "AREA-WARD-DEMO",
        "ward_code": "Ward Demo",
        "name": "WardSense Operational Demo Ward (Synthetic Grid)",
        "center": {"type": "Point", "coordinates": [77.5957, 12.970745]},
        "dispatch_radius_meters": 5000,
        "supervisor_ids": ["USR-00002"],
        "technician_ids": ["USR-00004"],
        "active": True,
        "updated_at": now,
    })

    # Seed users matching Atlas migrated records (canonical citizen role + active & disabled accounts)
    seed_users = [
        (1, "USR-00001", "citizen", "Demo citizen", "citizen123", "citizen", "public", "active", None, []),
        (2, "USR-00002", "officer", "Ward officer", "officer123", "employee", "employee", "active", None, []),
        (3, "USR-00003", "admin", "Administrator", "admin123", "admin", "admin", "active", None, []),
        (4, "USR-00004", "electric", "Electrician", "tech12345", "technician", "technician", "active", "Electrical crew", ["electrical"]),
        (9, "USR-00009", "cit_verify_1796905867841", "Verify User", "verify1234", "citizen", "public", "disabled", None, []),
    ]
    for lid, uid, uname, fname, pw, role, src_role, st, team, skills in seed_users:
        db["users"].insert_one({
            "user_id": uid,
            "legacy_user_id": lid,
            "username": uname,
            "full_name": fname,
            "password_hash": generate_password_hash(pw),
            "role": role,
            "source_role": src_role,
            "status": st,
            "supervisor_id": "USR-00002" if role == "technician" else None,
            "assigned_area_ids": ["ALL"] if role == "admin" else ["AREA-WARD-DEMO"],
            "skills": skills,
            "availability_status": "off_duty" if st == "disabled" else "available",
            "workload_capacity": 3 if role == "technician" else 0,
            "active_order_count": 0,
            "legacy_team_name": team,
            "created_at": now,
            "updated_at": now,
        })

    # Seed SL-014 (canonical condition_rating=4 -> UI condition=2) and SL-022 (condition_rating=1 -> UI condition=5)
    sl014_lat, sl014_lng = service.to_geo(190, 120)
    db["assets"].insert_one({
        "asset_id": "SL-014",
        "asset_type": "streetlight",
        "poc_deep_focus": True,
        "asset_name": "Streetlight, pole 14",
        "location_name": "School Road, near primary school",
        "ward": "Ward Demo",
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [sl014_lng, sl014_lat]},
        "coordinate_provenance": "synthetic_grid",
        "legacy_map_x": 190,
        "legacy_map_y": 120,
        "installed_on": ago_dt(int(8 * 365.25)),
        "replaced_on": None,
        "expected_life_years": 10,
        "criticality": 4,
        "exposed_location": True,
        "location_risk_factor": 1.0,
        "status": "active",
        "condition_rating": 4,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "last_inspected_at": ago_dt(70),
        "next_inspection_due": ago_dt(-20),
        "latest_risk": {
            "score": 79,
            "band": "Critical",
            "recurring_failure": True,
            "criticality_floor_applied": False,
            "calculated_at": now,
            "explanation": "Critical risk (79/100)",
        },
        "active_standard_order": None,
        "open_make_safe_count": 0,
        "created_at": now,
        "updated_at": now,
    })
    for d in (160, 95, 21):
        db["maintenance_history"].insert_one({
            "maintenance_id": f"MNT-{d:05d}",
            "failure_id": f"FAIL-{d:05d}",
            "asset_id": "SL-014",
            "area_id": "AREA-WARD-DEMO",
            "record_type": "confirmed_failure",
            "occurred_at": ago_dt(d),
            "safety_hazard": False,
            "failure_status": "resolved",
            "counts_toward_recurrence": True,
            "summary": "Failure recorded",
        })
    for idx, d in enumerate((22, 20, 6), start=1):
        db["complaints"].insert_one({
            "complaint_id": f"CMP-{idx:06d}",
            "citizen_id": "USR-00001",
            "asset_id": "SL-014",
            "area_id": "AREA-WARD-DEMO",
            "description": f"Light issue {idx}",
            "match_review_required": False,
            "safety_hazard": False,
            "photo_attachment_ids": [],
            "status": "in_progress",
            "reported_at": ago_dt(d),
            "resolved_at": None,
        })
    db["work_orders"].insert_one({
        "work_order_id": "WO-00001",
        "legacy_order_id": 1,
        "asset_id": "SL-014",
        "area_id": "AREA-WARD-DEMO",
        "work_order_type": "replacement_assessment",
        "legacy_kind": "Detailed inspection / replacement",
        "is_active_standard_order": True,
        "source": "scheduler",
        "legacy_source": "rules",
        "source_complaint_ids": ["CMP-000001", "CMP-000002", "CMP-000003"],
        "priority": "Critical",
        "risk_score_at_creation": 79,
        "risk_band_at_creation": "Critical",
        "reason": "High-risk recurring asset.",
        "safety_hazard": False,
        "escalated": False,
        "is_overdue": True,
        "status": "assigned",
        "assignee_id": "USR-00004",
        "legacy_team_name": "Electrical crew",
        "progress_updates": [],
        "verification": {"supervisor_approval_required": True},
        "rejection_history": [],
        "created_at": now,
        "due_date": ago_dt(-3),
    })
    db["asset_events"].insert_one({
        "history_id": "HIST-00001",
        "legacy_event_id": 1,
        "asset_id": "SL-014",
        "area_id": "AREA-WARD-DEMO",
        "event_type": "failure",
        "event_ref": "FAIL-00160",
        "actor_id": "SYSTEM",
        "actor_name": "System",
        "timestamp": ago_dt(160),
        "summary": "Failure recorded",
    })

    sl022_lat, sl022_lng = service.to_geo(100, 400)
    db["assets"].insert_one({
        "asset_id": "SL-022",
        "asset_type": "streetlight",
        "poc_deep_focus": True,
        "asset_name": "Streetlight, pole 22",
        "location_name": "Residential lane 6",
        "ward": "Ward Demo",
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [sl022_lng, sl022_lat]},
        "coordinate_provenance": "synthetic_grid",
        "legacy_map_x": 100,
        "legacy_map_y": 400,
        "installed_on": ago_dt(int(2 * 365.25)),
        "replaced_on": None,
        "expected_life_years": 10,
        "criticality": 2,
        "exposed_location": False,
        "location_risk_factor": 0.0,
        "status": "active",
        "condition_rating": 1,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "last_inspected_at": ago_dt(30),
        "next_inspection_due": ago_dt(-60),
        "latest_risk": {
            "score": 8,
            "band": "Low",
            "recurring_failure": False,
            "criticality_floor_applied": False,
            "calculated_at": now,
            "explanation": "Low risk (8/100)",
        },
        "active_standard_order": None,
        "open_make_safe_count": 0,
        "created_at": now,
        "updated_at": now,
    })

    # Counters pre-seeded above migrated IDs matching Phase 2C live Atlas state
    for cname, seq in (("USR", 10), ("AREA", 1), ("WO", 1), ("RS", 10), ("HIST", 57), ("AUD", 1)):
        db["counters"].insert_one({"_id": cname, "seq": seq})


H = {"X-Ward": "1"}


@pytest.fixture
def mongo_env(tmp_path):
    db = StrictInMemoryDatabase()
    _seed_migrated_baseline(db)
    mgr = FakeMongoManager(db)
    app = create_app(
        tmp_path,
        ai_in_background=False,
        storage_backend="mongodb",
        enable_scheduler="0",
        mongo_manager=mgr,
        verify_mongo_on_startup=False,
    )
    yield app, db, tmp_path
    close_app_storage(app)


def _login(app, username: str, password: str):
    c = app.test_client()
    r = c.post("/api/login", json={"username": username, "password": password}, headers=H)
    return c, r


# ---------------------------------------------------------------------------
# Auth, Users, Roles & Session Compatibility Tests
# ---------------------------------------------------------------------------


def test_mongo_login_disabled_invalid_throttling_logout_and_me(mongo_env):
    app, db, tmp_path = mongo_env
    # Must never create local SQLite database
    assert not (tmp_path / "ward.db").exists()

    # Valid citizen login maps canonical 'citizen' -> DTO 'public' with migrated integer session id
    c, r = _login(app, "citizen", "citizen123")
    assert r.status_code == 200
    u = r.get_json()["user"]
    assert u == {
        "id": 1,
        "user_id": "USR-00001",
        "username": "citizen",
        "name": "Demo citizen",
        "role": "public",
        "team": None,
        "email": None,
        "phone": None,
        "is_active": True,
        "must_change_password": False,
    }
    me = c.get("/api/me").get_json()
    assert me["user"] == u
    assert isinstance(me["types"], list) and "Streetlight" in me["types"]

    # Wrong password returns 401 and throttles at 5 failed attempts
    for _ in range(5):
        assert app.test_client().post("/api/login", json={"username": "citizen", "password": "wrong"}, headers=H).status_code == 401
    assert app.test_client().post("/api/login", json={"username": "citizen", "password": "wrong"}, headers=H).status_code == 429

    # Disabled verification account cannot log in cleanly
    _, disabled_res = _login(app, "cit_verify_1796905867841", "verify1234")
    assert disabled_res.status_code == 401

    # Active session invalidated immediately if account disabled in MongoDB
    db["users"].update_one({"username": "citizen"}, {"$set": {"status": "disabled"}})
    assert c.get("/api/me").get_json()["user"] is None
    assert c.get("/api/places").status_code == 401

    # Logout clears session cleanly
    emp_c, emp_res = _login(app, "officer", "officer123")
    assert emp_res.status_code == 200 and emp_res.get_json()["user"]["role"] == "employee"
    assert emp_c.post("/api/logout", headers=H).status_code == 200
    assert emp_c.get("/api/me").get_json()["user"] is None
    assert emp_c.get("/api/places").status_code == 401


def test_mongo_registration_user_management_and_rbac(mongo_env):
    app, db, _ = mongo_env

    # Register new citizen -> stored canonically as 'citizen', counter >= 11, DTO role 'public'
    c = app.test_client()
    assert c.post("/api/register", json={"username": "newcitizen", "name": "New Citizen", "password": "short"}, headers=H).status_code == 400
    reg = c.post("/api/register", json={"username": "NewCitizen", "name": "New Citizen", "password": "password123"}, headers=H)
    assert reg.status_code == 200
    body = reg.get_json()["user"]
    assert body["id"] == 11 and body["user_id"] == "USR-00011" and body["role"] == "public"
    stored = db["users"].find_one({"user_id": "USR-00011"})
    assert stored["role"] == "citizen" and stored["source_role"] == "public" and stored["status"] == "active"

    # Duplicate username rejected cleanly (no overwrite or collision)
    dup = app.test_client().post("/api/register", json={"username": "newcitizen", "name": "Dup", "password": "password123"}, headers=H)
    assert dup.status_code == 400

    # RBAC preserved: citizen/technician cannot list or add users; employee cannot add users or create/update assets
    assert c.get("/api/users").status_code == 403
    assert c.get("/api/assets").status_code == 403
    emp, _ = _login(app, "officer", "officer123")
    assert emp.get("/api/users").status_code == 403
    assert emp.post("/api/assets", json={"type": "Streetlight"}, headers=H).status_code == 403
    assert emp.patch("/api/assets/SL-014", json={"name": "Blocked"}, headers=H).status_code == 403

    tech, _ = _login(app, "electric", "tech12345")
    assert tech.get("/api/assets").status_code == 403
    assert tech.get("/api/users").status_code == 403

    # Admin lists users (never exposing _id or password_hash) and creates technician validating team catalog
    adm, _ = _login(app, "admin", "admin123")
    ulist = adm.get("/api/users").get_json()
    assert all("password_hash" not in u and "_id" not in u for u in ulist)
    bad_team = adm.post("/api/users", json={"username": "t2", "name": "T2", "password": "password123", "role": "technician", "team": "Bogus crew"}, headers=H)
    assert bad_team.status_code == 400
    ok_tech = adm.post("/api/users", json={"username": "t2", "name": "T2", "password": "password123", "role": "technician", "team": "Electrical crew"}, headers=H)
    assert ok_tech.status_code == 201 and ok_tech.get_json()["id"] == 12
    assert db["users"].find_one({"user_id": "USR-00012"})["skills"] == ["electrical"]


# ---------------------------------------------------------------------------
# Areas, Places, Assets, Condition Scale, Validation & Concurrency Tests
# ---------------------------------------------------------------------------


def test_mongo_areas_places_asset_filters_detail_and_condition_scale(mongo_env):
    app, db, _ = mongo_env
    emp, _ = _login(app, "officer", "officer123")

    areas = emp.get("/api/areas").get_json()
    assert len(areas) == 1 and areas[0]["area_id"] == "AREA-WARD-DEMO" and "lat" in areas[0] and "_id" not in areas[0]

    places = emp.get("/api/places").get_json()
    assert [p["id"] for p in places] == ["SL-014", "SL-022"]

    # Asset listing converts canonical condition_rating 4 -> API condition 2 and preserves score 79 Critical (no double inversion!)
    all_assets = emp.get("/api/assets").get_json()
    assert [a["id"] for a in all_assets] == ["SL-014", "SL-022"]
    sl014 = all_assets[0]
    assert sl014["condition_rating"] == 4 and sl014["condition"] == 2
    assert sl014["risk"]["score"] == 79 and sl014["risk"]["band"] == "Critical" and sl014["risk"]["recurring"] is True
    assert sl014["order"]["id"] == 1 and sl014["order"]["team"] == "Electrical crew"
    assert "_id" not in sl014

    # Search, band, area_id, type & pagination filters
    assert len(emp.get("/api/assets?band=Critical").get_json()) == 1
    assert len(emp.get("/api/assets?q=Lane+6").get_json()) == 1
    assert len(emp.get("/api/assets?limit=1&offset=1").get_json()) == 1
    assert len(emp.get("/api/assets?area_id=AREA-NONE").get_json()) == 0

    # Asset detail includes sorted history and clean 400 on missing asset
    det = emp.get("/api/assets/SL-014").get_json()
    assert len(det["history"]) == 1 and det["history"][0]["kind"] == "failure"
    assert emp.get("/api/assets/NOPE-999").status_code == 400


def test_mongo_asset_creation_updates_validation_and_counters(mongo_env):
    app, db, _ = mongo_env
    adm, _ = _login(app, "admin", "admin123")

    # Rejects incomplete or invalid coordinates cleanly without synthesizing fake records
    assert adm.post("/api/assets", json={"type": "Streetlight", "name": "Bad", "place": "P", "criticality": 3}, headers=H).status_code == 400
    assert adm.post("/api/assets", json={"type": "Streetlight", "name": "Zero", "place": "P", "criticality": 3, "lat": 0, "lng": 0}, headers=H).status_code == 400
    assert adm.post("/api/assets", json={"type": "Streetlight", "name": "BadArea", "place": "P", "criticality": 3, "map_x": 100, "map_y": 100, "area_id": "NO-SUCH-AREA"}, headers=H).status_code == 400

    # Valid creation generates AS-001, stores canonical condition_rating=1 (= Good 5) and strict schema-valid doc
    created = adm.post("/api/assets", json={"type": "Water pump", "name": "Pump Alpha", "place": "North tank", "criticality": 5, "map_x": 200, "map_y": 150, "exposed": True}, headers=H)
    assert created.status_code == 201
    aid = created.get_json()["id"]
    assert aid == "AS-001"
    raw_doc = db["assets"].find_one({"asset_id": aid})
    assert raw_doc["condition_rating"] == 1 and raw_doc["asset_type"] == "water_pump" and raw_doc["poc_deep_focus"] is True

    # Verify asset detail reflects legacy condition 5 without double inversion
    det = adm.get(f"/api/assets/{aid}").get_json()
    assert det["condition"] == 5 and det["condition_rating"] == 1

    # Round-trip updates on PATCH /api/assets/<id>: setting UI condition=1 (Unsafe) stores condition_rating=5 (worst) and updates score
    upd = adm.patch(f"/api/assets/{aid}", json={"condition": 1, "name": "Pump Alpha Updated", "status": "under_maintenance"}, headers=H)
    assert upd.status_code == 200
    upd_json = upd.get_json()
    assert upd_json["name"] == "Pump Alpha Updated" and upd_json["condition"] == 1 and upd_json["condition_rating"] == 5 and upd_json["status"] == "under_maintenance"
    assert upd_json["risk"]["score"] > det["risk"]["score"]
    assert db["assets"].find_one({"asset_id": aid})["condition_rating"] == 5

    # Concurrent CounterRepo allocations stay unique
    counters = CounterRepo(db)
    with ThreadPoolExecutor(max_workers=8) as pool:
        seqs = list(pool.map(lambda _: counters.next_seq("CMP"), range(25)))
    assert len(seqs) == 25 and len(set(seqs)) == 25

    # Verify PATCH DTO matches SQLite describe contract (no history) and logs risk_assessment + asset_events + audit_logs
    assert "history" not in upd_json
    assert len(list(db["risk_assessments"].find({"asset_id": aid}))) == 2
    assert [ev["event_type"] for ev in db["asset_events"].find({"asset_id": aid})] == ["registration", "risk_update"]
    assert adm.patch(f"/api/assets/{aid}", json={"condition": True}, headers=H).status_code == 400
    assert adm.post("/api/assets", json={"type": "Streetlight", "name": "BadMap", "place": "P", "criticality": 3, "map_x": "abc", "map_y": 100}, headers=H).status_code == 400

    # Unsupported check-photo still returns HTTP 503 in MongoDB mode; migrated operational tools no longer return 503
    assert adm.post("/api/orders/1/check-photo", json={}, headers=H).status_code == 503
    triage_res = adm.post("/api/agent/chat", json={"action": {"tool": "record_triage", "args": {"complaint_id": 1, "category": "Lighting", "urgency": "high"}}}, headers=H)
    assert triage_res.status_code != 503
    assert adm.post("/api/agent/run", json={}, headers=H).status_code == 200
    assert adm.post("/api/agent/chat", json={"action": {"tool": "run_planning_cycle", "args": {}}}, headers=H).status_code == 200
    assert adm.post("/api/agent/chat", json={"message": "Hello"}, headers=H).status_code == 200


def test_mongo_outage_returns_503_without_sqlite_fallback(mongo_env, tmp_path):
    app, db, _ = mongo_env
    emp, _ = _login(app, "officer", "officer123")
    assert emp.get("/api/assets").status_code == 200

    # Simulate mid-request MongoDB failure
    db["assets"].fail_with = OperationFailure("connection lost")
    outage = emp.get("/api/assets")
    assert outage.status_code == 503
    assert "temporarily unavailable" in outage.get_json()["error"].lower()
    assert not (tmp_path / "ward.db").exists()


def test_offline_env_isolation_imports_do_not_load_dotenv(monkeypatch):
    monkeypatch.delenv("MONGO_URI", raising=False)
    monkeypatch.delenv("MONGO_TEST_URI", raising=False)
    monkeypatch.delenv("MONGO_TEST_DB_NAME", raising=False)
    importlib.import_module("run")
    assert "MONGO_URI" not in os.environ
    assert "MONGO_TEST_URI" not in os.environ


def test_adversarial_rbac_forged_roles_and_sort_order(mongo_env):
    app, db, _ = mongo_env
    c = app.test_client()

    # Forged elevated role or team supplied to public self-registration must be ignored cleanly
    for uname, forged in (
        ("forgedadmin", {"username": "forgedadmin", "name": "Fake Admin", "password": "password123", "role": "admin"}),
        ("forgedsuper", {"username": "forgedsuper", "name": "Fake Super", "password": "password123", "role": "super_admin"}),
        ("forgedtech", {"username": "forgedtech", "name": "Fake Tech", "password": "password123", "role": "technician", "team": "Electrical crew"}),
    ):
        r = c.post("/api/register", json=forged, headers=H)
        assert r.status_code == 200
        assert r.get_json()["user"]["role"] == "public"
        doc = db["users"].find_one({"username": uname})
        assert doc["role"] == "citizen" and doc["legacy_team_name"] is None and doc["skills"] == []

    # Admin /api/users rejects unknown roles (400) and super_admin escalation (403) while preserving role sort order
    adm, _ = _login(app, "admin", "admin123")
    assert adm.post("/api/users", json={"username": "badrole", "name": "Bad", "password": "password123", "role": "unknown_role"}, headers=H).status_code == 400
    assert adm.post("/api/users", json={"username": "sa", "name": "SA", "password": "password123", "role": "super_admin"}, headers=H).status_code == 403
    roles_order = [u["role"] for u in adm.get("/api/users").get_json()]
    assert roles_order == sorted(roles_order) and roles_order.index("employee") < roles_order.index("public")

    # Seeded super_admin has explicit admin/staff + policy access, while ordinary admin is blocked (403) from policy routes
    db["users"].insert_one({
        "user_id": "USR-00099",
        "legacy_user_id": 99,
        "username": "superadm",
        "full_name": "Super Admin",
        "password_hash": generate_password_hash("super12345"),
        "role": "super_admin",
        "source_role": "super_admin",
        "status": "active",
        "supervisor_id": None,
        "assigned_area_ids": ["ALL"],
        "skills": [],
        "availability_status": "available",
        "workload_capacity": 0,
        "active_order_count": 0,
        "legacy_team_name": None,
        "created_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
    })
    sa, sa_res = _login(app, "superadm", "super12345")
    assert sa_res.status_code == 200 and sa_res.get_json()["user"]["role"] == "super_admin"
    assert sa.get("/api/users").status_code == 200
    assert sa.get("/api/assets").status_code == 200
    assert sa.get("/api/admin/risk-policy").status_code == 200
    assert adm.get("/api/admin/risk-policy").status_code == 403


def test_sqlite_vs_mongodb_asset_api_contract_parity(mongo_env, tmp_path):
    mongo_app, _, _ = mongo_env
    sqlite_app = create_app(tmp_path / "sql", ai_in_background=False, storage_backend="sqlite")
    try:
        from seed import seed
        from ward import db as sqldb

        con = sqldb.connect(sqlite_app.config["DB"])
        seed(con)
        con.commit()
        con.close()

        m_adm, _ = _login(mongo_app, "admin", "admin123")
        s_adm, _ = _login(sqlite_app, "admin", "admin123")

        m_list = m_adm.get("/api/assets").get_json()
        s_list = s_adm.get("/api/assets").get_json()
        core_keys = {
            "id", "type", "name", "place", "map_x", "map_y", "installed_on", "replaced_on",
            "criticality", "exposed", "condition", "last_inspected", "lat", "lng",
            "risk", "next_inspection", "recommendation", "order",
        }
        assert core_keys.issubset(m_list[0].keys())
        assert core_keys.issubset(s_list[0].keys())
        assert type(m_list[0]["exposed"]) is type(s_list[0]["exposed"])
        assert type(m_list[0]["condition"]) is type(s_list[0]["condition"])

        m_det = m_adm.get("/api/assets/SL-014").get_json()
        s_det = s_adm.get("/api/assets/SL-014").get_json()
        assert "history" in m_det and "history" in s_det
        assert {"on_date", "kind", "text", "actor"}.issubset(m_det["history"][0].keys())
        assert {"on_date", "kind", "text", "actor"}.issubset(s_det["history"][0].keys())

        m_patch = m_adm.patch("/api/assets/SL-014", json={"name": "Streetlight, pole 14B"}, headers=H).get_json()
        s_patch = s_adm.patch("/api/assets/SL-014", json={"name": "Streetlight, pole 14B"}, headers=H).get_json()
        assert "history" not in m_patch and "history" not in s_patch
        assert core_keys.issubset(m_patch.keys()) and core_keys.issubset(s_patch.keys())

        m_places = m_adm.get("/api/places").get_json()
        s_places = s_adm.get("/api/places").get_json()
        assert {"id", "type", "name", "place"}.issubset(m_places[0].keys())
        assert {"id", "type", "name", "place"}.issubset(s_places[0].keys())
    finally:
        close_app_storage(sqlite_app)


def test_asset_id_collision_guard_and_multi_document_consistency(mongo_env):
    app, db, _ = mongo_env
    adm, _ = _login(app, "admin", "admin123")

    # Seed pre-existing AS-001 & AS-002 with no 'AS' counter yet -> must jump cleanly to AS-003
    repo = AreaAssetRepo(db)
    for num in (1, 2):
        doc = dict(db["assets"].find_one({"asset_id": "SL-022"}))
        doc.pop("_id", None)
        doc["asset_id"] = f"AS-{num:03d}"
        db["assets"].insert_one(doc)
    r_ok = adm.post("/api/assets", json={"type": "Streetlight", "name": "Lamp 3", "place": "Gate", "criticality": 2, "map_x": 120, "map_y": 220}, headers=H)
    assert r_ok.status_code == 201 and r_ok.get_json()["id"] == "AS-003"

    # Simulated transaction rollback when audit_logs fails during create_user / create_asset / update_asset
    users_before = len(list(db["users"].find({})))
    db["audit_logs"].fail_with = OperationFailure("audit write failed")
    try:
        assert adm.post("/api/users", json={"username": "rollbacku", "name": "RB", "password": "password123", "role": "employee"}, headers=H).status_code == 503
        assert len(list(db["users"].find({}))) == users_before

        assets_before = len(list(db["assets"].find({})))
        assert adm.post("/api/assets", json={"type": "Streetlight", "name": "Lamp RB", "place": "Gate", "criticality": 2, "map_x": 120, "map_y": 220}, headers=H).status_code == 503
        assert len(list(db["assets"].find({}))) == assets_before

        assert adm.patch("/api/assets/SL-014", json={"name": "Should Roll Back"}, headers=H).status_code == 503
        assert db["assets"].find_one({"asset_id": "SL-014"})["asset_name"] == "Streetlight, pole 14"
    finally:
        db["audit_logs"].fail_with = None

    # Compensating rollback when tx_factory is None
    comp_repo = AreaAssetRepo(db)  # tx_factory=None
    db["audit_logs"].fail_with = OperationFailure("audit down")
    try:
        ev_before = len(list(db["asset_events"].find({})))
        rs_before = len(list(db["risk_assessments"].find({})))
        with pytest.raises(OperationFailure):
            comp_repo.update_asset("SL-014", {"name": "Should Compensate"}, actor={"user_id": "USR-00003", "name": "Administrator", "role": "admin"})
        assert db["assets"].find_one({"asset_id": "SL-014"})["asset_name"] == "Streetlight, pole 14"
        assert len(list(db["asset_events"].find({}))) == ev_before
        assert len(list(db["risk_assessments"].find({}))) == rs_before
    finally:
        db["audit_logs"].fail_with = None


def test_top5_settings_and_password_mongodb_parity(mongo_env, monkeypatch):
    app, db, _ = mongo_env
    UserRepo(db, CounterRepo(db)).create_user(
        username="superadmin",
        name="Super Admin",
        password="superadmin-pass1",
        role="super_admin",
        actor_role="system_cli",
        created_by="SYSTEM_CLI",
    )
    citizen, _ = _login(app, "citizen", "citizen123")
    admin, _ = _login(app, "admin", "admin123")
    superadmin, _ = _login(app, "superadmin", "superadmin-pass1")

    assert citizen.get("/api/settings").status_code == 403
    s0 = admin.get("/api/settings")
    assert s0.status_code == 200
    assert s0.get_json()["storage"]["backend"] == "mongodb"

    # 1 & 3. Save AI sim mode + Ward/Map settings into risk_policies (SYSTEM-SETTINGS) & audit_logs
    save_res = admin.post("/api/settings", json={
        "ai_model": "gemini-3-flash-preview",
        "ai_sim_mode": "503",
        "ward_label": "Mongo Ward 16",
        "map_zoom": "15",
        "map_theme": "dark",
    }, headers=H)
    assert save_res.status_code == 200
    assert save_res.get_json()["settings"]["ward_label"] == "Mongo Ward 16"
    assert admin.get("/api/me").get_json()["settings"]["ward_label"] == "Mongo Ward 16"

    # Simulated 503 fallback in MongoDB agent planning cycle
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    run_res = admin.post("/api/agent/run", json={}, headers=H)
    assert run_res.status_code == 200
    assert run_res.get_json()["fallback_used"] is True

    # 2. Teams capacity update & creation updates POLICY-DEFAULT and syncs CAP:: counter
    t_upd = admin.post("/api/settings/teams", json={"action": "update", "name": "Electrical crew", "capacity": 8}, headers=H)
    assert t_upd.status_code == 200
    assert any(t["name"] == "Electrical crew" and t["capacity"] == 8 for t in t_upd.get_json()["teams"])
    t_add = admin.post("/api/settings/teams", json={"action": "create", "name": "East Electrical", "skill": "electrical", "capacity": 4}, headers=H)
    assert t_add.status_code == 200
    assert any(t["name"] == "East Electrical" and t["capacity"] == 4 for t in t_add.get_json()["teams"])
    assert db["counters"].find_one({"_id": "CAP::East Electrical"}) is not None

    # 4. Health check, CSV exports, and reset-demo guard on MongoDB
    assert admin.post("/api/settings/test-mongo", json={}, headers=H).status_code == 200
    assert admin.get("/api/settings/export/complaints").status_code == 200
    assert superadmin.post("/api/settings/reset-demo", json={}, headers=H).status_code == 400

    # 5. Password change persisted in MongoDB users collection
    assert citizen.post("/api/account/password", json={"current_password": "citizen123", "new_password": "mongo-new-pass1"}, headers=H).status_code == 200
    assert app.test_client().post("/api/login", json={"username": "citizen", "password": "mongo-new-pass1"}, headers=H).status_code == 200


# ---------------------------------------------------------------------------
# Gated Live Integration Test (Requires BOTH MONGO_TEST_URI & MONGO_TEST_DB_NAME)
# ---------------------------------------------------------------------------

_LIVE_URI = os.environ.get("MONGO_TEST_URI", "").strip()
_LIVE_DB = os.environ.get("MONGO_TEST_DB_NAME", "").strip()


@pytest.mark.skipif(not (_LIVE_URI and _LIVE_DB), reason="MONGO_TEST_URI and MONGO_TEST_DB_NAME must both be set for live Phase 3B-1 integration tests.")
def test_live_mongodb_phase3b1_isolated_test_db(tmp_path, monkeypatch):
    if _LIVE_DB == mongo.DEFAULT_DB_NAME:
        pytest.fail("Refusing to run destructive live integration test against production database name.")
    db_name = f"{_LIVE_DB}_{uuid.uuid4().hex[:6]}"
    cfg = mongo.MongoConfig(uri=_LIVE_URI, db_name=db_name)
    with mongo.MongoManager(cfg) as mgr:
        mgr.init_database()
        try:
            mgr.db["areas"].insert_one({
                "area_id": "AREA-WARD-DEMO",
                "ward_code": "Ward Demo",
                "name": "Test Ward",
                "center": {"type": "Point", "coordinates": [77.59, 12.97]},
                "dispatch_radius_meters": 3000,
                "supervisor_ids": [],
                "technician_ids": [],
                "active": True,
                "updated_at": datetime.now(timezone.utc),
            })
            app = create_app(tmp_path, storage_backend="mongodb", mongo_config=cfg)
            try:
                c = app.test_client()
                assert c.post("/api/register", json={"username": "livecit", "name": "Live Cit", "password": "password123"}, headers=H).status_code == 200
            finally:
                close_app_storage(app)
        finally:
            mgr.client.drop_database(db_name)

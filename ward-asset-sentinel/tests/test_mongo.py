"""Unit and optional integration tests for ward/mongo.py MongoDB infrastructure."""
from __future__ import annotations

from datetime import datetime, timezone
import importlib
import os
import sys
import uuid

import pytest
from pymongo import ASCENDING, GEOSPHERE
from pymongo.errors import DuplicateKeyError, OperationFailure, ServerSelectionTimeoutError, WriteError

from ward import mongo


# ---------------------------------------------------------------------------
# Lightweight in-memory PyMongo fakes for isolated unit testing
# ---------------------------------------------------------------------------


class FakeCollection:
    def __init__(self, name: str):
        self.name = name
        self.indexes: list = []
        self.documents: list = []
        self.fail_on_index: OperationFailure | None = None

    def create_indexes(self, models):
        if self.fail_on_index is not None:
            raise self.fail_on_index
        names = []
        for m in models:
            doc = m.document
            existing_names = {idx.document["name"] for idx in self.indexes}
            if doc["name"] not in existing_names:
                self.indexes.append(m)
            names.append(doc["name"])
        return names


class FakeAdmin:
    def __init__(self, *, ping_ok=1, set_name="rs0", ping_exc=None, hello_exc=None):
        self.ping_ok = ping_ok
        self.set_name = set_name
        self.ping_exc = ping_exc
        self.hello_exc = hello_exc
        self.commands: list[str] = []

    def command(self, cmd):
        self.commands.append(cmd)
        if cmd == "ping":
            if self.ping_exc is not None:
                raise self.ping_exc
            return {"ok": self.ping_ok}
        if cmd == "hello":
            if self.hello_exc is not None:
                raise self.hello_exc
            res = {"ok": 1}
            if self.set_name:
                res["setName"] = self.set_name
            return res
        return {"ok": 1}


class FakeDatabase:
    def __init__(self, name="c2_16_test"):
        self.name = name
        self._collections: dict[str, FakeCollection] = {}
        self.validators: dict[str, dict] = {}
        self.collmod_calls: list[str] = []

    def list_collection_names(self):
        return list(self._collections.keys())

    def create_collection(self, name, **kwargs):
        self._collections[name] = FakeCollection(name)
        if "validator" in kwargs:
            self.validators[name] = kwargs["validator"]
        return self._collections[name]

    def command(self, spec):
        if isinstance(spec, dict) and "collMod" in spec:
            cname = spec["collMod"]
            self.collmod_calls.append(cname)
            self.validators[cname] = spec["validator"]
        return {"ok": 1}

    def __getitem__(self, name):
        return self._collections[name]


class FakeSession:
    def __init__(self, *, fail_tx: Exception | None = None):
        self.fail_tx = fail_tx
        self.started = False
        self.committed = False
        self.aborted = False
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True

    def start_transaction(self):
        self.started = True
        session = self

        class _Tx:
            def __enter__(self_tx):
                if session.fail_tx is not None:
                    raise session.fail_tx
                return session

            def __exit__(self_tx, exc_type, exc, tb):
                if exc_type is not None:
                    session.aborted = True
                else:
                    session.committed = True

        return _Tx()


class FakeClient:
    def __init__(self, uri="mongodb://localhost:27017", *, admin=None, session=None, **kwargs):
        self.uri = uri
        self.kwargs = kwargs
        self.admin = admin or FakeAdmin()
        self._session = session or FakeSession()
        self.dbs: dict[str, FakeDatabase] = {}
        self.closed = False

    def __getitem__(self, name):
        return self.dbs.setdefault(name, FakeDatabase(name))

    def start_session(self):
        return self._session

    def close(self):
        self.closed = True


# ---------------------------------------------------------------------------
# Unit tests
# ---------------------------------------------------------------------------


def test_import_does_not_connect_to_mongodb(monkeypatch):
    called = []
    monkeypatch.setattr("pymongo.MongoClient", lambda *a, **kw: called.append((a, kw)))
    try:
        importlib.reload(mongo)
        assert called == []
    finally:
        monkeypatch.undo()
        importlib.reload(mongo)


def test_config_from_env_and_credential_redaction():
    env = {
        "MONGO_URI": "mongodb+srv://alice:s3cr3tPass@cluster0.example.mongodb.net/?retryWrites=true",
        "MONGO_DB_NAME": "wardsense_staging",
        "MONGO_SERVER_SELECTION_TIMEOUT_MS": "2500",
        "MONGO_TEST_URI": "mongodb://localhost:27017/?replicaSet=rs0",
    }
    cfg = mongo.MongoConfig.from_env(env)
    assert cfg.db_name == "wardsense_staging"
    assert cfg.server_selection_timeout_ms == 2500
    assert cfg.test_uri == "mongodb://localhost:27017/?replicaSet=rs0"

    redacted = mongo.redact_uri(cfg.uri)
    assert "alice" not in redacted
    assert "s3cr3tPass" not in redacted
    assert "cluster0.example.mongodb.net" in redacted

    with pytest.raises(mongo.MongoConfigError):
        mongo.MongoConfig.from_env({})

    with pytest.raises(mongo.MongoConfigError):
        mongo.MongoConfig.from_env({"MONGO_URI": "mongodb://localhost:27017", "MONGO_SERVER_SELECTION_TIMEOUT_MS": "0"})


def test_client_lifecycle_health_check_and_failure_handling():
    captured = {}

    def fake_factory(uri, **kwargs):
        captured["uri"] = uri
        captured["kwargs"] = kwargs
        return FakeClient(uri, **kwargs)

    cfg = mongo.MongoConfig(
        uri="mongodb://user:secret@localhost:27017",
        db_name="c2_16_unit",
        server_selection_timeout_ms=3000,
    )
    with mongo.MongoManager(cfg, client_factory=fake_factory) as mgr:
        assert mgr._client is None  # lazy until first DB/health call
        health = mgr.health_check()
        assert captured["kwargs"]["serverSelectionTimeoutMS"] == 3000
        assert captured["kwargs"]["tz_aware"] is True
        assert captured["kwargs"]["tzinfo"] == timezone.utc
        assert health["ok"] is True
        assert health["is_replica_set"] is True
        assert health["set_name"] == "rs0"
        assert "secret" not in (health["target"] or "")
    assert mgr._client is None

    # Connection failure must raise MongoConnectionError without leaking credentials
    bad_admin = FakeAdmin(ping_exc=ServerSelectionTimeoutError("timed out"))
    bad_client = FakeClient(cfg.uri, admin=bad_admin)
    with pytest.raises(mongo.MongoConnectionError) as exc_info:
        mongo.ping(bad_client, uri=cfg.uri, db_name=cfg.db_name)
    assert "secret" not in str(exc_info.value)

    bad_health = mongo.check_health(bad_client, uri=cfg.uri, db_name=cfg.db_name)
    assert bad_health["ok"] is False
    assert "secret" not in bad_health["error"]


def test_validators_and_indexes_specifications():
    schemas = mongo.build_collection_schemas()
    indexes = mongo.build_collection_indexes()

    assert set(schemas.keys()) == set(mongo.ALL_COLLECTIONS)
    assert len(mongo.CORE_COLLECTIONS) == 11
    assert len(mongo.SUPPORTING_COLLECTIONS) == 3

    # Verify work_orders partial unique index uses explicit boolean equality and NO $ne
    wo_indexes = {m.document["name"]: m.document for m in indexes["work_orders"]}
    partial_idx = wo_indexes["uidx_work_orders_active_standard_per_asset"]
    assert list(partial_idx["key"].items()) == [("asset_id", ASCENDING)]
    assert partial_idx["unique"] is True
    assert partial_idx["partialFilterExpression"] == {"is_active_standard_order": True}

    for coll_models in indexes.values():
        for m in coll_models:
            pfe = m.document.get("partialFilterExpression")
            if pfe is not None:
                assert "$ne" not in str(pfe)

    # Verify unique sparse failure_id index on maintenance_history
    mh_indexes = {m.document["name"]: m.document for m in indexes["maintenance_history"]}
    fail_idx = mh_indexes["uidx_maintenance_history_failure_id"]
    assert fail_idx["unique"] is True
    assert fail_idx["sparse"] is True

    # Verify required 2dsphere geospatial indexes
    assert dict(indexes["areas"][2].document["key"]) == {"center": GEOSPHERE}
    assert dict(indexes["areas"][3].document["key"]) == {"boundary": GEOSPHERE}
    assert dict(indexes["assets"][1].document["key"]) == {"location": GEOSPHERE}
    assert dict(indexes["complaints"][1].document["key"]) == {"location": GEOSPHERE}


def test_init_database_is_idempotent_and_detects_index_conflicts():
    db = FakeDatabase("c2_16_init_test")
    first = mongo.init_database(db)
    assert set(first["created_collections"]) == set(mongo.ALL_COLLECTIONS)
    assert first["updated_collections"] == []
    # No synthetic dataset records are inserted during infrastructure initialization
    for name in mongo.ALL_COLLECTIONS:
        assert db[name].documents == []

    # Second run updates validators via collMod and creates no duplicate collections
    second = mongo.init_database(db)
    assert second["created_collections"] == []
    assert set(second["updated_collections"]) == set(mongo.ALL_COLLECTIONS)

    # Index conflict error reporting
    db["work_orders"].fail_on_index = OperationFailure("IndexOptionsConflict", code=85)
    with pytest.raises(mongo.MongoIndexConflictError) as exc_info:
        mongo.init_database(db)
    assert "work_orders" in str(exc_info.value)


def test_transaction_helper_replica_set_and_standalone_behaviour():
    # Replica set commits on clean exit
    rs_session = FakeSession()
    rs_client = FakeClient(admin=FakeAdmin(set_name="atlas-shard-0"), session=rs_session)
    with mongo.transaction(rs_client) as sess:
        assert sess is rs_session
    assert rs_session.started is True
    assert rs_session.committed is True
    assert rs_session.aborted is False
    assert rs_session.closed is True

    # Replica set aborts on domain error and re-raises it
    err_session = FakeSession()
    err_client = FakeClient(admin=FakeAdmin(set_name="atlas-shard-0"), session=err_session)
    with pytest.raises(ValueError):
        with mongo.transaction(err_client):
            raise ValueError("domain rule violation")
    assert err_session.aborted is True
    assert err_session.committed is False

    # Standalone deployment is explicitly rejected
    standalone_client = FakeClient(admin=FakeAdmin(set_name=None))
    with pytest.raises(mongo.MongoTransactionError) as exc_info:
        with mongo.transaction(standalone_client):
            pass
    assert "replica set" in str(exc_info.value).lower()

    # OperationFailure code 20 during start_transaction maps to MongoTransactionError
    op_fail_session = FakeSession(fail_tx=OperationFailure("Transaction numbers are only allowed on a replica set", code=20))
    op_fail_client = FakeClient(admin=FakeAdmin(set_name="rs0"), session=op_fail_session)
    with pytest.raises(mongo.MongoTransactionError):
        with mongo.transaction(op_fail_client):
            pass


# ---------------------------------------------------------------------------
# Optional real MongoDB integration tests (requires MONGO_TEST_URI)
# ---------------------------------------------------------------------------


_TEST_URI = os.environ.get("MONGO_TEST_URI", "").strip()


@pytest.mark.skipif(not _TEST_URI, reason="MONGO_TEST_URI is not set; skipping live MongoDB integration tests.")
def test_live_mongodb_initialization_validators_and_partial_index():
    db_name = f"c2_16_int_{uuid.uuid4().hex[:10]}"
    cfg = mongo.MongoConfig.from_env(use_test_uri=True, db_name=db_name)
    with mongo.MongoManager(cfg) as mgr:
        health = mgr.ping()
        assert health["ok"] is True

        res1 = mgr.init_database()
        assert set(res1["created_collections"]) == set(mongo.ALL_COLLECTIONS)
        res2 = mgr.init_database()
        assert res2["created_collections"] == []

        now = datetime.now(timezone.utc)
        base_wo = {
            "asset_id": "SL-0001",
            "area_id": "AREA-WARD-08",
            "source": "complaint",
            "source_complaint_ids": [],
            "priority": "High",
            "risk_score_at_creation": 65,
            "risk_band_at_creation": "High",
            "reason": "Integration test",
            "safety_hazard": False,
            "escalated": False,
            "is_overdue": False,
            "status": "queued",
            "progress_updates": [],
            "verification": {"supervisor_approval_required": True},
            "rejection_history": [],
            "created_at": now,
            "due_date": now,
        }

        try:
            # Validator rejects invalid status
            with pytest.raises(WriteError):
                mgr.db["work_orders"].insert_one({
                    **base_wo,
                    "work_order_id": "WO-BAD",
                    "work_order_type": "repair",
                    "is_active_standard_order": True,
                    "status": "invalid_status",
                })

            # One active standard order succeeds; second active standard order fails DuplicateKeyError
            mgr.db["work_orders"].insert_one({
                **base_wo,
                "work_order_id": "WO-STD-1",
                "work_order_type": "repair",
                "is_active_standard_order": True,
            })
            with pytest.raises(DuplicateKeyError):
                mgr.db["work_orders"].insert_one({
                    **base_wo,
                    "work_order_id": "WO-STD-2",
                    "work_order_type": "repair",
                    "is_active_standard_order": True,
                })

            # Make-Safe task (is_active_standard_order=False) coexists with active standard order
            mgr.db["work_orders"].insert_one({
                **base_wo,
                "work_order_id": "WO-MS-1",
                "work_order_type": "make_safe",
                "is_active_standard_order": False,
                "safety_hazard": True,
            })
            assert mgr.db["work_orders"].count_documents({"asset_id": "SL-0001"}) == 2

            # Transaction test only on replica-set topology
            if not health["is_replica_set"]:
                pytest.skip("MONGO_TEST_URI points to standalone MongoDB; replica-set transaction check skipped.")
            with mgr.transaction() as session:
                mgr.db["counters"].update_one({"_id": "WO"}, {"$inc": {"seq": 1}}, upsert=True, session=session)
        finally:
            mgr.client.drop_database(db_name)

"""Automated tests for Phase 5 controlled staging importer (scripts/import_staging_normalized.py)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

import pytest

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from scripts import import_staging_normalized as imp  # noqa: E402
from scripts import seed_staging_csv as staging  # noqa: E402
from scripts.migrate_to_mongodb import MigrationValidationError  # noqa: E402
from ward import mongo  # noqa: E402


class _FakeUpdateResult:
    def __init__(self, *, upserted_id=None, modified_count: int = 0):
        self.upserted_id = upserted_id
        self.modified_count = modified_count


class _InMemoryCollection:
    def __init__(self, name: str, indexes: list[Any]):
        self.name = name
        self._indexes = indexes
        self.docs: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.ops: list[str] = []

    def index_information(self) -> dict[str, dict[str, Any]]:
        out = {"_id_": {"v": 2, "key": [("_id", 1)]}}
        for m in self._indexes:
            out[m.document["name"]] = {"v": 2, "key": list(m.document["key"].items()), "unique": bool(m.document.get("unique", False))}
        return out

    def replace_one(self, filter_doc: dict[str, Any], doc: dict[str, Any], upsert: bool = False) -> _FakeUpdateResult:
        self.ops.append("replace_one")
        # Enforce partial unique index on work_orders (single active standard order per asset)
        if self.name == "work_orders" and doc.get("is_active_standard_order") is True:
            aid = doc["asset_id"]
            wid = doc["work_order_id"]
            for existing in self.docs.values():
                if existing.get("asset_id") == aid and existing.get("is_active_standard_order") is True and existing.get("work_order_id") != wid:
                    raise AssertionError(f"Transient partial unique index collision for asset {aid}")

        key = tuple(sorted(filter_doc.items()))
        if key not in self.docs:
            assert upsert is True
            self.docs[key] = dict(doc)
            return _FakeUpdateResult(upserted_id=key, modified_count=0)
        if self.docs[key] == doc:
            return _FakeUpdateResult(upserted_id=None, modified_count=0)
        self.docs[key] = dict(doc)
        return _FakeUpdateResult(upserted_id=None, modified_count=1)

    def update_one(self, filter_doc: dict[str, Any], update_doc: dict[str, Any], upsert: bool = False) -> _FakeUpdateResult:
        self.ops.append("update_one")
        key = tuple(sorted(filter_doc.items()))
        if key not in self.docs:
            assert upsert is True
            self.docs[key] = {"_id": filter_doc["_id"], "seq": int(update_doc["$max"]["seq"])}
            return _FakeUpdateResult(upserted_id=key, modified_count=0)
        cur = int(self.docs[key].get("seq", 0))
        nxt = int(update_doc["$max"]["seq"])
        if nxt > cur:
            self.docs[key]["seq"] = nxt
            return _FakeUpdateResult(upserted_id=None, modified_count=1)
        return _FakeUpdateResult(upserted_id=None, modified_count=0)

    def count_documents(self, query: dict[str, Any]) -> int:
        assert query == {}
        return len(self.docs)

    def delete_many(self, *args, **kwargs):  # pragma: no cover - safety guard
        raise AssertionError("Staging importer must never delete data.")


class _InMemoryDatabase:
    def __init__(self, name: str):
        self.name = name
        schemas = mongo.build_collection_schemas()
        indexes = mongo.build_collection_indexes()
        self._schemas = schemas
        self._collections = {c: _InMemoryCollection(c, indexes[c]) for c in mongo.ALL_COLLECTIONS}

    def list_collection_names(self) -> list[str]:
        return list(mongo.ALL_COLLECTIONS)

    def list_collections(self) -> list[dict[str, Any]]:
        return [
            {
                "name": c,
                "options": {
                    "validator": {"$jsonSchema": self._schemas[c]},
                    "validationLevel": "strict",
                    "validationAction": "error",
                },
            }
            for c in mongo.ALL_COLLECTIONS
        ]

    def __getitem__(self, name: str) -> _InMemoryCollection:
        return self._collections[name]


class _InMemoryAdmin:
    def command(self, cmd: str) -> dict[str, Any]:
        if cmd == "ping":
            return {"ok": 1}
        if cmd == "hello":
            return {"ok": 1, "setName": "atlas-fake-rs"}
        return {"ok": 1}


class _InMemoryMongoClient:
    def __init__(self, uri: str, **kwargs):
        self.uri = uri
        self.admin = _InMemoryAdmin()
        self.dbs: dict[str, _InMemoryDatabase] = {}
        self.closed = False

    def __getitem__(self, name: str) -> _InMemoryDatabase:
        return self.dbs.setdefault(name, _InMemoryDatabase(name))

    def close(self) -> None:
        self.closed = True


def _build_small_staging_dir(target_dir: Path) -> Path:
    from tests.test_staging_csv import _write_csv_fixture

    src = _write_csv_fixture(target_dir / "csv")
    norm = staging.normalize_dataset(src)
    out = target_dir / "staging_normalized"
    staging.write_normalized_outputs(norm, out, src)
    return out


def _staging_env() -> dict[str, str]:
    return {
        "WARD_ENV": "staging",
        "APP_ENV": "staging",
        "STORAGE_BACKEND": "mongodb",
        "MONGO_DB_NAME": "c2_16_wardsense_staging",
        "MONGO_URI": "mongodb+srv://wardsense_staging_app:TestPass@c2-16-cluster.example.mongodb.net/c2_16_wardsense_staging?retryWrites=true&w=majority",
    }


def test_staging_environment_and_production_db_guards():
    # Reject missing or non-staging WARD_ENV
    with pytest.raises(mongo.MongoConfigError, match="WARD_ENV='staging'"):
        imp.enforce_staging_environment({"MONGO_URI": _staging_env()["MONGO_URI"]})
    with pytest.raises(mongo.MongoConfigError, match="WARD_ENV='staging'"):
        imp.enforce_staging_environment({"WARD_ENV": "production", "MONGO_URI": _staging_env()["MONGO_URI"]})

    # Reject production DB and any non-staging DB target
    for bad_db in ("c2_16_wardsense", "C2_16_WARDSENSE", "some_other_db", "admin"):
        env = dict(_staging_env(), MONGO_DB_NAME=bad_db)
        with pytest.raises(mongo.MongoConfigError, match="Refusing staging import"):
            imp.enforce_staging_environment(env)

        with pytest.raises(mongo.MongoConfigError, match="Refusing staging import"):
            imp.enforce_staging_environment(_staging_env(), db_name=bad_db)

    # Reject production DB embedded inside MONGO_URI
    bad_uri_env = dict(
        _staging_env(),
        MONGO_URI="mongodb+srv://wardsense_staging_app:TestPass@c2-16-cluster.example.mongodb.net/c2_16_wardsense",
    )
    with pytest.raises(mongo.MongoConfigError, match="protected database"):
        imp.enforce_staging_environment(bad_uri_env)

    # Refuse applying directly to non-staging Database instance
    with pytest.raises(mongo.MongoConfigError, match="Refusing apply_staging_import"):
        imp.apply_staging_import(_InMemoryDatabase("c2_16_wardsense"), {"documents": {}})


def test_bson_date_hydration_and_schema_validation(tmp_path: Path):
    staging_dir = _build_small_staging_dir(tmp_path)
    bundle = imp.load_and_validate_staging_bundle(staging_dir)

    user = bundle["documents"]["users"][0]
    asset = bundle["documents"]["assets"][0]
    wo_closed = next(w for w in bundle["documents"]["work_orders"] if w["status"] == "closed")
    assert isinstance(user["created_at"], datetime)
    assert user["created_at"].tzinfo == timezone.utc
    assert isinstance(asset["installed_on"], datetime)
    assert isinstance(asset["latest_risk"]["calculated_at"], datetime)
    assert isinstance(asset["active_standard_order"]["due_date"], datetime)
    assert isinstance(wo_closed["completion_evidence"]["submitted_at"], datetime)
    assert isinstance(wo_closed["verification"]["verified_at"], datetime)
    assert isinstance(wo_closed["resolved_at"], datetime)

    # Tampering a required field into invalid type fails pre-insert validation
    users_path = staging_dir / "collections" / "users.json"
    bad_users = json.loads(users_path.read_text(encoding="utf-8"))
    bad_users[0]["role"] = "unauthorized_role"
    users_path.write_text(json.dumps(bad_users), encoding="utf-8")
    with pytest.raises(MigrationValidationError, match="schema validation failed"):
        imp.load_and_validate_staging_bundle(staging_dir)


def test_rejects_duplicates_broken_refs_and_reconciliation_mismatches(tmp_path: Path):
    staging_dir = _build_small_staging_dir(tmp_path)
    users_path = staging_dir / "collections" / "users.json"
    rec_path = staging_dir / "reconciliation_report.json"

    # Duplicate PK + reconciliation mismatch check
    orig_users = json.loads(users_path.read_text(encoding="utf-8"))
    dup_users = orig_users + [dict(orig_users[0])]
    users_path.write_text(json.dumps(dup_users), encoding="utf-8")
    with pytest.raises(MigrationValidationError, match="Reconciliation count mismatch"):
        imp.load_and_validate_staging_bundle(staging_dir)

    # Matching reconciliation count exposes duplicate PK check
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    rec["normalized_collection_counts"]["users"] = len(dup_users)
    rec_path.write_text(json.dumps(rec), encoding="utf-8")
    with pytest.raises(MigrationValidationError, match="Duplicate primary keys detected"):
        imp.load_and_validate_staging_bundle(staging_dir)

    # Fix users count back and break an inspection->asset FK
    users_path.write_text(json.dumps(orig_users), encoding="utf-8")
    rec["normalized_collection_counts"]["users"] = len(orig_users)
    rec_path.write_text(json.dumps(rec), encoding="utf-8")
    insp_path = staging_dir / "collections" / "inspections.json"
    insps = json.loads(insp_path.read_text(encoding="utf-8"))
    insps[0]["asset_id"] = "NONEXISTENT-999"
    insp_path.write_text(json.dumps(insps), encoding="utf-8")
    with pytest.raises(MigrationValidationError, match="Broken cross-collection references"):
        imp.load_and_validate_staging_bundle(staging_dir)


def test_dry_run_and_idempotent_apply_preserves_ids_and_monotonic_counters(tmp_path: Path):
    staging_dir = _build_small_staging_dir(tmp_path)
    clients: list[_InMemoryMongoClient] = []

    def factory(uri, **kwargs):
        c = _InMemoryMongoClient(uri, **kwargs)
        clients.append(c)
        return c

    # Dry-run defaults to zero DB client construction and zero writes
    dry = imp.run_staging_import(staging_dir=staging_dir, apply=False, environ=_staging_env(), client_factory=factory)
    assert dry["dry_run"] is True
    assert dry["mode"] == "dry-run"
    assert dry["target_database"] == "c2_16_wardsense_staging"
    assert clients == []

    # Shared in-memory client to verify repeated --apply idempotency
    shared_client = _InMemoryMongoClient(_staging_env()["MONGO_URI"])
    # Simulate higher pre-existing runtime counter sequence that $max must preserve
    shared_client["c2_16_wardsense_staging"]["counters"].docs[(("_id", "WO"),)] = {"_id": "WO", "seq": 999}

    first = imp.run_staging_import(
        staging_dir=staging_dir,
        apply=True,
        environ=_staging_env(),
        client_factory=lambda u, **kw: shared_client,
    )
    assert first["dry_run"] is False
    assert first["execution"]["upserted"] == {
        "risk_policies": 1,
        "users": 5,
        "areas": 1,
        "assets": 1,
        "inspections": 2,
        "complaints": 3,
        "work_orders": 6,
        "risk_assessments": 1,
        "asset_events": 3,
        "audit_logs": 1,
    }
    # Pre-existing WO=999 must stay 999 (not overwritten by staging seq=6)
    assert shared_client["c2_16_wardsense_staging"]["counters"].docs[(("_id", "WO"),)]["seq"] == 999
    assert "c2_16_wardsense" not in shared_client.dbs

    # Repeated execution must yield 0 new upserts and 0 modifications (100% idempotent)
    second = imp.run_staging_import(
        staging_dir=staging_dir,
        apply=True,
        environ=_staging_env(),
        client_factory=lambda u, **kw: shared_client,
    )
    assert all(v == 0 for v in second["execution"]["upserted"].values())
    assert all(v == 0 for v in second["execution"]["modified"].values())
    assert second["execution"]["counters_updated"] == 0
    assert second["execution"]["post_import_total"] == first["execution"]["post_import_total"]


def test_phase3_real_normalized_bundle_dry_run_passes_cleanly():
    res = imp.run_staging_import(
        staging_dir=imp.DEFAULT_STAGING_DIR,
        apply=False,
        environ=_staging_env(),
    )
    assert res["dry_run"] is True
    assert res["target_database"] == "c2_16_wardsense_staging"
    assert res["validated_total_documents"] == 4820
    assert res["validated_counts"] == {
        "risk_policies": 1,
        "users": 53,
        "areas": 15,
        "assets": 150,
        "inspections": 652,
        "complaints": 900,
        "work_orders": 520,
        "risk_assessments": 150,
        "asset_events": 2072,
        "audit_logs": 300,
        "counters": 7,
    }

"""Isolated offline tests for staging backup, checksum verification, and rollback restore."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import backup_staging_mongo as bsm  # noqa: E402
from ward import mongo  # noqa: E402


class _Result:
    def __init__(self, upserted_id=None, modified_count=0, deleted_count=0):
        self.upserted_id = upserted_id
        self.modified_count = modified_count
        self.deleted_count = deleted_count


class FakeCollection:
    def __init__(self, name, docs=None, key_fields=None):
        self.name = name
        self.docs = [dict(d) for d in (docs or [])]
        self.key_fields = key_fields or ("_id",)

    def _matches(self, doc, filt):
        return all(doc.get(k) == v for k, v in filt.items())

    def find(self, query=None, projection=None, sort=None):
        out = [dict(d) for d in self.docs if not query or self._matches(d, query)]
        if sort:
            for field, direction in reversed(sort):
                out.sort(key=lambda d: str(d.get(field, "")), reverse=(direction < 0))
        if projection:
            keep = {k for k, v in projection.items() if v}
            projected = []
            for d in out:
                item = {k: d[k] for k in keep if k in d}
                if "_id" in d and projection.get("_id", 1) != 0:
                    item["_id"] = d["_id"]
                projected.append(item)
            return projected
        return out

    def count_documents(self, query):
        return len(self.find(query))

    def replace_one(self, filter_doc, replacement, upsert=False):
        for idx, existing in enumerate(self.docs):
            if self._matches(existing, filter_doc):
                new_doc = dict(replacement)
                if "_id" in existing and "_id" not in new_doc:
                    new_doc["_id"] = existing["_id"]
                changed = (existing != new_doc)
                self.docs[idx] = new_doc
                return _Result(modified_count=1 if changed else 0)
        if upsert:
            self.docs.append(dict(replacement))
            return _Result(upserted_id=len(self.docs))
        return _Result()

    def update_one(self, filter_doc, update_doc, upsert=False):
        target = None
        for doc in self.docs:
            if self._matches(doc, filter_doc):
                target = doc
                break
        if target is None:
            if not upsert:
                return _Result()
            target = dict(filter_doc)
            if "$max" in update_doc:
                target.update(update_doc["$max"])
            self.docs.append(target)
            return _Result(upserted_id=filter_doc.get("_id", len(self.docs)))
        changed = False
        if "$max" in update_doc:
            for k, v in update_doc["$max"].items():
                if target.get(k, 0) < v:
                    target[k] = v
                    changed = True
        return _Result(modified_count=1 if changed else 0)

    def delete_one(self, filter_doc):
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, filter_doc):
                del self.docs[idx]
                return _Result(deleted_count=1)
        return _Result(deleted_count=0)

    def index_information(self):
        expected = mongo.build_collection_indexes()[self.name]
        info = {"_id_": {"key": [("_id", 1)]}}
        for idx in expected:
            info[idx.document["name"]] = {"key": list(idx.document["key"].items())}
        return info


class FakeStagingDB:
    def __init__(self, name="c2_16_wardsense_staging"):
        self.name = name
        self._colls = {c: FakeCollection(c) for c in mongo.ALL_COLLECTIONS}

    def list_collection_names(self):
        return list(self._colls.keys())

    def __getitem__(self, name):
        return self._colls[name]


def _seed_fake_db() -> FakeStagingDB:
    now = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
    db = FakeStagingDB("c2_16_wardsense_staging")
    db["users"].docs.append({
        "_id": "oid-user-1",
        "user_id": "U-1",
        "username": "admin",
        "password_hash": "pbkdf2:sha256:hash",
        "name": "Admin User",
        "role": "admin",
        "status": "active",
        "assigned_area_ids": [],
        "skills": [],
        "active_order_count": 0,
        "created_at": now,
    })
    db["areas"].docs.append({
        "area_id": "AREA-W01",
        "ward_code": "Ward 1",
        "name": "Ward 1 MVP",
        "center": {"type": "Point", "coordinates": [83.30, 17.75]},
        "dispatch_radius_meters": 5000,
        "supervisor_ids": [],
        "technician_ids": [],
        "active": True,
    })
    db["assets"].docs.append({
        "asset_id": "AS-001",
        "asset_type": "streetlight",
        "asset_name": "Lamp 1",
        "location_name": "MVP Circle",
        "area_id": "AREA-W01",
        "location": {"type": "Point", "coordinates": [83.301, 17.751]},
        "installed_on": now,
        "expected_life_years": 10,
        "inspection_interval_days": 90,
        "criticality": 4,
        "exposed_to_weather": True,
        "condition_rating": 2,
        "condition_scale": "1_best_to_5_worst",
        "status": "active",
    })
    db["counters"].docs.append({"_id": "asset_id", "seq": 10})
    return db


def test_backup_and_restore_reject_production_and_wrong_env(monkeypatch, tmp_path):
    monkeypatch.setenv("WARD_ENV", "production")
    monkeypatch.setenv("MONGO_DB_NAME", "c2_16_wardsense")
    monkeypatch.setenv("MONGO_URI", "mongodb://localhost:27017/c2_16_wardsense")
    with pytest.raises(mongo.MongoConfigError):
        bsm.validate_staging_backup_config(require_uri=True)

    prod_db = FakeStagingDB("c2_16_wardsense")
    with pytest.raises(mongo.MongoConfigError):
        bsm.backup_staging_database(prod_db, tmp_path / "bak")
    with pytest.raises(mongo.MongoConfigError):
        bsm.restore_staging_database(prod_db, tmp_path / "bak")


def test_backup_verify_and_idempotent_restore_with_prune(tmp_path):
    db = _seed_fake_db()
    bak_dir = tmp_path / "snap1"
    res = bsm.backup_staging_database(db, bak_dir, dry_run=False)
    assert res["total_documents"] == 4
    assert (bak_dir / "manifest.json").is_file()
    assert (bak_dir / "schemas_snapshot.json").is_file()

    # Ensure no secrets or Mongo URIs exist in backup artifacts
    manifest_text = (bak_dir / "manifest.json").read_text(encoding="utf-8")
    assert "mongodb" not in manifest_text.lower()

    verified = bsm.verify_backup_bundle(bak_dir)
    assert verified["valid"] is True
    assert verified["counts"]["assets"] == 1
    assert isinstance(verified["documents"]["assets"][0]["installed_on"], datetime)

    # Dry-run restore makes zero writes even after mutating live staging DB
    db["assets"].docs.append({
        "asset_id": "AS-999",
        "asset_type": "drainage",
        "asset_name": "Extra Drain",
        "location_name": "Temp",
        "area_id": "AREA-W01",
        "location": {"type": "Point", "coordinates": [83.31, 17.76]},
        "installed_on": datetime(2026, 3, 2, tzinfo=timezone.utc),
        "expected_life_years": 25,
        "inspection_interval_days": 60,
        "criticality": 3,
        "exposed_to_weather": False,
        "condition_rating": 1,
        "condition_scale": "1_best_to_5_worst",
        "status": "active",
    })
    db["counters"].docs[0]["seq"] = 25

    plan = bsm.restore_staging_database(db, bak_dir, apply=False, verify_schema=False)
    assert plan["dry_run"] is True
    assert db["assets"].count_documents({}) == 2

    # Apply exact snapshot rollback with prune_extras=True; monotonic counters stay >= 25
    applied = bsm.restore_staging_database(db, bak_dir, apply=True, verify_schema=False, prune_extras=True)
    assert applied["pruned"]["assets"] == 1
    assert db["assets"].count_documents({}) == 1
    assert db["assets"].docs[0]["asset_id"] == "AS-001"
    assert db["counters"].docs[0]["seq"] == 25


def test_verify_detects_tampered_checksum(tmp_path):
    db = _seed_fake_db()
    bak_dir = tmp_path / "snap_bad"
    bsm.backup_staging_database(db, bak_dir, dry_run=False)
    assets_file = bak_dir / "collections" / "assets.json"
    assets_file.write_text("[]\n", encoding="utf-8")

    with pytest.raises(bsm.BackupError, match="SHA-256 mismatch"):
        bsm.verify_backup_bundle(bak_dir)

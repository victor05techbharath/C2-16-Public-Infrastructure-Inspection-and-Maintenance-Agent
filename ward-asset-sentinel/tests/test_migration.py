"""Unit and dry-run parity tests for Phase 2A SQLite-to-MongoDB migration utility."""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
from pathlib import Path
import sqlite3
import sys

import pytest

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from scripts import migrate_to_mongodb as mig  # noqa: E402
from seed import seed  # noqa: E402
from ward import db, mongo, risk  # noqa: E402


# ---------------------------------------------------------------------------
# Lightweight in-memory MongoDB + GridFS fakes for repeatable importer tests
# ---------------------------------------------------------------------------


class _FakeWriteResult:
    def __init__(self, upserted_id=None, modified_count=0, deleted_count=0):
        self.upserted_id = upserted_id
        self.modified_count = modified_count
        self.deleted_count = deleted_count


class _InMemoryCollection:
    def __init__(self, name: str, index_models: list | None = None):
        self.name = name
        self.docs: dict[Any, dict[str, Any]] = {}
        self.indexes: list = list(index_models or [])

    def create_indexes(self, models):
        self.indexes = list(models)
        return [m.document["name"] for m in models]

    def index_information(self):
        info = {"_id_": {"key": [("_id", 1)]}}
        for m in self.indexes:
            info[m.document["name"]] = m.document
        return info

    def _doc_key(self, filter_doc: dict[str, Any]):
        return tuple(sorted(filter_doc.items()))

    def replace_one(self, filter_doc: dict[str, Any], replacement: dict[str, Any], upsert: bool = False):
        key = self._doc_key(filter_doc)
        if key in self.docs:
            self.docs[key] = dict(replacement)
            return _FakeWriteResult(upserted_id=None, modified_count=1)
        if upsert:
            self.docs[key] = dict(replacement)
            return _FakeWriteResult(upserted_id=key, modified_count=0)
        return _FakeWriteResult()

    def update_one(self, filter_doc: dict[str, Any], update_doc: dict[str, Any], upsert: bool = False):
        key = self._doc_key(filter_doc)
        existing = self.docs.get(key)
        if "$max" in update_doc:
            target_seq = update_doc["$max"]["seq"]
            if existing is None:
                if upsert:
                    self.docs[key] = {"_id": filter_doc["_id"], "seq": target_seq}
                    return _FakeWriteResult(upserted_id=key, modified_count=0)
                return _FakeWriteResult()
            if target_seq > existing.get("seq", 0):
                existing["seq"] = target_seq
                return _FakeWriteResult(upserted_id=None, modified_count=1)
            return _FakeWriteResult(upserted_id=None, modified_count=0)
        return _FakeWriteResult()

    def delete_many(self, query: dict[str, Any]):
        to_del = [k for k, d in self.docs.items() if all(d.get(f) == v for f, v in query.items())]
        for k in to_del:
            del self.docs[k]
        return _FakeWriteResult(deleted_count=len(to_del))

    def count_documents(self, query: dict[str, Any] | None = None) -> int:
        if not query:
            return len(self.docs)
        return sum(1 for d in self.docs.values() if all(d.get(k) == v for k, v in query.items()))


class _InMemoryDatabase:
    def __init__(self, name: str = "c2_16_unit"):
        self.name = name
        schemas = mongo.build_collection_schemas()
        indexes = mongo.build_collection_indexes()
        self._cols = {c: _InMemoryCollection(c, indexes.get(c, [])) for c in mongo.ALL_COLLECTIONS}
        self._validators = {c: schemas[c] for c in mongo.ALL_COLLECTIONS}

    def list_collection_names(self):
        return list(self._cols.keys())

    def list_collections(self):
        return [
            {
                "name": c,
                "type": "collection",
                "options": {
                    "validator": {"$jsonSchema": self._validators[c]},
                    "validationLevel": "strict",
                    "validationAction": "error",
                },
            }
            for c in self._cols
        ]

    def command(self, spec):
        return {"ok": 1}

    def __getitem__(self, name: str) -> _InMemoryCollection:
        return self._cols[name]


class _FakeGridFSRecord:
    def __init__(self, file_id: str, filename: str, raw: bytes, metadata: dict[str, Any]):
        self._id = file_id
        self.filename = filename
        self.raw = raw
        self.metadata = metadata


class _FakeDownloadStream:
    def __init__(self, data: bytes):
        self._data = data

    def read(self) -> bytes:
        return self._data


class _InMemoryGridFSBucket:
    def __init__(self, *, corrupt_readback: bool = False):
        self.files: dict[str, _FakeGridFSRecord] = {}
        self._seq = 0
        self.corrupt_readback = corrupt_readback

    def find(self, query: dict[str, Any]):
        filename = query.get("filename")
        sha = query.get("metadata.sha256")
        batch_id = query.get("metadata.migration_batch_id")
        return [
            rec
            for rec in self.files.values()
            if (filename is None or rec.filename == filename)
            and (sha is None or rec.metadata.get("sha256") == sha)
            and (batch_id is None or rec.metadata.get("migration_batch_id") == batch_id)
        ]

    def delete(self, file_id: str):
        self.files.pop(file_id, None)

    def upload_from_stream(self, filename: str, source: bytes, metadata: dict[str, Any] | None = None):
        self._seq += 1
        fid = f"gridfs-{self._seq}"
        self.files[fid] = _FakeGridFSRecord(fid, filename, bytes(source), dict(metadata or {}))
        return fid

    def open_download_stream(self, file_id: str):
        data = self.files[file_id].raw
        if self.corrupt_readback:
            data = data + b"corrupted"
        return _FakeDownloadStream(data)


def _create_temp_sqlite_fixture(tmp_path: Path):
    db_path = tmp_path / "ward.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    con = db.connect(db_path)
    db.init(db_path)
    seed(con)
    # Seed 2 verification accounts + a GPS/photo complaint + open work orders matching live shape
    con.execute(
        "INSERT INTO users(username,name,password_hash,role,team) VALUES(?,?,?,?,?)",
        ("cit_verify_test1", "Verify User 1", "scrypt:32768:8:1$salt$hash", "public", None),
    )
    con.execute(
        "INSERT INTO users(username,name,password_hash,role,team) VALUES(?,?,?,?,?)",
        ("reg_demo_test2", "Verify User 2", "scrypt:32768:8:1$salt$hash", "public", None),
    )
    photo_name = "sample_test_photo.jpg"
    (uploads / photo_name).write_bytes(b"\xff\xd8\xff\xe0fake-jpeg-payload")
    citizen_id = con.execute("SELECT id FROM users WHERE username='citizen'").fetchone()[0]
    con.execute(
        "INSERT INTO complaints(asset_id,user_id,text,photo,lat,lng,created_on) VALUES(?,?,?,?,?,?,?)",
        ("DR-007", citizen_id, "Drain overflow test", photo_name, 17.8091, 83.3616, date.today().isoformat()),
    )
    con.execute(
        "INSERT INTO orders(asset_id,kind,reason,source,due_on,status,team,created_on) VALUES(?,?,?,?,?,?,?,?)",
        ("SL-014", "Detailed inspection / replacement", "Recurring test", "rules", date.today().isoformat(), "assigned", "Electrical crew", date.today().isoformat()),
    )
    con.commit()
    con.close()
    return db_path, uploads


# ---------------------------------------------------------------------------
# Unit tests matching Phase 2A Section 7 requirements
# ---------------------------------------------------------------------------


def test_condition_scale_conversion_bidirectional_and_validation():
    # Legacy (1=unsafe..5=good) -> Canonical (1=best..5=worst)
    expected_pairs = [(1, 5), (2, 4), (3, 3), (4, 2), (5, 1)]
    for legacy_val, canonical_val in expected_pairs:
        converted = risk.convert_condition_rating(
            legacy_val,
            from_scale=risk.CONDITION_SCALE_LEGACY,
            to_scale=risk.CONDITION_SCALE_CANONICAL,
        )
        assert converted == canonical_val
        roundtrip = risk.convert_condition_rating(
            converted,
            from_scale=risk.CONDITION_SCALE_CANONICAL,
            to_scale=risk.CONDITION_SCALE_LEGACY,
        )
        assert roundtrip == legacy_val

    # Identity conversion preserves value
    assert risk.convert_condition_rating(2, from_scale=risk.CONDITION_SCALE_LEGACY, to_scale=risk.CONDITION_SCALE_LEGACY) == 2

    with pytest.raises(ValueError):
        risk.convert_condition_rating(0, from_scale=risk.CONDITION_SCALE_LEGACY, to_scale=risk.CONDITION_SCALE_CANONICAL)
    with pytest.raises(ValueError):
        risk.convert_condition_rating(True, from_scale=risk.CONDITION_SCALE_LEGACY, to_scale=risk.CONDITION_SCALE_CANONICAL)
    with pytest.raises(ValueError):
        risk.convert_condition_rating(3, from_scale="bad_scale", to_scale=risk.CONDITION_SCALE_CANONICAL)


def test_deterministic_ids_and_legacy_work_order_id_compatibility(tmp_path):
    assert mig.format_business_id("WO", 1, 5) == "WO-00001"
    assert mig.format_business_id("CMP", 15, 6) == "CMP-000015"
    with pytest.raises(mig.MigrationValidationError):
        mig.format_business_id("WO", 0, 5)

    # mongo.py schema & partial unique index allow multiple nulls/absent while rejecting duplicate positive legacy IDs
    schemas = mongo.build_collection_schemas()
    indexes = {m.document["name"]: m.document for m in mongo.build_collection_indexes()["work_orders"]}
    assert "legacy_order_id" in schemas["work_orders"]["properties"]
    assert "legacy_order_id" not in schemas["work_orders"]["required"]
    legacy_idx = indexes["uidx_work_orders_legacy_order_id"]
    assert legacy_idx["unique"] is True
    assert legacy_idx["partialFilterExpression"] == {"legacy_order_id": {"$gt": 0}}
    assert "employee" in schemas["users"]["properties"]["source_role"]["enum"]

    db_path, uploads = _create_temp_sqlite_fixture(tmp_path)
    fixed_dt = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    p1 = mig.build_sqlite_migration_plan(
        sqlite_path=db_path, uploads_dir=uploads, batch_id="det-batch", reference_date=date(2026, 12, 14), now_utc=fixed_dt
    )
    p2 = mig.build_sqlite_migration_plan(
        sqlite_path=db_path, uploads_dir=uploads, batch_id="det-batch", reference_date=date(2026, 12, 14), now_utc=fixed_dt
    )
    assert p1["documents"]["work_orders"][0]["work_order_id"] == "WO-00001"
    assert p1["documents"]["work_orders"][0]["legacy_order_id"] == 1
    assert p1["documents"] == p2["documents"]


def test_orphan_duplicate_attachment_and_geojson_detection(tmp_path):
    # Invalid GeoJSON coordinates rejected
    for bad_lng, bad_lat in [(0.0, 0.0), (181.0, 12.9), (77.5, -91.0), ("abc", 12.9), (float("nan"), 12.9), (True, 12.9)]:
        with pytest.raises(mig.MigrationValidationError):
            mig.build_geojson_point(bad_lng, bad_lat)
    pt = mig.build_geojson_point(77.5946, 12.9716)
    assert pt == {"type": "Point", "coordinates": [77.5946, 12.9716]}

    # Orphan asset reference on complaint
    db_path, uploads = _create_temp_sqlite_fixture(tmp_path)
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA foreign_keys = OFF")
    con.execute(
        "INSERT INTO complaints(asset_id,user_id,text,created_on) VALUES(?,?,?,?)",
        ("MISSING-999", 1, "Orphan test", "2026-12-14"),
    )
    con.commit()
    con.close()
    orphan_plan = mig.build_sqlite_migration_plan(sqlite_path=db_path, uploads_dir=uploads, batch_id="orphan")
    assert orphan_plan["validation"]["passed"] is False
    assert any("Orphan complaint asset reference" in e for e in orphan_plan["validation"]["errors"])

    # Missing attachment file detected
    db_path2, uploads2 = _create_temp_sqlite_fixture(tmp_path / "att")
    (uploads2 / "sample_test_photo.jpg").unlink()
    missing_att_plan = mig.build_sqlite_migration_plan(sqlite_path=db_path2, uploads_dir=uploads2, batch_id="att")
    assert missing_att_plan["validation"]["passed"] is False
    assert len(missing_att_plan["validation"]["missing_attachments"]) == 1

    # Duplicate normalized username & duplicate active standard order rejected
    db_path3, uploads3 = _create_temp_sqlite_fixture(tmp_path / "dup")
    con3 = sqlite3.connect(db_path3)
    con3.execute(
        "INSERT INTO users(username,name,password_hash,role,team) VALUES(?,?,?,?,?)",
        ("Citizen", "Dup Case", "scrypt:32768:8:1$s$h", "public", None),
    )
    con3.commit()
    con3.close()
    dup_plan = mig.build_sqlite_migration_plan(sqlite_path=db_path3, uploads_dir=uploads3, batch_id="dup")
    assert dup_plan["validation"]["passed"] is False
    assert any("Duplicate normalized username" in e for e in dup_plan["validation"]["errors"])

    # Duplicate active standard work orders on same asset detected cleanly
    db_path4, uploads4 = _create_temp_sqlite_fixture(tmp_path / "wo_dup")
    con4 = sqlite3.connect(db_path4)
    con4.execute("DROP INDEX IF EXISTS one_open_order_per_asset")
    con4.execute(
        "INSERT INTO orders(asset_id,kind,reason,source,due_on,status,team,created_on) VALUES(?,?,?,?,?,?,?,?)",
        ("SL-014", "Corrective repair", "Duplicate active test", "rules", date.today().isoformat(), "assigned", "Electrical crew", date.today().isoformat()),
    )
    con4.commit()
    con4.close()
    wo_dup_plan = mig.build_sqlite_migration_plan(sqlite_path=db_path4, uploads_dir=uploads4, batch_id="wo-dup")
    assert wo_dup_plan["validation"]["passed"] is False
    assert "SL-014" in wo_dup_plan["validation"]["duplicate_active_orders"]


def test_gridfs_hash_validation_and_repeatable_importer_and_backup(tmp_path):
    db_path, uploads = _create_temp_sqlite_fixture(tmp_path)
    plan = mig.build_sqlite_migration_plan(sqlite_path=db_path, uploads_dir=uploads, batch_id="repeat-batch")
    assert plan["validation"]["passed"] is True
    assert plan["validation"]["risk_parity"]["all_matched"] is True
    for m_doc in plan["documents"]["maintenance_history"]:
        if m_doc["record_type"] != "confirmed_failure":
            assert "failure_id" not in m_doc
        else:
            assert m_doc["failure_id"] and m_doc["failure_id"].startswith("FAIL-")

    # Offline strict schema negative check: tampering condition_rating=6 must be caught
    bad_asset = dict(plan["documents"]["assets"][0], condition_rating=6)
    errs = mig.validate_document_against_schema(bad_asset, mongo.build_collection_schemas()["assets"], path="assets[0]")
    assert any("maximum" in e for e in errs)

    # Pre-seed an unrelated doc + higher existing counter seq to prove non-destructive upsert
    fake_db = _InMemoryDatabase()
    fake_db["users"].docs[(("user_id", "USR-99999"),)] = {"user_id": "USR-99999", "username": "unrelated"}
    fake_db["counters"].docs[(("_id", "WO"),)] = {"_id": "WO", "seq": 99}

    bucket = _InMemoryGridFSBucket()
    res1 = mig.apply_migration_plan(fake_db, plan, gridfs_bucket=bucket)
    assert res1["gridfs_uploaded"] == 1
    assert res1["gridfs_reused"] == 0
    assert fake_db["users"].count_documents() == len(plan["documents"]["users"]) + 1  # unrelated preserved
    assert fake_db["counters"].docs[(("_id", "WO"),)]["seq"] == 99  # $max preserves existing higher counter

    # Second identical run is cleanly idempotent and reuses GridFS object without duplicate files
    res2 = mig.apply_migration_plan(fake_db, plan, gridfs_bucket=bucket)
    assert res2["gridfs_uploaded"] == 0
    assert res2["gridfs_reused"] == 1
    assert len(bucket.files) == 1
    assert fake_db["work_orders"].count_documents() == len(plan["documents"]["work_orders"])

    # Corrupted GridFS readback must raise MigrationValidationError
    bad_bucket = _InMemoryGridFSBucket(corrupt_readback=True)
    with pytest.raises(mig.MigrationValidationError, match="GridFS readback verification failed"):
        mig.apply_migration_plan(_InMemoryDatabase(), plan, gridfs_bucket=bad_bucket)

    # Backup API preserves SQLite DB + uploads + SHA-256 manifest + rollback guide
    backup = mig.create_sqlite_backup(db_path, uploads, tmp_path / "backup_out", batch_id="repeat-batch")
    manifest_text = Path(backup["manifest_sha256"]).read_text(encoding="utf-8")
    expected_photo_sha = hashlib.sha256((uploads / "sample_test_photo.jpg").read_bytes()).hexdigest()
    assert expected_photo_sha in manifest_text
    assert Path(backup["rollback_instructions"]).is_file()


def test_csv_source_is_blocked_from_operational_migration():
    assert mig.main(["--dry-run", "--source", "csv"]) == 2


def test_env_loader_and_sync_schema_flag_and_schema_gate(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# sample\nMONGO_URI=\"mongodb+srv://u:p@example.mongodb.net/\"\nMONGO_DB_NAME=c2_16_wardsense\n",
        encoding="utf-8",
    )
    target_env = {"MONGO_DB_NAME": "keep_existing"}
    loaded = mig.load_env_file(env_file, environ=target_env)
    assert loaded == ["MONGO_URI"]
    assert target_env["MONGO_DB_NAME"] == "keep_existing"
    assert target_env["MONGO_URI"] == "mongodb+srv://u:p@example.mongodb.net/"

    # Isolate CLI dry-run from any developer local .env values (e.g., production DB name)
    monkeypatch.setattr(mig, "load_env_file", lambda *a, **kw: [])
    monkeypatch.delenv("MONGO_DB_NAME", raising=False)
    monkeypatch.delenv("MONGO_URI", raising=False)
    monkeypatch.delenv("WARD_ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    assert mig.main(["--sync-schema", "--dry-run"]) == 0

    # Schema readiness gate must refuse outdated validators or missing legacy_order_id index
    db_path, uploads = _create_temp_sqlite_fixture(tmp_path)
    plan = mig.build_sqlite_migration_plan(sqlite_path=db_path, uploads_dir=uploads, batch_id="gate-test")

    outdated_db = _InMemoryDatabase()
    outdated_db._validators["users"]["properties"]["source_role"]["enum"] = ["citizen", "admin", "public", None]
    outdated_db["work_orders"].indexes = [
        m for m in outdated_db["work_orders"].indexes if m.document["name"] != "uidx_work_orders_legacy_order_id"
    ]
    with pytest.raises(mig.MigrationValidationError, match="Run --sync-schema explicitly"):
        mig.apply_migration_plan(outdated_db, plan, gridfs_bucket=_InMemoryGridFSBucket())
    assert outdated_db["users"].count_documents() == 0


def test_rollback_preserves_counters_and_unrelated_records(tmp_path):
    db_path, uploads = _create_temp_sqlite_fixture(tmp_path)
    plan = mig.build_sqlite_migration_plan(sqlite_path=db_path, uploads_dir=uploads, batch_id="rb-batch")

    fake_db = _InMemoryDatabase()
    fake_db["users"].docs[(("user_id", "USR-99999"),)] = {"user_id": "USR-99999", "username": "unrelated"}
    fake_db["counters"].docs[(("_id", "WO"),)] = {"_id": "WO", "seq": 99}
    bucket = _InMemoryGridFSBucket()
    bucket.upload_from_stream("other.jpg", b"unrelated-bytes", metadata={"migration_batch_id": "other-batch"})

    mig.apply_migration_plan(fake_db, plan, gridfs_bucket=bucket)
    rb = mig.rollback_migration_batch(fake_db, "rb-batch", gridfs_bucket=bucket)
    assert rb["counters_preserved_monotonic"] is True
    assert rb["gridfs_deleted"] == 1
    assert fake_db["users"].count_documents() == 1
    assert fake_db["work_orders"].count_documents() == 0
    assert fake_db["counters"].docs[(("_id", "WO"),)]["seq"] == 99
    assert len(bucket.files) == 1
    assert next(iter(bucket.files.values())).filename == "other.jpg"

    backup = mig.create_sqlite_backup(db_path, uploads, tmp_path / "rb_bak", batch_id="rb-batch")
    rb_doc = Path(backup["rollback_instructions"]).read_text(encoding="utf-8")
    assert "Do NOT decrement or reset `counters`" in rb_doc

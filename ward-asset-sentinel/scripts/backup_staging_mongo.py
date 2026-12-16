"""Safe backup, verification, and controlled rollback utility for MongoDB staging.

Safety guarantees:
- Strictly targets 'c2_16_wardsense_staging' and rejects 'c2_16_wardsense' or any
  production/system database before connecting or reading/writing.
- Never embeds connection URIs, passwords, or secrets in backup artifacts.
- Restores default to --dry-run and require --apply to write to MongoDB.
- Non-destructive by default (idempotent replace_one upsert + monotonic counter $max);
  exact snapshot rollback (--prune-extras) removes only extra docs inside staging
  without dropping collections, $jsonSchema validators, or indexes.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping

from bson import json_util

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from scripts.migrate_to_mongodb import (  # noqa: E402
    DEFAULT_ENV_PATH,
    MigrationValidationError,
    _UPSERT_KEYS,
    load_env_file,
    validate_document_against_schema,
    verify_target_schema_ready,
)
from ward import mongo  # noqa: E402

DEFAULT_BACKUPS_ROOT = APP_ROOT.parent / "backups"
RESTORE_COLLECTION_ORDER: tuple[str, ...] = (
    "risk_policies",
    "users",
    "areas",
    "assets",
    "inspections",
    "complaints",
    "work_orders",
    "risk_assessments",
    "maintenance_history",
    "asset_events",
    "attachments",
    "audit_logs",
    "agent_logs",
)
_JSON_OPTS = json_util.JSONOptions(
    datetime_representation=json_util.DatetimeRepresentation.ISO8601,
    tz_aware=True,
    tzinfo=timezone.utc,
)


class BackupError(RuntimeError):
    """Raised when backup verification, safety guard, or restore fails."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_staging_backup_config(
    *,
    env_file: Path | None = None,
    db_name: str | None = None,
    ward_env: str | None = None,
    require_uri: bool = True,
) -> mongo.MongoConfig:
    """Loads env safely and enforces staging-only target before any DB client is created."""
    if env_file is not None and env_file.exists():
        load_env_file(env_file)

    effective_ward_env = (ward_env if ward_env is not None else os.environ.get("WARD_ENV", "")).strip().lower()
    if effective_ward_env != "staging":
        raise mongo.MongoConfigError(
            f"Backup/restore requires WARD_ENV='staging'; got {effective_ward_env or '<unset>'!r}."
        )

    effective_db = (db_name if db_name is not None else os.environ.get("MONGO_DB_NAME", mongo.STAGING_DB_NAME)).strip()
    if effective_db != mongo.STAGING_DB_NAME:
        raise mongo.MongoConfigError(
            f"Refusing backup/restore against database {effective_db!r}; "
            f"only {mongo.STAGING_DB_NAME!r} is permitted."
        )

    return mongo.resolve_staging_only_mongo_config(
        db_name=effective_db,
        ward_env=effective_ward_env,
        app_env=os.environ.get("APP_ENV"),
        uri=os.environ.get("MONGO_URI") if require_uri else f"mongodb://localhost:27017/{mongo.STAGING_DB_NAME}",
    )


def _ensure_staging_db_handle(db: Any) -> None:
    name = getattr(db, "name", None)
    if name != mongo.STAGING_DB_NAME:
        raise mongo.MongoConfigError(
            f"Refusing database operation on {name!r}; only {mongo.STAGING_DB_NAME!r} is allowed."
        )


def _strip_object_id(doc: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in doc.items() if k != "_id"}


def _serialize_docs(docs: list[dict[str, Any]]) -> bytes:
    payload = json_util.dumps(docs, json_options=_JSON_OPTS, indent=2)
    return (payload + "\n").encode("utf-8")


def _deserialize_docs(raw_bytes: bytes) -> list[dict[str, Any]]:
    decoded = json_util.loads(raw_bytes.decode("utf-8"), json_options=_JSON_OPTS)
    if not isinstance(decoded, list):
        raise BackupError("Collection backup payload must be a JSON array.")
    return decoded


def backup_staging_database(
    db: Any,
    output_dir: Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Exports all 14 staging collections and SHA-256 manifest into output_dir."""
    _ensure_staging_db_handle(db)

    existing = set(db.list_collection_names())
    missing = [c for c in mongo.ALL_COLLECTIONS if c not in existing]
    counts: dict[str, int] = {}
    exported: dict[str, list[dict[str, Any]]] = {}

    for coll in mongo.ALL_COLLECTIONS:
        if coll not in existing:
            counts[coll] = 0
            exported[coll] = []
            continue
        sort_keys = _UPSERT_KEYS.get(coll) or ("_id",)
        sort_spec = [(k, 1) for k in sort_keys]
        docs = list(db[coll].find({}, sort=sort_spec))
        if coll == "counters":
            docs.sort(key=lambda d: str(d.get("_id", "")))
        exported[coll] = docs
        counts[coll] = len(docs)

    summary = {
        "database": db.name,
        "dry_run": dry_run,
        "output_dir": str(output_dir),
        "collections_present": sorted(existing),
        "collections_missing": missing,
        "counts": counts,
        "total_documents": sum(counts.values()),
    }
    if dry_run:
        return summary

    colls_dir = output_dir / "collections"
    colls_dir.mkdir(parents=True, exist_ok=True)
    checksums: dict[str, str] = {}
    for coll, docs in exported.items():
        clean_docs = docs if coll == "counters" else [_strip_object_id(d) for d in docs]
        raw = _serialize_docs(clean_docs)
        rel = f"collections/{coll}.json"
        (output_dir / rel).write_bytes(raw)
        checksums[rel] = _sha256_bytes(raw)

    schemas = mongo.build_collection_schemas()
    indexes = {
        coll: [{"name": idx.document["name"], "key": list(idx.document["key"].items()), "unique": bool(idx.document.get("unique"))} for idx in idx_list]
        for coll, idx_list in mongo.build_collection_indexes().items()
    }
    schema_bytes = json.dumps({"schemas": schemas, "indexes": indexes}, indent=2, sort_keys=True).encode("utf-8")
    (output_dir / "schemas_snapshot.json").write_bytes(schema_bytes)
    checksums["schemas_snapshot.json"] = _sha256_bytes(schema_bytes)

    manifest = {
        "format_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "database": db.name,
        "collections": list(mongo.ALL_COLLECTIONS),
        "collections_missing_at_backup": missing,
        "counts": counts,
        "total_documents": sum(counts.values()),
        "checksums": checksums,
    }
    (output_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    summary["manifest"] = manifest
    return summary


def verify_backup_bundle(backup_dir: Path) -> dict[str, Any]:
    """Verifies backup manifest, SHA-256 checksums, document counts, and $jsonSchema conformance."""
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        raise BackupError(f"Backup manifest missing: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("database") != mongo.STAGING_DB_NAME:
        raise BackupError(
            f"Backup target database must be {mongo.STAGING_DB_NAME!r}, got {manifest.get('database')!r}."
        )

    checksums = manifest.get("checksums") or {}
    counts = manifest.get("counts") or {}
    schemas = mongo.build_collection_schemas()
    documents: dict[str, list[dict[str, Any]]] = {}
    actual_counts: dict[str, int] = {}

    for rel_path, expected_hash in checksums.items():
        file_path = backup_dir / rel_path
        if not file_path.is_file():
            raise BackupError(f"Backup file missing: {rel_path}")
        raw = file_path.read_bytes()
        actual_hash = _sha256_bytes(raw)
        if actual_hash != expected_hash:
            raise BackupError(f"SHA-256 mismatch for {rel_path}: expected {expected_hash}, got {actual_hash}")

    for coll in mongo.ALL_COLLECTIONS:
        rel = f"collections/{coll}.json"
        if rel not in checksums:
            raise BackupError(f"Manifest missing checksum for {rel}")
        docs = _deserialize_docs((backup_dir / rel).read_bytes())
        expected_count = int(counts.get(coll, -1))
        if len(docs) != expected_count:
            raise BackupError(f"Document count mismatch for {coll}: manifest={expected_count}, actual={len(docs)}")

        schema = schemas[coll]
        for idx, doc in enumerate(docs):
            check_doc = doc if coll == "counters" else _strip_object_id(doc)
            try:
                validate_document_against_schema(check_doc, schema, path=f"{coll}[{idx}]")
            except MigrationValidationError as exc:
                raise BackupError(f"Backup schema validation failed for {coll}[{idx}]: {exc}") from exc

        documents[coll] = docs
        actual_counts[coll] = len(docs)

    return {
        "valid": True,
        "database": manifest["database"],
        "created_at": manifest.get("created_at"),
        "counts": actual_counts,
        "total_documents": sum(actual_counts.values()),
        "documents": documents,
    }


def restore_staging_database(
    db: Any,
    backup_dir: Path,
    *,
    apply: bool = False,
    verify_schema: bool = True,
    prune_extras: bool = False,
) -> dict[str, Any]:
    """Restores a verified staging backup into c2_16_wardsense_staging (dry-run by default)."""
    _ensure_staging_db_handle(db)
    verified = verify_backup_bundle(backup_dir)
    if verify_schema:
        verify_target_schema_ready(db)

    if not apply:
        return {
            "database": db.name,
            "dry_run": True,
            "backup_dir": str(backup_dir),
            "counts": verified["counts"],
            "total_documents": verified["total_documents"],
            "prune_extras": prune_extras,
        }

    docs_by_coll = verified["documents"]
    upserted: dict[str, int] = {}
    modified: dict[str, int] = {}
    pruned: dict[str, int] = {}

    for coll in RESTORE_COLLECTION_ORDER:
        key_fields = _UPSERT_KEYS[coll]
        docs = list(docs_by_coll[coll])
        if coll == "work_orders":
            docs.sort(key=lambda d: bool(d.get("is_active_standard_order")))

        c_ups = 0
        c_mod = 0
        retained_keys: list[tuple[Any, ...]] = []
        for doc in docs:
            payload = _strip_object_id(doc)
            if all(k in payload for k in key_fields):
                filter_doc = {k: payload[k] for k in key_fields}
                retained_keys.append(tuple(payload[k] for k in key_fields))
            elif "_id" in doc:
                filter_doc = {"_id": doc["_id"]}
            else:
                raise BackupError(f"Cannot determine unique filter for document in {coll}.")

            res = db[coll].replace_one(filter_doc, payload, upsert=True)
            if getattr(res, "upserted_id", None) is not None:
                c_ups += 1
            elif getattr(res, "modified_count", 0) > 0:
                c_mod += 1

        upserted[coll] = c_ups
        modified[coll] = c_mod

        pruned_count = 0
        if prune_extras:
            allowed_set = set(retained_keys)
            for existing_doc in list(db[coll].find({}, {k: 1 for k in key_fields})):
                if all(k in existing_doc for k in key_fields):
                    ek = tuple(existing_doc[k] for k in key_fields)
                    if ek not in allowed_set:
                        del_res = db[coll].delete_one({k: existing_doc[k] for k in key_fields})
                        pruned_count += int(getattr(del_res, "deleted_count", 0))
        pruned[coll] = pruned_count

    counters_updated = 0
    for c_doc in docs_by_coll["counters"]:
        res = db["counters"].update_one(
            {"_id": c_doc["_id"]},
            {"$max": {"seq": int(c_doc["seq"])}},
            upsert=True,
        )
        if getattr(res, "upserted_id", None) is not None or getattr(res, "modified_count", 0) > 0:
            counters_updated += 1

    post_counts = {coll: int(db[coll].count_documents({})) for coll in mongo.ALL_COLLECTIONS}
    return {
        "database": db.name,
        "dry_run": False,
        "backup_dir": str(backup_dir),
        "upserted": upserted,
        "modified": modified,
        "pruned": pruned,
        "counters_updated": counters_updated,
        "post_restore_counts": post_counts,
        "post_restore_total": sum(post_counts.values()),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Safe backup and restore utility for c2_16_wardsense_staging.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_bak = sub.add_parser("backup", help="Export staging collections to a timestamped backup directory.")
    p_bak.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH)
    p_bak.add_argument("--output-dir", type=Path, default=None)
    p_bak.add_argument("--dry-run", action="store_true", help="Inspect counts without writing backup files.")

    p_ver = sub.add_parser("verify", help="Verify backup SHA-256 checksums, counts, and $jsonSchema offline.")
    p_ver.add_argument("backup_dir", type=Path)

    p_res = sub.add_parser("restore", help="Restore verified backup into c2_16_wardsense_staging (dry-run by default).")
    p_res.add_argument("backup_dir", type=Path)
    p_res.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH)
    p_res.add_argument("--apply", action="store_true", help="Execute live restore writes against staging.")
    p_res.add_argument("--prune-extras", action="store_true", help="Remove staging docs added after the backup snapshot.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "verify":
        report = verify_backup_bundle(args.backup_dir)
        report_out = {k: v for k, v in report.items() if k != "documents"}
        print(json.dumps(report_out, indent=2))
        return 0

    cfg = validate_staging_backup_config(env_file=args.env_file, require_uri=True)
    mgr = mongo.MongoManager(cfg)
    try:
        mgr.ping()
        if args.command == "backup":
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            out_dir = args.output_dir or (DEFAULT_BACKUPS_ROOT / f"staging_{ts}")
            result = backup_staging_database(mgr.db, out_dir, dry_run=args.dry_run)
        else:
            result = restore_staging_database(
                mgr.db,
                args.backup_dir,
                apply=args.apply,
                verify_schema=True,
                prune_extras=args.prune_extras,
            )
    finally:
        mgr.close()

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

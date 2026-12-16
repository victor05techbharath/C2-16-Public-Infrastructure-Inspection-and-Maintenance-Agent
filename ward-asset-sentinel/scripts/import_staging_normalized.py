"""Controlled staging-only JSON-to-MongoDB importer for C2-16 WardSense (Phase 5).

Safety guarantees:
- Strictly targets 'c2_16_wardsense_staging' and explicitly rejects 'c2_16_wardsense'
  or any other database name.
- Requires WARD_ENV=staging before any planning or execution.
- Defaults to --dry-run (requires explicit --apply to write to MongoDB).
- Never deletes existing records or production data; uses idempotent upsert by
  business primary key and monotonic $max updates on counters.
- Hydrates ISO-8601 date strings back into timezone-aware UTC datetime objects
  guided by ward/mongo.py $jsonSchema definitions and validates every document before
  any live database write.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from scripts.migrate_to_mongodb import (  # noqa: E402
    DEFAULT_ENV_PATH,
    MigrationValidationError,
    _UPSERT_KEYS,
    load_env_file,
    parse_utc_datetime,
    validate_document_against_schema,
    verify_target_schema_ready,
)
from ward import mongo  # noqa: E402

DEFAULT_STAGING_DIR = APP_ROOT / "data" / "staging_normalized"
STAGING_IMPORT_ORDER: tuple[str, ...] = (
    "risk_policies",
    "users",
    "areas",
    "assets",
    "inspections",
    "complaints",
    "work_orders",
    "risk_assessments",
    "asset_events",
    "audit_logs",
)
ALL_STAGING_JSON_COLLECTIONS: tuple[str, ...] = STAGING_IMPORT_ORDER + ("counters",)
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")


def _schema_accepts_date(schema: Mapping[str, Any]) -> bool:
    bson_type = schema.get("bsonType")
    if bson_type == "date" or (isinstance(bson_type, list) and "date" in bson_type):
        return True
    for branch in schema.get("oneOf") or ():
        if isinstance(branch, Mapping) and _schema_accepts_date(branch):
            return True
    return False


def hydrate_value_from_schema(value: Any, schema: Mapping[str, Any]) -> Any:
    """Recursively converts ISO-8601 date strings to UTC datetimes according to $jsonSchema."""
    if value is None:
        return None

    if _schema_accepts_date(schema):
        if isinstance(value, (str, datetime)):
            return parse_utc_datetime(value)
        return value

    if isinstance(value, Mapping):
        props = schema.get("properties")
        if not props and "oneOf" in schema:
            for branch in schema["oneOf"]:
                if isinstance(branch, Mapping) and (branch.get("bsonType") == "object" or "properties" in branch):
                    props = branch.get("properties")
                    break
        if props:
            hydrated: dict[str, Any] = {}
            for k, v in value.items():
                sub_schema = props.get(k)
                hydrated[k] = hydrate_value_from_schema(v, sub_schema) if isinstance(sub_schema, Mapping) else (
                    parse_utc_datetime(v) if isinstance(v, str) and _ISO_UTC_RE.match(v) else v
                )
            return hydrated
        return {
            k: (parse_utc_datetime(v) if isinstance(v, str) and _ISO_UTC_RE.match(v) else v)
            for k, v in value.items()
        }

    if isinstance(value, list):
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping):
            return [hydrate_value_from_schema(el, item_schema) for el in value]
        return list(value)

    return value


def enforce_staging_environment(
    environ: Mapping[str, str] | None = None,
    *,
    db_name: str | None = None,
) -> mongo.MongoConfig:
    """Enforces WARD_ENV=staging and strictly limits target database to c2_16_wardsense_staging."""
    return mongo.resolve_staging_only_config(
        environ,
        db_name=db_name,
        operation="staging import",
    )


def load_and_validate_staging_bundle(
    staging_dir: Path = DEFAULT_STAGING_DIR,
) -> dict[str, Any]:
    """Loads Phase 3 normalized JSON collections, hydrates BSON dates, and validates integrity offline."""
    staging_path = Path(staging_dir)
    collections_dir = staging_path / "collections"
    rec_path = staging_path / "reconciliation_report.json"
    val_path = staging_path / "validation_report.json"

    for required in (collections_dir, rec_path, val_path):
        if not required.exists():
            raise MigrationValidationError(f"Missing Phase 3 staging artifact: {required}")

    reconciliation = json.loads(rec_path.read_text(encoding="utf-8"))
    validation_report = json.loads(val_path.read_text(encoding="utf-8"))

    val_meta = validation_report.get("validation") or {}
    if not val_meta.get("mongo_validator_compatible") or val_meta.get("schema_error_count", 0) != 0:
        raise MigrationValidationError(
            "Refusing staging import: Phase 3 validation_report.json did not pass strict schema validation."
        )

    expected_counts = reconciliation.get("normalized_collection_counts")
    if not isinstance(expected_counts, Mapping):
        raise MigrationValidationError("reconciliation_report.json is missing 'normalized_collection_counts'.")

    schemas = mongo.build_collection_schemas()
    documents: dict[str, list[dict[str, Any]]] = {}
    actual_counts: dict[str, int] = {}
    schema_errors: list[dict[str, Any]] = []

    for coll in ALL_STAGING_JSON_COLLECTIONS:
        json_file = collections_dir / f"{coll}.json"
        if not json_file.is_file():
            raise MigrationValidationError(f"Missing normalized collection file: {json_file}")
        raw_docs = json.loads(json_file.read_text(encoding="utf-8"))
        if not isinstance(raw_docs, list):
            raise MigrationValidationError(f"Expected JSON array in {json_file}")

        coll_schema = schemas[coll]
        hydrated_list: list[dict[str, Any]] = []
        for idx, doc in enumerate(raw_docs):
            if not isinstance(doc, Mapping):
                raise MigrationValidationError(f"{coll}.json[{idx}] must be an object.")
            hydrated = hydrate_value_from_schema(doc, coll_schema)
            errs = validate_document_against_schema(hydrated, coll_schema)
            if errs:
                schema_errors.append({"collection": coll, "index": idx, "errors": errs[:5]})
            hydrated_list.append(hydrated)

        documents[coll] = hydrated_list
        actual_counts[coll] = len(hydrated_list)

    if schema_errors:
        raise MigrationValidationError(
            f"Hydrated document schema validation failed ({len(schema_errors)} documents); first={schema_errors[0]}"
        )

    # Reconciliation count parity check
    count_mismatches: dict[str, dict[str, int | None]] = {}
    for coll in ALL_STAGING_JSON_COLLECTIONS:
        exp = expected_counts.get(coll)
        act = actual_counts[coll]
        if exp != act:
            count_mismatches[coll] = {"expected": exp, "actual": act}
    if count_mismatches:
        raise MigrationValidationError(f"Reconciliation count mismatch: {count_mismatches}")

    # Primary key & unique constraint checks (before touching MongoDB)
    key_map: dict[str, str] = {c: _UPSERT_KEYS[c][0] for c in STAGING_IMPORT_ORDER}
    key_map["counters"] = "_id"
    dup_errors: list[str] = []
    id_sets: dict[str, set[str]] = {}
    for coll, pk in key_map.items():
        seen: set[str] = set()
        for doc in documents[coll]:
            val = doc.get(pk)
            if val is None or val == "":
                raise MigrationValidationError(f"Missing primary key {pk!r} in {coll}.")
            sval = str(val)
            if sval in seen:
                dup_errors.append(f"{coll}.{pk}={sval!r}")
            seen.add(sval)
        id_sets[coll] = seen
    if dup_errors:
        raise MigrationValidationError(f"Duplicate primary keys detected: {dup_errors[:10]}")

    username_dups = [k for k, v in Counter(u["username"] for u in documents["users"]).items() if v > 1]
    if username_dups:
        raise MigrationValidationError(f"Duplicate usernames detected: {username_dups[:5]}")

    ward_dups = [k for k, v in Counter(a["ward_code"] for a in documents["areas"]).items() if v > 1]
    if ward_dups:
        raise MigrationValidationError(f"Duplicate ward_codes detected: {ward_dups[:5]}")

    active_wo_counts = Counter(
        w["asset_id"] for w in documents["work_orders"] if w.get("is_active_standard_order") is True
    )
    active_collisions = {k: v for k, v in active_wo_counts.items() if v > 1}
    if active_collisions:
        raise MigrationValidationError(
            f"Multiple active standard work orders for same asset: {active_collisions}"
        )

    # Cross-collection reference integrity check in dependency order
    broken_refs: list[str] = []
    for a in documents["assets"]:
        if a["area_id"] not in id_sets["areas"]:
            broken_refs.append(f"asset {a['asset_id']} -> area {a['area_id']}")
    for insp in documents["inspections"]:
        if insp["asset_id"] not in id_sets["assets"]:
            broken_refs.append(f"inspection {insp['inspection_id']} -> asset {insp['asset_id']}")
        if insp["inspector_id"] not in id_sets["users"]:
            broken_refs.append(f"inspection {insp['inspection_id']} -> user {insp['inspector_id']}")
    for cmp_doc in documents["complaints"]:
        if cmp_doc["citizen_id"] not in id_sets["users"]:
            broken_refs.append(f"complaint {cmp_doc['complaint_id']} -> user {cmp_doc['citizen_id']}")
        if cmp_doc.get("asset_id") and cmp_doc["asset_id"] not in id_sets["assets"]:
            broken_refs.append(f"complaint {cmp_doc['complaint_id']} -> asset {cmp_doc['asset_id']}")
        if cmp_doc.get("duplicate_of_complaint_id") and cmp_doc["duplicate_of_complaint_id"] not in id_sets["complaints"]:
            broken_refs.append(f"complaint {cmp_doc['complaint_id']} -> dup {cmp_doc['duplicate_of_complaint_id']}")
    for wo in documents["work_orders"]:
        if wo["asset_id"] not in id_sets["assets"]:
            broken_refs.append(f"work_order {wo['work_order_id']} -> asset {wo['asset_id']}")
        if wo.get("assignee_id") and wo["assignee_id"] not in id_sets["users"]:
            broken_refs.append(f"work_order {wo['work_order_id']} -> user {wo['assignee_id']}")
        for cid in wo.get("source_complaint_ids") or []:
            if cid not in id_sets["complaints"]:
                broken_refs.append(f"work_order {wo['work_order_id']} -> complaint {cid}")
    for rs in documents["risk_assessments"]:
        if rs["asset_id"] not in id_sets["assets"]:
            broken_refs.append(f"risk_assessment {rs['risk_score_id']} -> asset {rs['asset_id']}")
    for ev in documents["asset_events"]:
        if ev["asset_id"] not in id_sets["assets"]:
            broken_refs.append(f"asset_event {ev['history_id']} -> asset {ev['asset_id']}")
    for aud in documents["audit_logs"]:
        if aud["actor_id"] not in id_sets["users"]:
            broken_refs.append(f"audit_log {aud['audit_id']} -> user {aud['actor_id']}")
    if broken_refs:
        raise MigrationValidationError(f"Broken cross-collection references detected: {broken_refs[:10]}")

    return {
        "staging_dir": str(staging_path),
        "documents": documents,
        "counts": actual_counts,
        "total_documents": sum(actual_counts.values()),
        "reconciliation_reference_date": reconciliation.get("reference_date"),
    }


def apply_staging_import(
    db: Any,
    bundle: Mapping[str, Any],
    *,
    verify_schema: bool = True,
) -> dict[str, Any]:
    """Idempotently upserts validated staging documents into c2_16_wardsense_staging."""
    if getattr(db, "name", None) != mongo.STAGING_DB_NAME:
        raise mongo.MongoConfigError(
            f"Refusing apply_staging_import on database {getattr(db, 'name', None)!r}; "
            f"only {mongo.STAGING_DB_NAME!r} is permitted."
        )

    if verify_schema:
        verify_target_schema_ready(db)

    upserted: dict[str, int] = {}
    modified: dict[str, int] = {}
    unchanged: dict[str, int] = {}

    for coll in STAGING_IMPORT_ORDER:
        key_fields = _UPSERT_KEYS[coll]
        docs = list(bundle["documents"][coll])
        if coll == "work_orders":
            # Write non-active orders before active ones to prevent transient partial-unique-index collisions on re-runs
            docs.sort(key=lambda d: bool(d.get("is_active_standard_order")))

        c_ups = 0
        c_mod = 0
        c_same = 0
        for doc in docs:
            filter_doc = {k: doc[k] for k in key_fields}
            res = db[coll].replace_one(filter_doc, doc, upsert=True)
            if getattr(res, "upserted_id", None) is not None:
                c_ups += 1
            elif getattr(res, "modified_count", 0) > 0:
                c_mod += 1
            else:
                c_same += 1

        upserted[coll] = c_ups
        modified[coll] = c_mod
        unchanged[coll] = c_same

    counters_updated = 0
    for c_doc in bundle["documents"]["counters"]:
        res = db["counters"].update_one(
            {"_id": c_doc["_id"]},
            {"$max": {"seq": int(c_doc["seq"])}},
            upsert=True,
        )
        if getattr(res, "upserted_id", None) is not None or getattr(res, "modified_count", 0) > 0:
            counters_updated += 1

    post_counts: dict[str, int] = {}
    for coll in ALL_STAGING_JSON_COLLECTIONS:
        post_counts[coll] = int(db[coll].count_documents({}))

    return {
        "database": db.name,
        "dry_run": False,
        "upserted": upserted,
        "modified": modified,
        "unchanged": unchanged,
        "counters_updated": counters_updated,
        "post_import_counts": post_counts,
        "post_import_total": sum(post_counts.values()),
    }


def run_staging_import(
    *,
    staging_dir: Path = DEFAULT_STAGING_DIR,
    apply: bool = False,
    db_name: str | None = None,
    environ: Mapping[str, str] | None = None,
    client_factory: Any = None,
) -> dict[str, Any]:
    """Executes staging import preflight (dry-run by default) or controlled idempotent apply."""
    cfg = enforce_staging_environment(environ=environ, db_name=db_name)
    bundle = load_and_validate_staging_bundle(staging_dir)

    summary: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "dry_run": not apply,
        "target_database": cfg.db_name,
        "uri_redacted": mongo.redact_uri(cfg.uri),
        "staging_dir": bundle["staging_dir"],
        "validated_counts": bundle["counts"],
        "validated_total_documents": bundle["total_documents"],
        "reference_date": bundle["reconciliation_reference_date"],
        "hydrated_bson_dates": True,
    }

    if not apply:
        return summary

    with mongo.MongoManager(cfg, client_factory=client_factory) as mgr:
        ping_info = mgr.ping()
        exec_res = apply_staging_import(mgr.db, bundle, verify_schema=True)
    summary["connection"] = {
        "ok": ping_info["ok"],
        "is_replica_set": ping_info["is_replica_set"],
        "db_name": exec_res["database"],
        "target": ping_info["target"],
    }
    summary["execution"] = exec_res
    return summary


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Controlled Phase 5 importer from normalized staging JSON into c2_16_wardsense_staging (dry-run by default)."
    )
    parser.add_argument("--staging-dir", type=Path, default=DEFAULT_STAGING_DIR, help="Path to data/staging_normalized directory.")
    parser.add_argument("--db-name", type=str, default=None, help="Explicit target DB guard check (must be c2_16_wardsense_staging).")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH, help="Optional .env file to load non-overwriting vars.")
    parser.add_argument("--apply", action="store_true", help="Execute live idempotent import into c2_16_wardsense_staging (omit for dry-run).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.env_file:
        load_env_file(args.env_file)
    report = run_staging_import(
        staging_dir=args.staging_dir,
        apply=bool(args.apply),
        db_name=args.db_name,
        environ=os.environ,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

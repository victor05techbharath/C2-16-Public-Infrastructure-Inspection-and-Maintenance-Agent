"""MongoDB infrastructure: configuration, client lifecycle, health checks, schemas, indexes, and transactions.

This module intentionally performs NO network calls or database connections at import time.
Cross-collection referential integrity is enforced at the service/application layer; MongoDB
$jsonSchema validators enforce per-collection document structure and BSON types only.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timezone
import os
import re
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit, urlunsplit

import pymongo
from pymongo import ASCENDING, DESCENDING, GEOSPHERE, TEXT, IndexModel, MongoClient
from pymongo.database import Database
from pymongo.errors import CollectionInvalid, OperationFailure, PyMongoError

DEFAULT_DB_NAME = "c2_16_wardsense"
STAGING_DB_NAME = "c2_16_wardsense_staging"
PROTECTED_PRODUCTION_DB_NAMES = frozenset({"c2_16_wardsense"})
RESERVED_SYSTEM_DB_NAMES = frozenset({"admin", "local", "config"})
VALID_APP_ENVS = frozenset({"development", "staging", "production", "test"})
DEFAULT_TIMEOUT_MS = 5000
DEFAULT_MAX_POOL_SIZE = 20
DEFAULT_CONNECT_TIMEOUT_MS = 5000
DEFAULT_SOCKET_TIMEOUT_MS = 10000
VALID_STORAGE_BACKENDS = frozenset({"sqlite", "mongodb"})

CORE_COLLECTIONS = (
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
)
SUPPORTING_COLLECTIONS = ("risk_policies", "agent_logs", "counters")
ALL_COLLECTIONS = CORE_COLLECTIONS + SUPPORTING_COLLECTIONS


class MongoInfraError(RuntimeError):
    """Base error for MongoDB configuration, connection, index, and transaction failures."""


class MongoConfigError(MongoInfraError):
    """Raised when required MongoDB configuration is missing or invalid."""


class MongoConnectionError(MongoInfraError):
    """Raised when connecting to or pinging MongoDB fails."""


class MongoTransactionError(MongoInfraError):
    """Raised when a multi-document transaction cannot be started or fails."""


class MongoIndexConflictError(MongoInfraError):
    """Raised when an index conflicts with an existing incompatible index specification."""


def redact_uri(uri: str | None) -> str:
    """Masks userinfo credentials in MongoDB connection strings before logging or reporting."""
    if not uri:
        return "<unset>"
    try:
        parts = urlsplit(uri)
        if "@" in parts.netloc:
            _, host = parts.netloc.rsplit("@", 1)
            netloc = f"***:***@{host}"
            return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
        return uri
    except Exception:
        return re.sub(r"://[^/@]+@", "://***:***@", str(uri))


def resolve_app_env(
    app_env: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Resolves application environment ('development', 'staging', 'production', or 'test')."""
    env = os.environ if environ is None else environ
    if app_env is not None and str(app_env).strip() != "":
        raw = str(app_env).strip().lower()
    else:
        ward_val = str(env.get("WARD_ENV") or "").strip().lower()
        app_val = str(env.get("APP_ENV") or "").strip().lower()
        if ward_val and app_val and ward_val != app_val:
            raise MongoConfigError(
                f"Conflicting WARD_ENV={ward_val!r} and APP_ENV={app_val!r}; configure one canonical value."
            )
        raw = ward_val or app_val or "development"
    if raw not in VALID_APP_ENVS:
        raise MongoConfigError(
            f"Unsupported environment={raw!r}. Expected one of: {', '.join(sorted(VALID_APP_ENVS))}."
        )
    return raw


def _extract_uri_db_name(uri: str) -> str | None:
    try:
        parts = urlsplit(uri)
    except Exception:
        return None
    path = (parts.path or "").strip("/")
    if not path:
        return None
    return path.split("/", 1)[0] or None


def _validate_uri_not_placeholder(uri: str) -> None:
    if any(
        token in uri
        for token in (
            "<username>",
            "<password>",
            "<db_username>",
            "<db_password>",
            "<cluster-url>",
            "<staging_user>",
            "<staging_password>",
        )
    ):
        raise MongoConfigError("MONGO_URI still contains placeholder tokens from .env.example.")


@dataclass(frozen=True)
class MongoConfig:
    """Injected or environment-derived MongoDB configuration."""

    uri: str
    db_name: str = DEFAULT_DB_NAME
    server_selection_timeout_ms: int = DEFAULT_TIMEOUT_MS
    max_pool_size: int = DEFAULT_MAX_POOL_SIZE
    connect_timeout_ms: int = DEFAULT_CONNECT_TIMEOUT_MS
    socket_timeout_ms: int = DEFAULT_SOCKET_TIMEOUT_MS
    test_uri: str | None = None
    app_env: str = "development"

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        uri: str | None = None,
        db_name: str | None = None,
        server_selection_timeout_ms: int | str | None = None,
        max_pool_size: int | str | None = None,
        connect_timeout_ms: int | str | None = None,
        socket_timeout_ms: int | str | None = None,
        test_uri: str | None = None,
        use_test_uri: bool = False,
        app_env: str | None = None,
        require_staging_isolation: bool = False,
    ) -> "MongoConfig":
        env = os.environ if environ is None else environ
        resolved_env = resolve_app_env(app_env, environ=env)
        enforce_staging = require_staging_isolation or (resolved_env == "staging")

        resolved_test_uri = (test_uri if test_uri is not None else env.get("MONGO_TEST_URI") or "").strip() or None
        raw_uri = uri if uri is not None else (resolved_test_uri if use_test_uri else env.get("MONGO_URI"))
        resolved_uri = str(raw_uri or "").strip()
        if not resolved_uri:
            key_name = "MONGO_TEST_URI" if use_test_uri else "MONGO_URI"
            raise MongoConfigError(f"{key_name} is not configured.")
        _validate_uri_not_placeholder(resolved_uri)

        default_for_env = STAGING_DB_NAME if enforce_staging else DEFAULT_DB_NAME
        resolved_db = str(db_name if db_name is not None else (env.get("MONGO_DB_NAME") or default_for_env)).strip()
        if not resolved_db:
            raise MongoConfigError("MONGO_DB_NAME must not be empty.")

        if enforce_staging:
            lowered_db = resolved_db.lower()
            if lowered_db in PROTECTED_PRODUCTION_DB_NAMES:
                raise MongoConfigError(
                    f"Refusing staging connection to protected database {resolved_db!r}; "
                    f"use {STAGING_DB_NAME!r} instead."
                )
            if lowered_db in RESERVED_SYSTEM_DB_NAMES:
                raise MongoConfigError(
                    f"Refusing staging connection to reserved MongoDB system database {resolved_db!r}."
                )
            uri_db = _extract_uri_db_name(resolved_uri)
            if uri_db:
                lowered_uri_db = uri_db.lower()
                if lowered_uri_db in PROTECTED_PRODUCTION_DB_NAMES or lowered_uri_db in RESERVED_SYSTEM_DB_NAMES:
                    raise MongoConfigError(
                        f"MONGO_URI path references protected database {uri_db!r}; "
                        f"remove it or set path to /{STAGING_DB_NAME}."
                    )
                if lowered_uri_db != lowered_db:
                    raise MongoConfigError(
                        f"MONGO_URI database path {uri_db!r} does not match MONGO_DB_NAME {resolved_db!r}."
                    )

        def _parse_pos_int(explicit: Any, env_key: str, default_val: int) -> int:
            raw_val = explicit if explicit is not None else (env.get(env_key) or default_val)
            try:
                parsed = int(raw_val)
            except (TypeError, ValueError) as exc:
                raise MongoConfigError(f"{env_key} must be a positive integer.") from exc
            if parsed <= 0:
                raise MongoConfigError(f"{env_key} must be greater than zero.")
            return parsed

        timeout = _parse_pos_int(server_selection_timeout_ms, "MONGO_SERVER_SELECTION_TIMEOUT_MS", DEFAULT_TIMEOUT_MS)
        pool_size = _parse_pos_int(max_pool_size, "MONGO_MAX_POOL_SIZE", DEFAULT_MAX_POOL_SIZE)
        conn_timeout = _parse_pos_int(connect_timeout_ms, "MONGO_CONNECT_TIMEOUT_MS", DEFAULT_CONNECT_TIMEOUT_MS)
        sock_timeout = _parse_pos_int(socket_timeout_ms, "MONGO_SOCKET_TIMEOUT_MS", DEFAULT_SOCKET_TIMEOUT_MS)

        return cls(
            uri=resolved_uri,
            db_name=resolved_db,
            server_selection_timeout_ms=timeout,
            max_pool_size=pool_size,
            connect_timeout_ms=conn_timeout,
            socket_timeout_ms=sock_timeout,
            test_uri=resolved_test_uri,
            app_env=resolved_env,
        )


def resolve_staging_only_config(
    environ: Mapping[str, str] | None = None,
    *,
    uri: str | None = None,
    db_name: str | None = None,
    operation: str = "staging operation",
) -> MongoConfig:
    """
    Strictly resolves MongoConfig for staging-only operations targeting c2_16_wardsense_staging.
    Rejects non-staging WARD_ENV/APP_ENV shell overrides, production/system DBs, URI mismatches,
    and placeholder credentials before any MongoClient is constructed.
    """
    env = os.environ if environ is None else environ
    raw_ward = str(env.get("WARD_ENV") or "").strip().lower()
    raw_app = str(env.get("APP_ENV") or "").strip().lower()

    if raw_ward and raw_ward != "staging":
        raise MongoConfigError(
            f"Refusing {operation} when WARD_ENV={raw_ward!r}; WARD_ENV='staging' is required."
        )
    if raw_app and raw_app != "staging":
        raise MongoConfigError(
            f"Refusing {operation} when APP_ENV={raw_app!r}; APP_ENV='staging' is required."
        )
    if not raw_ward:
        raise MongoConfigError(
            f"Refusing {operation}: WARD_ENV='staging' must be explicitly set."
        )

    app_env = resolve_app_env(environ=env)
    if app_env != "staging":
        raise MongoConfigError(
            f"Refusing {operation}: resolved environment {app_env!r} is not 'staging'."
        )

    requested_db = (db_name if db_name is not None else (env.get("MONGO_DB_NAME") or STAGING_DB_NAME)).strip()
    if requested_db != STAGING_DB_NAME:
        raise MongoConfigError(
            f"Refusing {operation} targeting {requested_db!r}; only {STAGING_DB_NAME!r} is permitted."
        )

    cfg = MongoConfig.from_env(
        env,
        uri=uri,
        db_name=requested_db,
        app_env="staging",
        require_staging_isolation=True,
    )
    if cfg.db_name != STAGING_DB_NAME:
        raise MongoConfigError(
            f"Refusing {operation}: resolved DB {cfg.db_name!r} does not match {STAGING_DB_NAME!r}."
        )
    return cfg


def validate_staging_dry_run_flags(
    environ: Mapping[str, str] | None = None,
    *,
    db_name: str | None = None,
    operation: str = "staging schema dry-run",
) -> None:
    """Validates any explicitly configured staging env/DB/URI settings without requiring credentials when unset."""
    env = os.environ if environ is None else environ
    for key in ("WARD_ENV", "APP_ENV"):
        val = str(env.get(key) or "").strip().lower()
        if val and val != "staging":
            raise MongoConfigError(f"Refusing {operation} when {key}={val!r}; only 'staging' is permitted.")
    explicit_db = db_name if db_name is not None else env.get("MONGO_DB_NAME")
    if explicit_db is not None and str(explicit_db).strip() != STAGING_DB_NAME:
        raise MongoConfigError(
            f"Refusing {operation} targeting {str(explicit_db).strip()!r}; only {STAGING_DB_NAME!r} is permitted."
        )
    raw_uri = str(env.get("MONGO_URI") or "").strip()
    if raw_uri:
        MongoConfig.from_env(
            env,
            db_name=STAGING_DB_NAME,
            app_env="staging",
            require_staging_isolation=True,
        )


def resolve_storage_backend(
    backend: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Resolves and validates STORAGE_BACKEND ('sqlite' default or 'mongodb')."""
    env = os.environ if environ is None else environ
    raw = backend if backend is not None else (env.get("STORAGE_BACKEND") or "sqlite")
    normalized = str(raw).strip().lower()
    if normalized not in VALID_STORAGE_BACKENDS:
        raise MongoConfigError(
            f"Unsupported STORAGE_BACKEND={raw!r}. Expected 'sqlite' or 'mongodb'."
        )
    return normalized


def resolve_scheduler_enabled(
    storage_backend: str,
    explicit: bool | str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Resolves ENABLE_SCHEDULER: defaults True for sqlite, opt-in False for mongodb."""
    if isinstance(explicit, bool):
        return explicit
    env = os.environ if environ is None else environ
    raw = explicit if explicit is not None else env.get("ENABLE_SCHEDULER")
    if raw is None or str(raw).strip() == "":
        return storage_backend == "sqlite"
    token = str(raw).strip().lower()
    if token in ("1", "true", "yes", "on"):
        return True
    if token in ("0", "false", "no", "off"):
        return False
    raise MongoConfigError(f"Unsupported ENABLE_SCHEDULER={raw!r}. Expected '0' or '1'.")


def _geojson_point_schema(*, nullable: bool = False) -> dict[str, Any]:
    point_obj = {
        "bsonType": "object",
        "required": ["type", "coordinates"],
        "properties": {
            "type": {"enum": ["Point"]},
            "coordinates": {
                "bsonType": "array",
                "minItems": 2,
                "maxItems": 2,
                "items": {"bsonType": ["double", "int", "long"]},
            },
        },
    }
    if not nullable:
        return point_obj
    return {
        "oneOf": [
            {"bsonType": "null"},
            point_obj,
        ]
    }


def _string_or_null() -> dict[str, Any]:
    return {"bsonType": ["string", "null"]}


def _date_or_null() -> dict[str, Any]:
    return {"bsonType": ["date", "null"]}


def _string_array() -> dict[str, Any]:
    return {"bsonType": "array", "items": {"bsonType": "string"}}


def _factor_norm_schema() -> dict[str, Any]:
    return {"bsonType": ["double", "int"], "minimum": 0.0, "maximum": 1.0}


def build_collection_schemas() -> dict[str, dict[str, Any]]:
    """Returns MongoDB $jsonSchema validators for all 11 core + 3 supporting collections."""
    return {
        "users": {
            "bsonType": "object",
            "required": [
                "user_id",
                "username",
                "full_name",
                "password_hash",
                "role",
                "status",
                "assigned_area_ids",
                "skills",
                "availability_status",
                "workload_capacity",
                "active_order_count",
                "created_at",
                "updated_at",
            ],
            "properties": {
                "user_id": {"bsonType": "string", "minLength": 1},
                "username": {"bsonType": "string", "minLength": 1},
                "full_name": {"bsonType": "string", "minLength": 1},
                "password_hash": {"bsonType": "string", "minLength": 1},
                "email": _string_or_null(),
                "phone": _string_or_null(),
                "must_change_password": {"bsonType": "bool"},
                "session_version": {"bsonType": ["int", "long"], "minimum": 0},
                "role": {"enum": ["super_admin", "admin", "employee", "technician", "citizen"]},
                "source_role": {
                    "enum": ["citizen", "inspector", "supervisor", "technician", "employee", "admin", "super_admin", "public", None]
                },
                "status": {"enum": ["active", "disabled"]},
                "supervisor_id": _string_or_null(),
                "assigned_area_ids": _string_array(),
                "skills": _string_array(),
                "availability_status": {"enum": ["available", "busy", "off_duty"]},
                "workload_capacity": {"bsonType": ["int", "long"], "minimum": 0},
                "active_order_count": {"bsonType": ["int", "long"], "minimum": 0},
                "created_by": _string_or_null(),
                "created_at": {"bsonType": "date"},
                "updated_at": {"bsonType": "date"},
            },
        },
        "areas": {
            "bsonType": "object",
            "required": [
                "area_id",
                "ward_code",
                "name",
                "center",
                "dispatch_radius_meters",
                "supervisor_ids",
                "technician_ids",
                "active",
                "updated_at",
            ],
            "properties": {
                "area_id": {"bsonType": "string", "minLength": 1},
                "ward_code": {"bsonType": "string", "minLength": 1},
                "name": {"bsonType": "string", "minLength": 1},
                "center": _geojson_point_schema(nullable=False),
                "boundary": {
                    "oneOf": [
                        {"bsonType": "null"},
                        {
                            "bsonType": "object",
                            "required": ["type", "coordinates"],
                            "properties": {
                                "type": {"enum": ["Polygon", "MultiPolygon"]},
                                "coordinates": {"bsonType": "array"},
                            },
                        },
                    ]
                },
                "dispatch_radius_meters": {"bsonType": ["int", "long"], "minimum": 1},
                "supervisor_ids": _string_array(),
                "technician_ids": _string_array(),
                "active": {"bsonType": "bool"},
                "updated_at": {"bsonType": "date"},
            },
        },
        "assets": {
            "bsonType": "object",
            "required": [
                "asset_id",
                "asset_type",
                "poc_deep_focus",
                "asset_name",
                "ward",
                "area_id",
                "location",
                "installed_on",
                "expected_life_years",
                "criticality",
                "exposed_location",
                "location_risk_factor",
                "status",
                "condition_rating",
                "next_inspection_due",
                "latest_risk",
                "open_make_safe_count",
                "created_at",
                "updated_at",
            ],
            "properties": {
                "asset_id": {"bsonType": "string", "minLength": 1},
                "asset_type": {
                    "enum": [
                        "streetlight",
                        "water_pump",
                        "drainage",
                        "road",
                        "public_toilet",
                        "cctv",
                        "park_equipment",
                        "fire_safety",
                    ]
                },
                "poc_deep_focus": {"bsonType": "bool"},
                "asset_name": {"bsonType": "string", "minLength": 1},
                "location_name": {"bsonType": "string"},
                "ward": {"bsonType": "string", "minLength": 1},
                "area_id": {"bsonType": "string", "minLength": 1},
                "location": _geojson_point_schema(nullable=False),
                "installed_on": {"bsonType": "date"},
                "replaced_on": _date_or_null(),
                "expected_life_years": {"bsonType": ["int", "long"], "minimum": 1},
                "criticality": {"bsonType": ["int", "long"], "minimum": 1, "maximum": 5},
                "exposed_location": {"bsonType": "bool"},
                "location_risk_factor": {"bsonType": ["double", "int"], "minimum": 0.0, "maximum": 1.0},
                "status": {"enum": ["active", "under_maintenance", "inactive", "retired"]},
                "condition_rating": {"bsonType": ["int", "long"], "minimum": 1, "maximum": 5},
                "condition_rating_scale": {"bsonType": "string"},
                "last_inspected_at": _date_or_null(),
                "next_inspection_due": {"bsonType": "date"},
                "latest_risk": {
                    "bsonType": "object",
                    "required": [
                        "score",
                        "band",
                        "recurring_failure",
                        "criticality_floor_applied",
                        "calculated_at",
                        "explanation",
                    ],
                    "properties": {
                        "score": {"bsonType": ["int", "long"], "minimum": 0, "maximum": 100},
                        "band": {"enum": ["Low", "Medium", "High", "Critical"]},
                        "recurring_failure": {"bsonType": "bool"},
                        "criticality_floor_applied": {"bsonType": "bool"},
                        "calculated_at": {"bsonType": "date"},
                        "explanation": {"bsonType": "string"},
                    },
                },
                "active_standard_order": {"bsonType": ["object", "null"]},
                "open_make_safe_count": {"bsonType": ["int", "long"], "minimum": 0},
                "created_at": {"bsonType": "date"},
                "updated_at": {"bsonType": "date"},
            },
        },
        "inspections": {
            "bsonType": "object",
            "required": [
                "inspection_id",
                "asset_id",
                "area_id",
                "inspector_id",
                "inspection_date",
                "raw_notes",
                "condition_rating",
                "inspection_status",
                "next_inspection_due",
                "photo_attachment_ids",
                "created_at",
            ],
            "properties": {
                "inspection_id": {"bsonType": "string", "minLength": 1},
                "asset_id": {"bsonType": "string", "minLength": 1},
                "area_id": {"bsonType": "string", "minLength": 1},
                "inspector_id": {"bsonType": "string", "minLength": 1},
                "work_order_id": _string_or_null(),
                "inspection_date": {"bsonType": "date"},
                "raw_notes": {"bsonType": "string"},
                "structured_findings": {"bsonType": ["object", "null"]},
                "condition_rating": {"bsonType": ["int", "long"], "minimum": 1, "maximum": 5},
                "inspection_status": {"enum": ["completed", "follow_up_required"]},
                "next_inspection_due": {"bsonType": "date"},
                "photo_attachment_ids": _string_array(),
                "created_at": {"bsonType": "date"},
            },
        },
        "complaints": {
            "bsonType": "object",
            "required": [
                "complaint_id",
                "citizen_id",
                "description",
                "match_review_required",
                "safety_hazard",
                "photo_attachment_ids",
                "status",
                "reported_at",
            ],
            "properties": {
                "complaint_id": {"bsonType": "string", "minLength": 1},
                "citizen_id": {"bsonType": "string", "minLength": 1},
                "asset_id": _string_or_null(),
                "area_id": _string_or_null(),
                "location_name": {"bsonType": ["string", "null"]},
                "ward": {"bsonType": ["string", "null"]},
                "location": _geojson_point_schema(nullable=True),
                "description": {"bsonType": "string", "minLength": 1},
                "category": _string_or_null(),
                "ai_urgency": {"enum": ["low", "medium", "high", None]},
                "matching_confidence": {"bsonType": ["double", "int", "null"], "minimum": 0.0, "maximum": 1.0},
                "match_review_required": {"bsonType": "bool"},
                "safety_hazard": {"bsonType": "bool"},
                "duplicate_of_complaint_id": _string_or_null(),
                "canonical_complaint_id": _string_or_null(),
                "linked_work_order_id": _string_or_null(),
                "photo_attachment_ids": _string_array(),
                "status": {"enum": ["pending_asset_match", "open", "duplicate", "in_progress", "under_review", "resolved"]},
                "migration_warnings": _string_array(),
                "reported_at": {"bsonType": "date"},
                "resolved_at": _date_or_null(),
            },
        },
        "work_orders": {
            "bsonType": "object",
            "required": [
                "work_order_id",
                "asset_id",
                "area_id",
                "work_order_type",
                "is_active_standard_order",
                "source",
                "source_complaint_ids",
                "priority",
                "risk_score_at_creation",
                "risk_band_at_creation",
                "reason",
                "safety_hazard",
                "escalated",
                "is_overdue",
                "status",
                "progress_updates",
                "verification",
                "rejection_history",
                "created_at",
                "due_date",
            ],
            "properties": {
                "work_order_id": {"bsonType": "string", "minLength": 1},
                "legacy_order_id": {"bsonType": ["int", "long", "null"], "minimum": 1},
                "asset_id": {"bsonType": "string", "minLength": 1},
                "area_id": {"bsonType": "string", "minLength": 1},
                "work_order_type": {
                    "enum": [
                        "preventive_maintenance",
                        "inspection",
                        "complaint_check",
                        "repair",
                        "make_safe",
                        "detailed_inspection",
                        "replacement_assessment",
                    ]
                },
                "is_active_standard_order": {"bsonType": "bool"},
                "source": {"enum": ["scheduler", "complaint", "inspection", "failure", "ai_agent", "safety_exception"]},
                "source_complaint_ids": _string_array(),
                "priority": {"enum": ["Low", "Medium", "High", "Critical"]},
                "risk_score_at_creation": {"bsonType": ["int", "long"], "minimum": 0, "maximum": 100},
                "risk_band_at_creation": {"enum": ["Low", "Medium", "High", "Critical"]},
                "reason": {"bsonType": "string", "minLength": 1},
                "safety_hazard": {"bsonType": "bool"},
                "escalated": {"bsonType": "bool"},
                "is_overdue": {"bsonType": "bool"},
                "status": {"enum": ["queued", "assigned", "in_progress", "partial_blocked", "review", "closed"]},
                "assignee_id": _string_or_null(),
                "supervisor_id": _string_or_null(),
                "assignment_override": {"bsonType": ["object", "null"]},
                "progress_updates": {"bsonType": "array", "items": {"bsonType": "object"}},
                "completion_evidence": {"bsonType": ["object", "null"]},
                "verification": {
                    "bsonType": "object",
                    "required": ["supervisor_approval_required"],
                    "properties": {
                        "supervisor_approval_required": {"bsonType": "bool"},
                        "decision": {"enum": ["approved", "rejected", None]},
                        "verified_by": _string_or_null(),
                        "verified_at": _date_or_null(),
                        "comment": _string_or_null(),
                        "asset_replaced": {"bsonType": "bool"},
                        "asset_retired": {"bsonType": "bool"},
                        "legacy_resolution_evidence_type": _string_or_null(),
                    },
                },
                "rejection_history": {"bsonType": "array", "items": {"bsonType": "object"}},
                "legacy_superseded_open": {"bsonType": "bool"},
                "geo_assignment_mismatch": {"bsonType": "bool"},
                "migration_warnings": _string_array(),
                "created_at": {"bsonType": "date"},
                "due_date": {"bsonType": "date"},
                "resolved_at": _date_or_null(),
            },
        },
        "risk_assessments": {
            "bsonType": "object",
            "required": [
                "risk_score_id",
                "asset_id",
                "trigger_type",
                "calculated_at",
                "risk_score",
                "risk_band",
                "weights_used",
                "factors_norm",
                "recurring_failure_flag",
                "criticality_floor_applied",
                "explanation",
            ],
            "properties": {
                "risk_score_id": {"bsonType": "string", "minLength": 1},
                "asset_id": {"bsonType": "string", "minLength": 1},
                "trigger_type": {
                    "enum": ["scheduled", "complaint", "inspection", "confirmed_failure", "closure", "synthetic_csv", "manual"]
                },
                "calculated_at": {"bsonType": "date"},
                "risk_score": {"bsonType": ["int", "long"], "minimum": 0, "maximum": 100},
                "raw_weighted_score": {"bsonType": ["int", "long"], "minimum": 0, "maximum": 100},
                "risk_band": {"enum": ["Low", "Medium", "High", "Critical"]},
                "weights_used": {"bsonType": "object"},
                "factors_norm": {
                    "bsonType": "object",
                    "required": [
                        "inspection_findings",
                        "previous_failures",
                        "citizen_complaints",
                        "usage_criticality",
                        "asset_age",
                        "maintenance_history",
                        "location_risk",
                    ],
                    "properties": {
                        "inspection_findings": _factor_norm_schema(),
                        "previous_failures": _factor_norm_schema(),
                        "citizen_complaints": _factor_norm_schema(),
                        "usage_criticality": _factor_norm_schema(),
                        "asset_age": _factor_norm_schema(),
                        "maintenance_history": _factor_norm_schema(),
                        "location_risk": _factor_norm_schema(),
                    },
                },
                "recurring_failure_flag": {"bsonType": "bool"},
                "recurring_rule_matched": {"enum": ["rule_a_3_in_6m", "rule_b_2c_1f_30d", "both", "synthetic_label", None]},
                "criticality_floor_applied": {"bsonType": "bool"},
                "explanation": {"bsonType": "string", "minLength": 1},
            },
        },
        "maintenance_history": {
            "bsonType": "object",
            "required": [
                "maintenance_id",
                "asset_id",
                "area_id",
                "record_type",
                "occurred_at",
                "safety_hazard",
                "counts_toward_recurrence",
                "summary",
            ],
            "properties": {
                "maintenance_id": {"bsonType": "string", "minLength": 1},
                "failure_id": _string_or_null(),
                "asset_id": {"bsonType": "string", "minLength": 1},
                "area_id": {"bsonType": "string", "minLength": 1},
                "record_type": {
                    "enum": ["confirmed_failure", "repair", "preventive_maintenance", "make_safe", "replacement", "retirement"]
                },
                "work_order_id": _string_or_null(),
                "occurred_at": {"bsonType": "date"},
                "reported_by": _string_or_null(),
                "confirmed_by": _string_or_null(),
                "source_type": {
                    "enum": [
                        "field_report",
                        "inspection_escalation",
                        "work_order_discovery",
                        "work_order_closure",
                        "seeded_test_scenario",
                        None,
                    ]
                },
                "source_ref_id": _string_or_null(),
                "failure_category": _string_or_null(),
                "severity": {"enum": ["minor", "major", "critical", None]},
                "safety_hazard": {"bsonType": "bool"},
                "failure_status": {"enum": ["open", "resolved", None]},
                "counts_toward_recurrence": {"bsonType": "bool"},
                "resolved_by_work_order_id": _string_or_null(),
                "resolved_at": _date_or_null(),
                "summary": {"bsonType": "string", "minLength": 1},
            },
        },
        "asset_events": {
            "bsonType": "object",
            "required": [
                "history_id",
                "asset_id",
                "area_id",
                "event_type",
                "event_ref",
                "actor_id",
                "actor_name",
                "timestamp",
                "summary",
            ],
            "properties": {
                "history_id": {"bsonType": "string", "minLength": 1},
                "asset_id": {"bsonType": "string", "minLength": 1},
                "area_id": {"bsonType": "string", "minLength": 1},
                "event_type": {
                    "enum": [
                        "registration",
                        "inspection",
                        "complaint",
                        "duplicate_complaint",
                        "failure",
                        "work_order",
                        "progress",
                        "escalation",
                        "verification",
                        "closure",
                        "replacement",
                        "retirement",
                        "risk_update",
                    ]
                },
                "event_ref": {"bsonType": "string", "minLength": 1},
                "actor_id": {"bsonType": "string", "minLength": 1},
                "actor_name": {"bsonType": "string", "minLength": 1},
                "timestamp": {"bsonType": "date"},
                "summary": {"bsonType": "string", "minLength": 1},
            },
        },
        "attachments": {
            "bsonType": "object",
            "required": [
                "attachment_id",
                "storage_key",
                "storage_backend",
                "entity_type",
                "entity_id",
                "asset_id",
                "area_id",
                "photo_role",
                "mime_type",
                "size_bytes",
                "uploaded_by",
                "uploaded_at",
            ],
            "properties": {
                "attachment_id": {"bsonType": "string", "minLength": 1},
                "storage_key": {"bsonType": "string", "minLength": 1},
                "storage_backend": {"enum": ["local_fs", "gridfs", "object_storage"]},
                "entity_type": {"enum": ["complaint", "inspection", "work_order_progress", "work_order_completion"]},
                "entity_id": {"bsonType": "string", "minLength": 1},
                "asset_id": {"bsonType": "string", "minLength": 1},
                "area_id": {"bsonType": "string", "minLength": 1},
                "photo_role": {"enum": ["before_complaint", "inspection", "progress_blocked", "after_completion"]},
                "mime_type": {"bsonType": "string", "minLength": 1},
                "size_bytes": {"bsonType": ["int", "long"], "minimum": 1, "maximum": 6291456},
                "uploaded_by": {"bsonType": "string", "minLength": 1},
                "uploaded_at": {"bsonType": "date"},
            },
        },
        "audit_logs": {
            "bsonType": "object",
            "required": ["audit_id", "actor_id", "action", "target_type", "target_id", "reason", "timestamp"],
            "properties": {
                "audit_id": {"bsonType": "string", "minLength": 1},
                "actor_id": {"bsonType": "string", "minLength": 1},
                "actor_role": _string_or_null(),
                "action": {
                    "enum": [
                        "user_created",
                        "config_updated",
                        "asset_created",
                        "complaint_classified",
                        "duplicate_linked",
                        "manual_asset_linked",
                        "inspection_logged",
                        "failure_confirmed",
                        "risk_recalculated",
                        "work_order_assigned",
                        "priority_overridden",
                        "assignment_overridden",
                        "task_escalated",
                        "resolution_verified",
                        "resolution_rejected",
                        "replacement_approved",
                        "asset_retired",
                    ]
                },
                "target_type": {
                    "enum": ["user", "area", "asset", "complaint", "inspection", "work_order", "risk_policy", "system"]
                },
                "target_id": {"bsonType": "string", "minLength": 1},
                "area_id": _string_or_null(),
                "reason": {"bsonType": "string", "minLength": 1},
                "metadata": {"bsonType": ["object", "null"]},
                "timestamp": {"bsonType": "date"},
            },
        },
        "risk_policies": {
            "bsonType": "object",
            "required": ["policy_id", "version", "weights", "bands", "updated_at"],
            "properties": {
                "policy_id": {"bsonType": "string", "minLength": 1},
                "version": {"bsonType": ["int", "long"], "minimum": 1},
                "complaint_criticality_threshold": {"bsonType": ["int", "long"], "minimum": 1, "maximum": 100},
                "weights": {"bsonType": "object"},
                "bands": {"bsonType": "object"},
                "inspection_intervals_days": {"bsonType": "object"},
                "criticality_floor_types": _string_array(),
                "updated_by": _string_or_null(),
                "updated_by_role": _string_or_null(),
                "updated_at": {"bsonType": "date"},
                "policy_reason": _string_or_null(),
            },
        },
        "agent_logs": {
            "bsonType": "object",
            "required": ["at", "message"],
            "properties": {
                "at": {"bsonType": "date"},
                "message": {"bsonType": "string", "minLength": 1},
                "context": {"bsonType": ["object", "null"]},
            },
        },
        "counters": {
            "bsonType": "object",
            "required": ["_id", "seq"],
            "properties": {
                "_id": {"bsonType": "string", "minLength": 1},
                "seq": {"bsonType": ["int", "long"], "minimum": 0},
            },
        },
    }


def build_collection_indexes() -> dict[str, list[IndexModel]]:
    """Returns PyMongo IndexModel specifications matching MONGODB_DATA_DICTIONARY.md."""
    return {
        "users": [
            IndexModel([("user_id", ASCENDING)], name="uidx_users_user_id", unique=True),
            IndexModel([("username", ASCENDING)], name="uidx_users_username", unique=True),
            IndexModel(
                [("email", ASCENDING)],
                name="uidx_users_email",
                unique=True,
                partialFilterExpression={"email": {"$type": "string"}},
            ),
            IndexModel([("role", ASCENDING), ("status", ASCENDING), ("assigned_area_ids", ASCENDING)], name="idx_users_role_status_areas"),
            IndexModel(
                [("role", ASCENDING), ("skills", ASCENDING), ("availability_status", ASCENDING), ("active_order_count", ASCENDING)],
                name="idx_users_dispatch",
            ),
            IndexModel([("supervisor_id", ASCENDING)], name="idx_users_supervisor"),
        ],
        "areas": [
            IndexModel([("area_id", ASCENDING)], name="uidx_areas_area_id", unique=True),
            IndexModel([("ward_code", ASCENDING)], name="uidx_areas_ward_code", unique=True),
            IndexModel([("center", GEOSPHERE)], name="geo_areas_center"),
            IndexModel([("boundary", GEOSPHERE)], name="geo_areas_boundary", sparse=True),
            IndexModel([("supervisor_ids", ASCENDING)], name="idx_areas_supervisors"),
            IndexModel([("technician_ids", ASCENDING)], name="idx_areas_technicians"),
        ],
        "assets": [
            IndexModel([("asset_id", ASCENDING)], name="uidx_assets_asset_id", unique=True),
            IndexModel([("location", GEOSPHERE)], name="geo_assets_location"),
            IndexModel([("area_id", ASCENDING), ("latest_risk.score", DESCENDING)], name="idx_assets_area_risk"),
            IndexModel([("asset_type", ASCENDING), ("status", ASCENDING), ("latest_risk.band", ASCENDING)], name="idx_assets_type_status_band"),
            IndexModel([("next_inspection_due", ASCENDING), ("status", ASCENDING)], name="idx_assets_due_status"),
            IndexModel([("asset_id", TEXT), ("asset_name", TEXT), ("location_name", TEXT)], name="txt_assets_search"),
        ],
        "inspections": [
            IndexModel([("inspection_id", ASCENDING)], name="uidx_inspections_id", unique=True),
            IndexModel([("asset_id", ASCENDING), ("inspection_date", DESCENDING)], name="idx_inspections_asset_date"),
            IndexModel([("area_id", ASCENDING), ("inspection_date", DESCENDING)], name="idx_inspections_area_date"),
            IndexModel([("inspector_id", ASCENDING), ("inspection_date", DESCENDING)], name="idx_inspections_inspector_date"),
        ],
        "complaints": [
            IndexModel([("complaint_id", ASCENDING)], name="uidx_complaints_id", unique=True),
            IndexModel([("location", GEOSPHERE)], name="geo_complaints_location", sparse=True),
            IndexModel([("citizen_id", ASCENDING), ("reported_at", DESCENDING)], name="idx_complaints_citizen_date"),
            IndexModel([("asset_id", ASCENDING), ("status", ASCENDING), ("reported_at", DESCENDING)], name="idx_complaints_asset_status_date"),
            IndexModel([("area_id", ASCENDING), ("match_review_required", ASCENDING), ("status", ASCENDING)], name="idx_complaints_area_review"),
            IndexModel([("duplicate_of_complaint_id", ASCENDING)], name="idx_complaints_dup_of"),
            IndexModel([("canonical_complaint_id", ASCENDING)], name="idx_complaints_canonical"),
        ],
        "work_orders": [
            IndexModel([("work_order_id", ASCENDING)], name="uidx_work_orders_id", unique=True),
            IndexModel(
                [("asset_id", ASCENDING)],
                name="uidx_work_orders_active_standard_per_asset",
                unique=True,
                partialFilterExpression={"is_active_standard_order": True},
            ),
            IndexModel([("assignee_id", ASCENDING), ("status", ASCENDING), ("due_date", ASCENDING)], name="idx_work_orders_assignee_status_due"),
            IndexModel([("area_id", ASCENDING), ("status", ASCENDING), ("priority", ASCENDING)], name="idx_work_orders_area_status_priority"),
            IndexModel([("status", ASCENDING), ("escalated", DESCENDING), ("due_date", ASCENDING)], name="idx_work_orders_dispatch"),
            IndexModel(
                [("legacy_order_id", ASCENDING)],
                name="uidx_work_orders_legacy_order_id",
                unique=True,
                partialFilterExpression={"legacy_order_id": {"$gt": 0}},
            ),
        ],
        "risk_assessments": [
            IndexModel([("risk_score_id", ASCENDING)], name="uidx_risk_assessments_id", unique=True),
            IndexModel([("asset_id", ASCENDING), ("calculated_at", DESCENDING)], name="idx_risk_assessments_asset_date"),
            IndexModel([("risk_band", ASCENDING), ("calculated_at", DESCENDING)], name="idx_risk_assessments_band_date"),
        ],
        "maintenance_history": [
            IndexModel([("maintenance_id", ASCENDING)], name="uidx_maintenance_history_id", unique=True),
            IndexModel([("failure_id", ASCENDING)], name="uidx_maintenance_history_failure_id", unique=True, sparse=True),
            IndexModel([("asset_id", ASCENDING), ("record_type", ASCENDING), ("occurred_at", DESCENDING)], name="idx_maintenance_asset_type_date"),
            IndexModel([("asset_id", ASCENDING), ("failure_status", ASCENDING)], name="idx_maintenance_asset_failure_status"),
            IndexModel([("area_id", ASCENDING), ("occurred_at", DESCENDING)], name="idx_maintenance_area_date"),
        ],
        "asset_events": [
            IndexModel([("history_id", ASCENDING)], name="uidx_asset_events_history_id", unique=True),
            IndexModel([("asset_id", ASCENDING), ("timestamp", DESCENDING)], name="idx_asset_events_asset_ts"),
            IndexModel([("event_type", ASCENDING), ("timestamp", DESCENDING)], name="idx_asset_events_type_ts"),
            IndexModel([("area_id", ASCENDING), ("timestamp", DESCENDING)], name="idx_asset_events_area_ts"),
        ],
        "attachments": [
            IndexModel([("attachment_id", ASCENDING)], name="uidx_attachments_id", unique=True),
            IndexModel([("storage_key", ASCENDING)], name="uidx_attachments_storage_key", unique=True),
            IndexModel([("entity_type", ASCENDING), ("entity_id", ASCENDING)], name="idx_attachments_entity"),
            IndexModel([("asset_id", ASCENDING), ("uploaded_at", DESCENDING)], name="idx_attachments_asset_date"),
        ],
        "audit_logs": [
            IndexModel([("audit_id", ASCENDING)], name="uidx_audit_logs_id", unique=True),
            IndexModel([("timestamp", DESCENDING)], name="idx_audit_logs_ts"),
            IndexModel([("target_type", ASCENDING), ("target_id", ASCENDING), ("timestamp", DESCENDING)], name="idx_audit_logs_target_ts"),
            IndexModel([("actor_id", ASCENDING), ("timestamp", DESCENDING)], name="idx_audit_logs_actor_ts"),
            IndexModel([("action", ASCENDING), ("timestamp", DESCENDING)], name="idx_audit_logs_action_ts"),
        ],
        "risk_policies": [
            IndexModel([("policy_id", ASCENDING)], name="uidx_risk_policies_id", unique=True),
        ],
        "agent_logs": [
            IndexModel([("at", DESCENDING)], name="idx_agent_logs_at"),
        ],
        "counters": [],
    }


COLLECTION_SCHEMAS = build_collection_schemas()
COLLECTION_INDEXES = build_collection_indexes()


def create_client(
    config: MongoConfig | None = None,
    *,
    uri: str | None = None,
    server_selection_timeout_ms: int | None = None,
    client_factory: Callable[..., MongoClient] | None = None,
) -> MongoClient:
    """Creates a timezone-aware PyMongo client without connecting on module import."""
    cfg = config or MongoConfig.from_env(uri=uri, server_selection_timeout_ms=server_selection_timeout_ms)
    factory = client_factory if client_factory is not None else pymongo.MongoClient
    try:
        return factory(
            cfg.uri,
            serverSelectionTimeoutMS=cfg.server_selection_timeout_ms,
            maxPoolSize=cfg.max_pool_size,
            connectTimeoutMS=cfg.connect_timeout_ms,
            socketTimeoutMS=cfg.socket_timeout_ms,
            tz_aware=True,
            tzinfo=timezone.utc,
        )
    except PyMongoError as exc:
        raise MongoConnectionError(f"Failed to construct MongoClient for {redact_uri(cfg.uri)}: {exc}") from exc


def get_database(
    client: MongoClient,
    config: MongoConfig | None = None,
    *,
    db_name: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Database:
    """Returns a Database handle from an active MongoClient."""
    env = os.environ if environ is None else environ
    app_env = config.app_env if config is not None else resolve_app_env(environ=env)
    default_db = STAGING_DB_NAME if app_env == "staging" else DEFAULT_DB_NAME
    name = db_name or (config.db_name if config else (env.get("MONGO_DB_NAME") or default_db))
    if app_env == "staging" and name.strip().lower() in (PROTECTED_PRODUCTION_DB_NAMES | RESERVED_SYSTEM_DB_NAMES):
        raise MongoConfigError(f"Refusing staging database handle for protected database {name!r}.")
    return client[name]


def close_client(client: MongoClient | None) -> None:
    """Explicitly shuts down a MongoClient if present."""
    if client is not None:
        client.close()


def ping(client: MongoClient, *, uri: str | None = None, db_name: str | None = None) -> dict[str, Any]:
    """Performs an admin ping and checks replica-set topology metadata."""
    try:
        ping_res = client.admin.command("ping")
        if ping_res.get("ok") != 1:
            raise MongoConnectionError(f"Unexpected ping response from {redact_uri(uri)}: {ping_res}")
        hello = client.admin.command("hello")
        set_name = hello.get("setName")
        return {
            "ok": True,
            "ping": ping_res.get("ok"),
            "is_replica_set": bool(set_name),
            "set_name": set_name,
            "db_name": db_name,
            "target": redact_uri(uri) if uri else None,
        }
    except MongoConnectionError:
        raise
    except PyMongoError as exc:
        raise MongoConnectionError(f"MongoDB ping failed for {redact_uri(uri)}: {exc}") from exc


def check_health(client: MongoClient, *, uri: str | None = None, db_name: str | None = None) -> dict[str, Any]:
    """Non-throwing health check wrapper suitable for diagnostics endpoints."""
    try:
        return ping(client, uri=uri, db_name=db_name)
    except MongoInfraError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "is_replica_set": False,
            "set_name": None,
            "db_name": db_name,
            "target": redact_uri(uri) if uri else None,
        }


def init_database(
    db: Database,
    *,
    update_validators: bool = True,
    create_indexes: bool = True,
) -> dict[str, Any]:
    """
    Idempotently initializes all 14 collections, $jsonSchema validators, and indexes.
    Does not insert any synthetic dataset records or demo rows.
    """
    existing = set(db.list_collection_names())
    created_collections: list[str] = []
    updated_collections: list[str] = []
    indexes_ensured: dict[str, list[str]] = {}

    for name in ALL_COLLECTIONS:
        schema = COLLECTION_SCHEMAS[name]
        validator = {"$jsonSchema": schema}
        if name not in existing:
            try:
                db.create_collection(
                    name,
                    validator=validator,
                    validationLevel="strict",
                    validationAction="error",
                )
                created_collections.append(name)
                existing.add(name)
            except CollectionInvalid:
                if update_validators:
                    db.command(
                        {
                            "collMod": name,
                            "validator": validator,
                            "validationLevel": "strict",
                            "validationAction": "error",
                        }
                    )
                    updated_collections.append(name)
        elif update_validators:
            db.command(
                {
                    "collMod": name,
                    "validator": validator,
                    "validationLevel": "strict",
                    "validationAction": "error",
                }
            )
            updated_collections.append(name)

        if create_indexes:
            models = COLLECTION_INDEXES.get(name, [])
            if models:
                try:
                    created_names = db[name].create_indexes(models)
                    indexes_ensured[name] = list(created_names)
                except OperationFailure as exc:
                    if exc.code in (85, 86) or "IndexOptionsConflict" in str(exc) or "already exists" in str(exc):
                        raise MongoIndexConflictError(
                            f"Index conflict on collection '{name}': {exc}"
                        ) from exc
                    raise MongoInfraError(f"Failed creating indexes on '{name}': {exc}") from exc
                except PyMongoError as exc:
                    raise MongoInfraError(f"Failed creating indexes on '{name}': {exc}") from exc
            else:
                indexes_ensured[name] = []

    return {
        "database": db.name,
        "collections": list(ALL_COLLECTIONS),
        "created_collections": created_collections,
        "updated_collections": updated_collections,
        "indexes_ensured": indexes_ensured,
    }


@contextmanager
def transaction(client: MongoClient, *, require_replica_set: bool = True):
    """
    Multi-document ACID transaction context manager for replica-set / Atlas deployments.
    Raises MongoTransactionError if executed against an unsupported standalone deployment.
    """
    if require_replica_set:
        try:
            hello = client.admin.command("hello")
        except PyMongoError as exc:
            raise MongoTransactionError(f"Unable to verify replica-set support before starting transaction: {exc}") from exc
        if not hello.get("setName") and hello.get("msg") != "isdbgrid":
            raise MongoTransactionError(
                "MongoDB multi-document transactions require a replica set or Atlas cluster; standalone deployments are unsupported."
            )

    try:
        with client.start_session() as session:
            try:
                with session.start_transaction():
                    yield session
            except OperationFailure as exc:
                msg = str(exc)
                if exc.code in (20, 263) or "Transaction numbers are only allowed" in msg:
                    raise MongoTransactionError(
                        f"MongoDB deployment does not support multi-document transactions: {exc}"
                    ) from exc
                raise MongoTransactionError(f"MongoDB transaction operation failed: {exc}") from exc
            except PyMongoError as exc:
                raise MongoTransactionError(f"MongoDB transaction failed: {exc}") from exc
    except MongoTransactionError:
        raise
    except PyMongoError as exc:
        raise MongoTransactionError(f"Unable to start MongoDB client session: {exc}") from exc


class MongoManager:
    """Explicit lifecycle manager supporting configuration injection and clean teardown."""

    def __init__(
        self,
        config: MongoConfig | None = None,
        *,
        client_factory: Callable[..., MongoClient] | None = None,
    ):
        self._config = config
        self._client_factory = client_factory
        self._client: MongoClient | None = None

    @property
    def config(self) -> MongoConfig:
        if self._config is None:
            self._config = MongoConfig.from_env()
        return self._config

    @property
    def client(self) -> MongoClient:
        if self._client is None:
            self._client = create_client(self.config, client_factory=self._client_factory)
        return self._client

    @property
    def db(self) -> Database:
        return get_database(self.client, self.config)

    def ping(self) -> dict[str, Any]:
        return ping(self.client, uri=self.config.uri, db_name=self.config.db_name)

    def health_check(self) -> dict[str, Any]:
        return check_health(self.client, uri=self.config.uri, db_name=self.config.db_name)

    def init_database(self, *, update_validators: bool = True, create_indexes: bool = True) -> dict[str, Any]:
        return init_database(self.db, update_validators=update_validators, create_indexes=create_indexes)

    @contextmanager
    def transaction(self, *, require_replica_set: bool = True):
        with transaction(self.client, require_replica_set=require_replica_set) as session:
            yield session

    def close(self) -> None:
        close_client(self._client)
        self._client = None

    def __enter__(self) -> "MongoManager":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def _inspect_user_privileges_readonly(db: Database, staging_db_name: str) -> dict[str, Any]:
    """Inspects authenticated user roles/privileges via connectionStatus without touching protected DBs."""
    try:
        status = db.command({"connectionStatus": 1, "showPrivileges": True})
    except PyMongoError as exc:
        return {"inspected": False, "error": str(exc), "isolated_to_staging_only": None}
    auth_info = status.get("authInfo") or {}
    users = auth_info.get("authenticatedUsers") or []
    roles = auth_info.get("authenticatedUserRoles") or []
    privileges = auth_info.get("authenticatedUserPrivileges") or []

    overbroad_roles: list[dict[str, Any]] = []
    staging_roles: list[dict[str, Any]] = []
    for role_doc in roles:
        role_name = str(role_doc.get("role") or "")
        role_db = str(role_doc.get("db") or "")
        entry = {"role": role_name, "db": role_db}
        if role_db == staging_db_name and role_name in ("readWrite", "dbAdmin", "dbOwner"):
            staging_roles.append(entry)
        elif role_db in PROTECTED_PRODUCTION_DB_NAMES or (
            role_db == "admin" and any(tok in role_name.lower() for tok in ("anydatabase", "atlasadmin", "root", "superuser"))
        ):
            overbroad_roles.append(entry)

    staging_actions: set[str] = set()
    protected_actions: list[dict[str, Any]] = []
    for priv in privileges:
        res = priv.get("resource") or {}
        actions = [str(a) for a in (priv.get("actions") or [])]
        if res.get("db") == staging_db_name:
            staging_actions.update(actions)
        elif res.get("db") in PROTECTED_PRODUCTION_DB_NAMES or res.get("anyResource"):
            protected_actions.append({"resource": res, "actions_count": len(actions)})

    required_ops = {"find", "insert", "update", "remove", "createCollection", "createIndex", "collMod"}
    missing_staging_ops = sorted(required_ops - staging_actions) if privileges else []

    return {
        "inspected": True,
        "authenticated_users": [{"user": u.get("user"), "db": u.get("db")} for u in users],
        "staging_roles": staging_roles,
        "overbroad_or_production_roles": overbroad_roles,
        "protected_resource_privileges": protected_actions,
        "missing_staging_actions": missing_staging_ops,
        "isolated_to_staging_only": bool(staging_roles) and not overbroad_roles and not protected_actions,
    }


def _index_matches_definition(doc: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    """Compares an IndexModel document against live index_information(), including MongoDB native text keys."""
    if bool(current.get("unique", False)) != bool(doc.get("unique", False)):
        return False
    if "partialFilterExpression" in doc and current.get("partialFilterExpression") != doc["partialFilterExpression"]:
        return False
    if "sparse" in doc and bool(current.get("sparse", False)) != bool(doc["sparse"]):
        return False

    expected_keys = list(doc["key"].items())
    current_keys = [tuple(item) for item in (current.get("key") or [])]
    expected_text_fields = {k for k, v in expected_keys if v == TEXT}

    if not expected_text_fields:
        return current_keys == expected_keys

    # Support mock-based unit tests returning the declarative IndexModel key list directly.
    if current_keys == expected_keys:
        return True

    # MongoDB stores TEXT indexes internally using ("_fts", "text") / ("_ftsx", 1) and puts fields in weights.
    if ("_fts", "text") not in current_keys or ("_ftsx", 1) not in current_keys:
        return False
    expected_non_text = [(k, v) for k, v in expected_keys if v != TEXT]
    current_non_text = [item for item in current_keys if item[0] not in ("_fts", "_ftsx")]
    if current_non_text != expected_non_text:
        return False

    weights = current.get("weights")
    if not isinstance(weights, Mapping) or set(weights.keys()) != expected_text_fields:
        return False
    if "weights" in doc and dict(weights) != dict(doc["weights"]):
        return False
    if "default_language" in doc and current.get("default_language") != doc["default_language"]:
        return False
    return True


def _inspect_staging_schema_readiness_readonly(db: Database) -> dict[str, Any]:
    """Read-only check comparing live staging collections/indexes against ward/mongo.py definitions."""
    try:
        existing_col_info = {info["name"]: info for info in db.list_collections()}
    except PyMongoError as exc:
        return {"inspected": False, "error": str(exc), "init_database_safe_to_run": None}
    missing_collections = [c for c in ALL_COLLECTIONS if c not in existing_col_info]
    existing_expected = [c for c in ALL_COLLECTIONS if c in existing_col_info]

    validator_mismatches: list[str] = []
    index_conflicts: list[dict[str, Any]] = []
    missing_indexes: dict[str, list[str]] = {}

    for col in existing_expected:
        opts = existing_col_info[col].get("options") or {}
        expected_validator = {"$jsonSchema": COLLECTION_SCHEMAS[col]}
        if (
            opts.get("validator") != expected_validator
            or opts.get("validationLevel") != "strict"
            or opts.get("validationAction") != "error"
        ):
            validator_mismatches.append(col)

        existing_idx = db[col].index_information()
        for model in COLLECTION_INDEXES.get(col, []):
            doc = model.document
            idx_name = doc["name"]
            if idx_name not in existing_idx:
                missing_indexes.setdefault(col, []).append(idx_name)
                continue
            current = existing_idx[idx_name]
            if not _index_matches_definition(doc, current):
                index_conflicts.append({"collection": col, "index": idx_name})

    return {
        "inspected": True,
        "database": db.name,
        "existing_collections": sorted(existing_col_info.keys()),
        "missing_collections": missing_collections,
        "validator_mismatches": validator_mismatches,
        "missing_indexes": missing_indexes,
        "index_conflicts": index_conflicts,
        "init_database_safe_to_run": not index_conflicts,
        "expected_collections_total": len(ALL_COLLECTIONS),
        "expected_non_id_indexes_total": sum(len(v) for v in COLLECTION_INDEXES.values()),
    }


def audit_staging_target(
    environ: Mapping[str, str] | None = None,
    *,
    perform_live_checks: bool = False,
    client_factory: Callable[..., MongoClient] | None = None,
) -> dict[str, Any]:
    """
    Performs a strictly non-mutating staging configuration & Atlas preflight safety audit.
    Never creates collections/indexes, never writes documents, and never touches c2_16_wardsense.
    """
    env = os.environ if environ is None else environ
    backend = resolve_storage_backend(environ=env)
    scheduler_enabled = resolve_scheduler_enabled(backend, environ=env)
    app_env = resolve_app_env(environ=env)

    report: dict[str, Any] = {
        "read_only": True,
        "app_env": app_env,
        "storage_backend": backend,
        "scheduler_enabled": scheduler_enabled,
        "intended_staging_db": STAGING_DB_NAME,
        "protected_databases": sorted(PROTECTED_PRODUCTION_DB_NAMES),
        "expected_collections_total": len(ALL_COLLECTIONS),
        "expected_non_id_indexes_total": sum(len(v) for v in COLLECTION_INDEXES.values()),
        "config_valid_for_staging": False,
        "effective_db_name": None,
        "uri_redacted": "<unset>",
        "isolation_enforced": True,
        "config_error": None,
        "live_checks_performed": False,
        "connection": None,
        "transactions_supported": None,
        "privileges": None,
        "schema_readiness": None,
    }

    try:
        cfg = MongoConfig.from_env(env, app_env="staging", require_staging_isolation=True)
    except MongoConfigError as exc:
        report["config_error"] = str(exc)
        return report

    report["config_valid_for_staging"] = True
    report["effective_db_name"] = cfg.db_name
    report["uri_redacted"] = redact_uri(cfg.uri)

    if not perform_live_checks:
        return report

    report["live_checks_performed"] = True
    try:
        with MongoManager(cfg, client_factory=client_factory) as mgr:
            ping_info = mgr.ping()
            hello = mgr.client.admin.command("hello")
            tx_supported = bool(ping_info.get("is_replica_set") or hello.get("msg") == "isdbgrid") and (
                hello.get("logicalSessionTimeoutMinutes") is not None or ping_info.get("is_replica_set")
            )
            report["connection"] = ping_info
            report["transactions_supported"] = bool(tx_supported)
            report["privileges"] = _inspect_user_privileges_readonly(mgr.db, cfg.db_name)
            report["schema_readiness"] = _inspect_staging_schema_readiness_readonly(mgr.db)
    except (MongoInfraError, PyMongoError) as exc:
        report["connection"] = {"ok": False, "error": str(exc), "db_name": cfg.db_name, "target": report["uri_redacted"]}
        report["transactions_supported"] = False

    return report

"""Standalone scheduled preventive-maintenance planning runner for MongoDB deployments.

Replaces in-process Gunicorn background scheduler threads (`ENABLE_SCHEDULER=0`) with a
single externally triggered job guarded by a bounded MongoDB lease lock (`counters`).
Fails closed on wrong database/environment and never calls external LLMs unless explicitly enabled.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping
import uuid

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from scripts.migrate_to_mongodb import load_env_file  # noqa: E402
from ward import agent, mongo, service  # noqa: E402
from ward.agent_mongo import MongoAgentCoordinator  # noqa: E402
from ward.repositories import CounterRepo  # noqa: E402
from ward.workflow_mongo import MongoWorkflowService  # noqa: E402

LOCK_ID = "LOCK::planning_cycle"
DEFAULT_LEASE_SECONDS = 300
MIN_LEASE_SECONDS = 10
MAX_LEASE_SECONDS = 3600


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def resolve_runner_config(
    environ: Mapping[str, str] | None = None,
    *,
    db_name: str | None = None,
    allow_production: bool = False,
) -> mongo.MongoConfig:
    """Resolves MongoConfig while failing closed on wrong backend, wrong DB, or unsafe environment."""
    env = os.environ if environ is None else environ
    backend = mongo.resolve_storage_backend(environ=env)
    if backend != "mongodb":
        raise mongo.MongoConfigError(
            f"Scheduled MongoDB planning runner requires STORAGE_BACKEND='mongodb' (got {backend!r})."
        )

    app_env = mongo.resolve_app_env(environ=env)
    if app_env == "staging":
        return mongo.resolve_staging_only_config(
            env,
            db_name=db_name,
            operation="scheduled planning cycle",
        )

    if app_env == "production":
        if not allow_production:
            raise mongo.MongoConfigError(
                "Refusing scheduled planning cycle in production without explicit --allow-production."
            )
        return mongo.MongoConfig.from_env(env, db_name=db_name, app_env="production")

    # Non-production / non-staging test or local environments must never target protected production DB
    cfg = mongo.MongoConfig.from_env(env, db_name=db_name, app_env=app_env)
    if cfg.db_name.lower() in mongo.PROTECTED_PRODUCTION_DB_NAMES:
        raise mongo.MongoConfigError(
            f"Refusing scheduled planning cycle targeting protected database {cfg.db_name!r} in {app_env!r} environment."
        )
    return cfg


def acquire_planning_lock(
    db: Any,
    *,
    owner_token: str,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: datetime | None = None,
) -> bool:
    """Atomically acquires the distributed planning lease lock using bounded expiry and owner token."""
    if isinstance(lease_seconds, bool) or not (MIN_LEASE_SECONDS <= int(lease_seconds) <= MAX_LEASE_SECONDS):
        raise ValueError(f"lease_seconds must be between {MIN_LEASE_SECONDS} and {MAX_LEASE_SECONDS}.")
    clean_token = str(owner_token or "").strip()
    if not clean_token:
        raise ValueError("owner_token must not be empty.")

    now_dt = now or _utc_now()
    expires_dt = now_dt + timedelta(seconds=int(lease_seconds))
    counters = db["counters"]

    update_doc = {
        "$set": {
            "seq": 1,
            "owner_token": clean_token,
            "acquired_at": now_dt,
            "expires_at": expires_dt,
            "released_at": None,
        }
    }
    claim_filter = {
        "_id": LOCK_ID,
        "$or": [
            {"seq": 0},
            {"expires_at": {"$lte": now_dt}},
            {"expires_at": None},
        ],
    }
    claimed = counters.find_one_and_update(
        claim_filter,
        update_doc,
        return_document=ReturnDocument.AFTER,
    )
    if claimed is not None:
        return True

    if counters.find_one({"_id": LOCK_ID}) is not None:
        return False

    try:
        counters.insert_one(
            {
                "_id": LOCK_ID,
                "seq": 1,
                "owner_token": clean_token,
                "acquired_at": now_dt,
                "expires_at": expires_dt,
                "released_at": None,
            }
        )
        return True
    except DuplicateKeyError:
        retried = counters.find_one_and_update(
            claim_filter,
            update_doc,
            return_document=ReturnDocument.AFTER,
        )
        return retried is not None


def release_planning_lock(
    db: Any,
    *,
    owner_token: str,
    now: datetime | None = None,
) -> bool:
    """Releases the planning lease lock ONLY if still owned by owner_token."""
    now_dt = now or _utc_now()
    res = db["counters"].find_one_and_update(
        {"_id": LOCK_ID, "owner_token": owner_token, "seq": 1},
        {
            "$set": {
                "seq": 0,
                "owner_token": None,
                "expires_at": None,
                "released_at": now_dt,
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    return res is not None


def run_scheduled_planning_cycle(
    *,
    db: Any | None = None,
    tx_factory: Any | None = None,
    environ: Mapping[str, str] | None = None,
    db_name: str | None = None,
    allow_production: bool = False,
    apply: bool = False,
    with_ai: bool = False,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    owner_token: str | None = None,
    now: datetime | None = None,
    client_factory: Any | None = None,
    model_caller: Any | None = None,
) -> dict[str, Any]:
    """Executes one lock-protected MongoDB preventive-maintenance planning cycle (dry-run by default)."""
    token = owner_token or uuid.uuid4().hex
    actor = {
        "user_id": "SYSTEM_SCHEDULER",
        "username": "scheduler",
        "name": "Scheduled Planner",
        "role": "super_admin",
    }

    def _run_dry(target_db_ref: Any, target_label: str) -> dict[str, Any]:
        wf = MongoWorkflowService(target_db_ref, CounterRepo(target_db_ref), tx_factory=None)
        res = wf.run_deterministic_planning_cycle(actor=actor, source="scheduler", dry_run=True)
        return {
            "status": "dry_run",
            "dry_run": True,
            "acquired": False,
            "target_db": target_label,
            "owner_token": token,
            "result": res,
        }

    if db is not None:
        target_label = getattr(db, "name", None) or "injected"
        if not apply:
            return _run_dry(db, target_label)
        return _execute_under_lock(
            db,
            tx_factory=tx_factory,
            owner_token=token,
            lease_seconds=lease_seconds,
            now=now,
            actor=actor,
            with_ai=with_ai,
            model_caller=model_caller,
            target_db=target_label,
        )

    cfg = resolve_runner_config(environ, db_name=db_name, allow_production=allow_production)
    with mongo.MongoManager(cfg, client_factory=client_factory) as mgr:
        ping_info = mgr.ping()
        if not ping_info.get("ok"):
            raise mongo.MongoConnectionError("MongoDB connectivity ping failed before scheduled planning cycle.")
        if not apply:
            return _run_dry(mgr.db, cfg.db_name)
        return _execute_under_lock(
            mgr.db,
            tx_factory=mgr.transaction,
            owner_token=token,
            lease_seconds=lease_seconds,
            now=now,
            actor=actor,
            with_ai=with_ai,
            model_caller=model_caller,
            target_db=cfg.db_name,
        )


def _record_execution_audit(
    db: Any,
    counters: CounterRepo,
    *,
    owner_token: str,
    status: str,
    summary: str,
    metadata: dict[str, Any],
    now_dt: datetime,
) -> None:
    aud_id, _ = counters.next_business_id("AUD", 5)
    log_id, log_seq = counters.next_business_id("LOG", 5)
    try:
        db["audit_logs"].insert_one(
            {
                "audit_id": aud_id,
                "actor_id": "SYSTEM_SCHEDULER",
                "actor_role": "system",
                "action": "risk_recalculated",
                "target_type": "system",
                "target_id": "PLANNING_CYCLE",
                "area_id": None,
                "reason": str(summary)[:400],
                "metadata": {"status": status, "owner_token": owner_token[:12], **metadata},
                "timestamp": now_dt,
            }
        )
    except Exception:
        pass
    try:
        db["agent_logs"].insert_one(
            {
                "agent_log_id": log_id,
                "legacy_agent_log_id": log_seq,
                "at": now_dt,
                "message": f"Scheduled planning cycle ({status}): {summary}"[:600],
                "context": {"source": "scheduled_runner", "status": status},
            }
        )
    except Exception:
        pass


def _execute_under_lock(
    db: Any,
    *,
    tx_factory: Any | None,
    owner_token: str,
    lease_seconds: int,
    now: datetime | None,
    actor: dict[str, Any],
    with_ai: bool,
    model_caller: Any | None,
    target_db: str,
) -> dict[str, Any]:
    now_dt = now or _utc_now()
    counters = CounterRepo(db)
    if not acquire_planning_lock(db, owner_token=owner_token, lease_seconds=lease_seconds, now=now_dt):
        _record_execution_audit(
            db,
            counters,
            owner_token=owner_token,
            status="skipped_locked",
            summary="Skipped overlapping scheduled planning run because lease lock is active.",
            metadata={"target_db": target_db},
            now_dt=now_dt,
        )
        return {
            "status": "skipped_locked",
            "acquired": False,
            "target_db": target_db,
            "owner_token": owner_token,
        }

    try:
        wf = MongoWorkflowService(db, counters, tx_factory=tx_factory)
        if with_ai and (model_caller is not None or agent.available()):
            coord = MongoAgentCoordinator(
                db,
                counters,
                tx_factory=tx_factory,
                workflow_service=wf,
                model_caller=model_caller,
            )
            result = coord.plan_all_for_user(actor=actor, rounds=6)
        else:
            result = wf.run_deterministic_planning_cycle(actor=actor, source="scheduler")
            result["actions"] = []
            result["fallback_used"] = False

        _record_execution_audit(
            db,
            counters,
            owner_token=owner_token,
            status="completed",
            summary=str(result.get("summary") or "Deterministic planning cycle completed."),
            metadata={
                "target_db": target_db,
                "created": int(result.get("created") or 0),
                "updated": int(result.get("updated") or 0),
                "dispatched": int(result.get("dispatched") or 0),
                "with_ai": bool(with_ai),
            },
            now_dt=_utc_now(),
        )
        return {
            "status": "completed",
            "acquired": True,
            "target_db": target_db,
            "owner_token": owner_token,
            "result": result,
        }
    except Exception as exc:
        _record_execution_audit(
            db,
            counters,
            owner_token=owner_token,
            status="failed",
            summary=f"Scheduled planning cycle failed ({type(exc).__name__}).",
            metadata={"target_db": target_db, "error_type": type(exc).__name__},
            now_dt=_utc_now(),
        )
        raise
    finally:
        release_planning_lock(db, owner_token=owner_token)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run one lease-locked MongoDB preventive-maintenance planning cycle.")
    parser.add_argument("--db-name", default=None, help="Explicit MongoDB database override (validated against env guardrails).")
    parser.add_argument("--lease-seconds", type=int, default=DEFAULT_LEASE_SECONDS, help="Distributed lock TTL in seconds (10..3600).")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Default read-only preview mode (no work orders or locks mutated).")
    mode.add_argument("--apply", action="store_true", help="Acquire lease lock and persist planning updates to MongoDB.")
    parser.add_argument("--with-ai", action="store_true", help="Optionally invoke bounded LLM planner after deterministic rules when API keys exist.")
    parser.add_argument("--allow-production", action="store_true", help="Explicit safeguard flag required if WARD_ENV=production.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_env_file()
    args = parse_args(argv)
    out = run_scheduled_planning_cycle(
        db_name=args.db_name,
        allow_production=args.allow_production,
        apply=bool(args.apply),
        with_ai=args.with_ai,
        lease_seconds=args.lease_seconds,
    )
    print(json.dumps(out, indent=2, default=str))
    return 0 if out.get("status") in ("completed", "skipped_locked", "dry_run") else 1


if __name__ == "__main__":
    raise SystemExit(main())

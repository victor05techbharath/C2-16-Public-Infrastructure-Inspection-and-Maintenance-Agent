"""Administrative CLI and API-free helper for provisioning a Super Admin account.

Never hardcodes a public Super Admin password; passwords must be supplied explicitly
by an authorized operator via interactive prompt, environment variable, or explicit call.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import getpass
import os
from pathlib import Path

from werkzeug.security import generate_password_hash

from . import db, mongo, service
from .repositories import CounterRepo, UserRepo

ROOT = Path(__file__).resolve().parent.parent


def provision_super_admin_sqlite(
    db_path: str | Path,
    *,
    username: str,
    name: str,
    password: str,
) -> dict[str, str | int]:
    """Creates or upgrades an administrative SQLite Super Admin without hardcoding defaults."""
    clean_u = str(username or "").strip().lower()[:30]
    clean_n = str(name or "").strip()[:60]
    raw_pw = str(password or "")
    if not clean_u:
        raise service.Refused("Username is required.")
    if not clean_n:
        raise service.Refused("Display name is required.")
    if len(raw_pw) < 12:
        raise service.Refused("Super Admin password must be at least 12 characters.")

    db.init(str(db_path))
    con = db.connect(str(db_path))
    try:
        existing = con.execute("SELECT id, role FROM users WHERE username=?", (clean_u,)).fetchone()
        pw_hash = generate_password_hash(raw_pw)
        if existing:
            con.execute(
                "UPDATE users SET name=?, password_hash=?, role='super_admin', team=NULL WHERE id=?",
                (clean_n, pw_hash, existing["id"]),
            )
            uid = existing["id"]
        else:
            uid = con.execute(
                "INSERT INTO users(username, name, password_hash, role, team) VALUES(?,?,?,?,NULL)",
                (clean_u, clean_n, pw_hash, "super_admin"),
            ).lastrowid
        con.commit()
        return {"id": uid, "username": clean_u, "name": clean_n, "role": "super_admin"}
    finally:
        con.close()


def provision_super_admin_mongo(
    mongo_db: object,
    *,
    username: str,
    name: str,
    password: str,
    tx_factory=None,
) -> dict[str, object]:
    """Creates or promotes a MongoDB Super Admin using explicit operator credentials."""
    clean_u = str(username or "").strip().lower()[:30]
    clean_n = str(name or "").strip()[:60]
    raw_pw = str(password or "")
    if not clean_u:
        raise service.Refused("Username is required.")
    if not clean_n:
        raise service.Refused("Display name is required.")
    if len(raw_pw) < 12:
        raise service.Refused("Super Admin password must be at least 12 characters.")

    users = mongo_db["users"]  # type: ignore[index]
    audit = mongo_db["audit_logs"]  # type: ignore[index]
    counters = CounterRepo(mongo_db)
    existing = users.find_one({"username": clean_u})
    now_dt = datetime.now(timezone.utc)
    if existing:
        aud_id, _ = counters.next_business_id("AUD", 5)
        user_updates = {
            "full_name": clean_n,
            "password_hash": generate_password_hash(raw_pw),
            "role": "super_admin",
            "source_role": "super_admin",
            "status": "active",
            "assigned_area_ids": ["ALL"],
            "legacy_team_name": None,
            "updated_at": now_dt,
        }
        audit_doc = {
            "audit_id": aud_id,
            "actor_id": "SYSTEM_CLI",
            "actor_role": "system",
            "action": "user_created",
            "target_type": "user",
            "target_id": existing["user_id"],
            "area_id": None,
            "reason": "Super Admin provisioned via administrative CLI.",
            "metadata": {"username": clean_u, "role": "super_admin"},
            "timestamp": now_dt,
        }
        if tx_factory is not None:
            with tx_factory() as session:
                kw = {"session": session} if session is not None else {}
                users.update_one({"user_id": existing["user_id"]}, {"$set": user_updates}, **kw)
                audit.insert_one(audit_doc, **kw)
        else:
            prior_fields = {k: existing.get(k) for k in user_updates if k in existing}
            users.update_one({"user_id": existing["user_id"]}, {"$set": user_updates})
            try:
                audit.insert_one(audit_doc)
            except Exception:
                if prior_fields:
                    users.update_one({"user_id": existing["user_id"]}, {"$set": prior_fields})
                raise
        return {
            "id": existing.get("legacy_user_id") or existing["user_id"],
            "user_id": existing["user_id"],
            "username": clean_u,
            "name": clean_n,
            "role": "super_admin",
        }

    repo = UserRepo(mongo_db, counters, tx_factory=tx_factory)
    return repo.create_user(
        username=clean_u,
        name=clean_n,
        password=raw_pw,
        role="super_admin",
        created_by="SYSTEM_CLI",
        actor_role="super_admin",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision a WardSense Super Admin account.")
    parser.add_argument("--username", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--password-env", help="Environment variable holding the Super Admin password.")
    parser.add_argument("--backend", choices=["sqlite", "mongodb"], default=None)
    args = parser.parse_args(argv)

    pw = os.environ.get(args.password_env, "") if args.password_env else getpass.getpass("Super Admin password (min 12 chars): ")
    backend = mongo.resolve_storage_backend(args.backend)
    if backend == "sqlite":
        data_dir = Path(os.environ.get("DATA_DIR") or ROOT / "data")
        data_dir.mkdir(parents=True, exist_ok=True)
        out = provision_super_admin_sqlite(
            data_dir / "ward.db",
            username=args.username,
            name=args.name,
            password=pw,
        )
        print(f"Provisioned SQLite super_admin: {out['username']} (id={out['id']})")
        return 0

    cfg = mongo.MongoConfig.from_env()
    with mongo.MongoManager(cfg) as mgr:
        out = provision_super_admin_mongo(
            mgr.db,
            username=args.username,
            name=args.name,
            password=pw,
            tx_factory=mgr.transaction,
        )
        print(f"Provisioned MongoDB super_admin: {out['username']} (user_id={out['user_id']})")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

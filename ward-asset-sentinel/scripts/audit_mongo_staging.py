"""Read-only MongoDB Atlas staging configuration & isolation audit utility.

Safety guarantees:
- Strictly read-only: NEVER creates collections/indexes, writes records, or modifies validators.
- NEVER connects to MongoDB unless --live is explicitly passed.
- NEVER touches c2_16_wardsense; staging isolation refuses protected DB names.
- NEVER prints or logs connection strings, passwords, or secrets.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from scripts.migrate_to_mongodb import load_env_file  # noqa: E402
from ward import mongo  # noqa: E402


def _check_gitignore(app_root: Path) -> dict[str, Any]:
    candidates = [".env", ".env.staging", ".env.local", ".env.example", ".env.staging.example"]
    ignored_status: dict[str, bool] = {}
    for rel in candidates:
        res = subprocess.run(
            ["git", "check-ignore", "-q", rel],
            cwd=str(app_root),
            capture_output=True,
            text=True,
            check=False,
        )
        ignored_status[rel] = res.returncode == 0
    return {
        "env_files_ignored": all(ignored_status[k] for k in (".env", ".env.staging", ".env.local")),
        "examples_tracked_allowed": not ignored_status[".env.example"] and not ignored_status[".env.staging.example"],
        "details": ignored_status,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only WardSense MongoDB Atlas staging configuration audit.")
    parser.add_argument("--live", action="store_true", help="Run read-only ping, hello, privilege, and schema checks against configured staging URI.")
    parser.add_argument("--env-file", type=Path, default=APP_ROOT / ".env", help="Optional .env path to inspect (loaded without printing values).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    loaded_keys = load_env_file(args.env_file) if args.env_file else []

    audit = mongo.audit_staging_target(os.environ, perform_live_checks=bool(args.live))
    payload = {
        "env_file_exists": bool(args.env_file and args.env_file.is_file()),
        "env_keys_loaded_from_file": loaded_keys,
        "gitignore": _check_gitignore(APP_ROOT),
        "audit": audit,
    }
    print(json.dumps(payload, indent=2))
    if not audit["config_valid_for_staging"]:
        return 1
    if args.live:
        conn = audit.get("connection") or {}
        if not conn.get("ok"):
            return 1
        priv = audit.get("privileges") or {}
        if priv.get("isolated_to_staging_only") is False:
            return 1
        sched = audit.get("schema_readiness") or {}
        if sched.get("init_database_safe_to_run") is False:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

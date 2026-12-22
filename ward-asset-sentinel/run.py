import argparse
import os
from pathlib import Path

from seed import seed
from ward import db
from ward.app import close_app_storage, create_app, start_scheduler


def _load_env(env_file_path: str | Path | None = None, *, override: bool = False):
    raw_target = env_file_path or os.environ.get("WARD_ENV_FILE", "").strip()
    env_file = Path(raw_target) if raw_target else Path(__file__).with_name(".env")
    if not env_file.is_absolute():
        env_file = Path(__file__).with_name(str(env_file))
    if not env_file.is_file():
        if raw_target:
            raise RuntimeError(f"Requested environment file does not exist: {env_file.name}")
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if override:
            os.environ[key] = val
        else:
            os.environ.setdefault(key, val)


def verify_and_describe_storage(app):
    """Verifies database connectivity for the active backend and returns an accurate startup banner."""
    backend = app.config["STORAGE_BACKEND"]
    if backend == "sqlite":
        con = db.connect(app.config["DB"])
        try:
            seed(con)
            con.execute("SELECT 1").fetchone()
            con.commit()
        finally:
            con.close()
        return f"Storage backend: sqlite (verified db={Path(app.config['DB']).name})."

    mgr = app.extensions["mongo"]
    info = mgr.ping()
    if not info.get("ok"):
        raise RuntimeError("MongoDB connectivity check failed.")
    return f"Storage backend: mongodb (verified target={info['target']}, db={info['db_name']}, operational=ready)."


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="WardSense — Ward Asset Sentinel")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument(
        "--staging",
        action="store_true",
        help="Load .env.staging.local (or WARD_ENV_FILE) instead of .env so local SQLite/prod .env stay untouched.",
    )
    args = parser.parse_args()

    if args.staging:
        env_path = os.environ.get("WARD_ENV_FILE", "").strip() or ".env.staging.local"
        _load_env(env_path, override=True)
        os.environ.setdefault("WARD_ENV", "staging")
        os.environ.setdefault("APP_ENV", "staging")
        os.environ.setdefault("STORAGE_BACKEND", "mongodb")
        from ward import mongo
        mongo.resolve_staging_only_config(operation="run.py --staging startup")
    else:
        _load_env()

    app = create_app()
    banner = verify_and_describe_storage(app)
    start_scheduler(app)
    sched_state = "active" if app.config.get("SCHEDULER_ACTIVE") else "disabled"
    print(f"{banner} Scheduler: {sched_state}.")
    print(f"Open http://localhost:{args.port}")
    try:
        app.run(host=args.host, port=args.port, threaded=True)
    finally:
        close_app_storage(app)

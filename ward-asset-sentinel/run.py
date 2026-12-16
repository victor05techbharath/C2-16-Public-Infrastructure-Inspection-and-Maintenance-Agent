import argparse
import os
from pathlib import Path

from seed import seed
from ward import db
from ward.app import close_app_storage, create_app, start_scheduler


def _load_env():
    env_file = Path(__file__).with_name(".env")
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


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
    _load_env()
    parser = argparse.ArgumentParser(description="WardSense — Ward Asset Sentinel")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    args = parser.parse_args()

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

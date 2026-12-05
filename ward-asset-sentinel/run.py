import argparse
import os
from pathlib import Path

from seed import seed
from ward import db
from ward.app import create_app, start_scheduler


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


_load_env()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="WardSense — Ward Asset Sentinel")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    args = parser.parse_args()

    app = create_app()
    con = db.connect(app.config["DB"])
    seed(con)
    con.commit()
    con.close()
    start_scheduler(app)
    print(f"Open http://localhost:{args.port}")
    app.run(host=args.host, port=args.port, threaded=True)

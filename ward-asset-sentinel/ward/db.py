from datetime import datetime, timezone
import sqlite3
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql").read_text()


def connect(path):
    con = sqlite3.connect(path, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


def _upgrade_users_role_constraint(con):
    row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
    if not row or "super_admin" in (row["sql"] or ""):
        return
    con.execute("PRAGMA foreign_keys = OFF")
    con.executescript(
        """
        BEGIN;
        CREATE TABLE users_new(
          id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT NOT NULL, password_hash TEXT NOT NULL,
          role TEXT NOT NULL CHECK(role IN ('public','employee','technician','admin','super_admin')), team TEXT REFERENCES teams(name));
        INSERT INTO users_new(id, username, name, password_hash, role, team)
          SELECT id, username, name, password_hash, role, team FROM users;
        DROP TABLE users;
        ALTER TABLE users_new RENAME TO users;
        COMMIT;
        """
    )
    con.execute("PRAGMA foreign_keys = ON")


def init(path):
    con = connect(path)
    con.executescript(SCHEMA)
    _upgrade_users_role_constraint(con)
    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    con.execute(
        "INSERT OR IGNORE INTO risk_policies(policy_id, version, complaint_criticality_threshold, updated_by, updated_by_role, updated_at, reason) "
        "VALUES('POLICY-DEFAULT', 1, 60, 'SYSTEM', 'system', ?, 'Default complaint criticality policy.')",
        (now_iso,),
    )
    con.commit()
    con.close()

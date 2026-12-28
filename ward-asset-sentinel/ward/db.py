from datetime import datetime, timezone
import os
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


def _upgrade_users_auth_columns(con):
    cols = {r[1] for r in con.execute("PRAGMA table_info(users)")}
    for col_name, ddl in (
        ("email", "ALTER TABLE users ADD COLUMN email TEXT"),
        ("phone", "ALTER TABLE users ADD COLUMN phone TEXT"),
        ("is_active", "ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1"),
        ("must_change_password", "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"),
        ("session_version", "ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0"),
    ):
        if col_name not in cols:
            con.execute(ddl)
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS uidx_users_email_sqlite ON users(LOWER(email)) WHERE email IS NOT NULL")


def _upgrade_complaints_location_columns(con):
    row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='complaints'").fetchone()
    if row and "asset_id TEXT NOT NULL" in (row["sql"] or ""):
        con.execute("PRAGMA foreign_keys = OFF")
        con.executescript(
            """
            BEGIN;
            CREATE TABLE complaints_new(
              id INTEGER PRIMARY KEY, asset_id TEXT REFERENCES assets(id), user_id INTEGER REFERENCES users(id),
              text TEXT NOT NULL, photo TEXT, lat REAL, lng REAL, created_on TEXT NOT NULL, resolved_on TEXT,
              ai_category TEXT, ai_urgency TEXT, reported_address TEXT, issue_category TEXT);
            INSERT INTO complaints_new(id, asset_id, user_id, text, photo, lat, lng, created_on, resolved_on, ai_category, ai_urgency)
              SELECT id, asset_id, user_id, text, photo, lat, lng, created_on, resolved_on, ai_category, ai_urgency FROM complaints;
            DROP TABLE complaints;
            ALTER TABLE complaints_new RENAME TO complaints;
            COMMIT;
            """
        )
        con.execute("PRAGMA foreign_keys = ON")
    cols = {r[1] for r in con.execute("PRAGMA table_info(complaints)")}
    for col_name, ddl in (
        ("reported_address", "ALTER TABLE complaints ADD COLUMN reported_address TEXT"),
        ("issue_category", "ALTER TABLE complaints ADD COLUMN issue_category TEXT"),
    ):
        if col_name not in cols:
            con.execute(ddl)


def init(path):
    con = connect(path)
    con.executescript(SCHEMA)
    _upgrade_users_role_constraint(con)
    _upgrade_users_auth_columns(con)
    _upgrade_complaints_location_columns(con)
    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    con.execute(
        "INSERT OR IGNORE INTO risk_policies(policy_id, version, complaint_criticality_threshold, updated_by, updated_by_role, updated_at, reason) "
        "VALUES('POLICY-DEFAULT', 1, 60, 'SYSTEM', 'system', ?, 'Default complaint criticality policy.')",
        (now_iso,),
    )
    defaults = {
        "ai_sim_mode": "ok",
        "ai_model": os.environ.get("AI_MODEL", "gemini-3.5-flash-lite"),
        "ai_auto_triage": "1",
        "ai_photo_check": "1",
        "ward_label": "WardSense · Smart Ward",
        "map_lat": "12.9716",
        "map_lng": "77.5946",
        "map_zoom": "14",
        "map_theme": "dark",
    }
    for k, v in defaults.items():
        con.execute("INSERT OR IGNORE INTO app_settings(key,value) VALUES(?,?)", (k, v))
    con.commit()
    con.close()

import os
import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql").read_text()


def connect(path):
    con = sqlite3.connect(path, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


def init(path):
    con = connect(path)
    con.executescript(SCHEMA)
    # Migrate existing SQLite databases safely without losing data
    row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
    if row and "'super_admin'" not in row[0]:
        con.execute("PRAGMA foreign_keys = OFF")
        con.executescript(
            "CREATE TABLE users_new("
            "id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT NOT NULL, password_hash TEXT NOT NULL, "
            "role TEXT NOT NULL CHECK(role IN ('public','employee','technician','admin','super_admin')), team TEXT REFERENCES teams(name));"
            "INSERT INTO users_new SELECT id,username,name,password_hash,role,team FROM users;"
            "DROP TABLE users;"
            "ALTER TABLE users_new RENAME TO users;"
        )
        con.execute("PRAGMA foreign_keys = ON")
    cols = {r[1] for r in con.execute("PRAGMA table_info(complaints)")}
    if "severity" not in cols:
        con.execute("ALTER TABLE complaints ADD COLUMN severity INTEGER NOT NULL DEFAULT 5 CHECK(severity BETWEEN 1 AND 10)")
    if not con.execute("SELECT 1 FROM risk_policies").fetchone():
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        con.execute("INSERT INTO risk_policies(version,threshold,changed_by,changed_at,note) VALUES(1,7,'Super Admin',?,'Initial policy')", (now,))
        con.execute("INSERT INTO audit_log(at,who,what) VALUES(?,?,?)", (now, "Super Admin", "Created risk policy v1 (critical threshold 7)"))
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

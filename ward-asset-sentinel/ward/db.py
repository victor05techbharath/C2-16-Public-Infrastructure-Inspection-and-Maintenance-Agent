import sqlite3
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql").read_text()


def connect(path):
    con = sqlite3.connect(path, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


def migrate(con):
    """Safely adds new columns/indexes to existing databases without altering existing rows."""
    cols = {r["name"] for r in con.execute("PRAGMA table_info(users)")}
    additions = [
        ("email", "TEXT"),
        ("phone", "TEXT"),
        ("is_active", "INTEGER NOT NULL DEFAULT 1"),
        ("must_change_password", "INTEGER NOT NULL DEFAULT 0"),
        ("created_at", "TEXT"),
    ]
    for col, col_type in additions:
        if col not in cols:
            con.execute(f"ALTER TABLE users ADD COLUMN {col} {col_type}")
    con.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS users_email_unique "
        "ON users(LOWER(email)) WHERE email IS NOT NULL AND email <> ''"
    )


def init(path):
    con = connect(path)
    con.executescript(SCHEMA)
    migrate(con)
    con.commit()
    con.close()

CREATE TABLE IF NOT EXISTS teams(name TEXT PRIMARY KEY, skill TEXT NOT NULL, capacity INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT NOT NULL, password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('public','employee','technician','admin')), team TEXT REFERENCES teams(name),
  email TEXT, phone TEXT, is_active INTEGER NOT NULL DEFAULT 1,
  must_change_password INTEGER NOT NULL DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS assets(
  id TEXT PRIMARY KEY, type TEXT NOT NULL, name TEXT NOT NULL, place TEXT NOT NULL,
  map_x INTEGER NOT NULL, map_y INTEGER NOT NULL, installed_on TEXT NOT NULL, replaced_on TEXT,
  criticality INTEGER NOT NULL CHECK(criticality BETWEEN 1 AND 5), exposed INTEGER NOT NULL DEFAULT 0,
  condition INTEGER NOT NULL CHECK(condition BETWEEN 1 AND 5), last_inspected TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(id), on_date TEXT NOT NULL,
  kind TEXT NOT NULL, text TEXT NOT NULL, actor TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS complaints(
  id INTEGER PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(id), user_id INTEGER REFERENCES users(id),
  text TEXT NOT NULL, photo TEXT, lat REAL, lng REAL, created_on TEXT NOT NULL, resolved_on TEXT,
  ai_category TEXT, ai_urgency TEXT);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(id), kind TEXT NOT NULL, reason TEXT NOT NULL,
  source TEXT NOT NULL, due_on TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('queued','assigned','review','closed')),
  team TEXT REFERENCES teams(name), note TEXT, photo TEXT, ai_check TEXT, escalated INTEGER NOT NULL DEFAULT 0,
  created_on TEXT NOT NULL, closed_on TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_order_per_asset ON orders(asset_id) WHERE status <> 'closed';
CREATE TABLE IF NOT EXISTS agent_log(id INTEGER PRIMARY KEY, at TEXT NOT NULL, message TEXT NOT NULL);

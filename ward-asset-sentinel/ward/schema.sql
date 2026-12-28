CREATE TABLE IF NOT EXISTS teams(name TEXT PRIMARY KEY, skill TEXT NOT NULL, capacity INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT NOT NULL, password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('public','employee','technician','admin','super_admin')), team TEXT REFERENCES teams(name),
  email TEXT, phone TEXT, is_active INTEGER NOT NULL DEFAULT 1, must_change_password INTEGER NOT NULL DEFAULT 0,
  session_version INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS assets(
  id TEXT PRIMARY KEY, type TEXT NOT NULL, name TEXT NOT NULL, place TEXT NOT NULL,
  map_x INTEGER NOT NULL, map_y INTEGER NOT NULL, installed_on TEXT NOT NULL, replaced_on TEXT,
  criticality INTEGER NOT NULL CHECK(criticality BETWEEN 1 AND 5), exposed INTEGER NOT NULL DEFAULT 0,
  condition INTEGER NOT NULL CHECK(condition BETWEEN 1 AND 5), last_inspected TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(id), on_date TEXT NOT NULL,
  kind TEXT NOT NULL, text TEXT NOT NULL, actor TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS complaints(
  id INTEGER PRIMARY KEY, asset_id TEXT REFERENCES assets(id), user_id INTEGER REFERENCES users(id),
  text TEXT NOT NULL, photo TEXT, lat REAL, lng REAL, created_on TEXT NOT NULL, resolved_on TEXT,
  ai_category TEXT, ai_urgency TEXT, reported_address TEXT, issue_category TEXT);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(id), kind TEXT NOT NULL, reason TEXT NOT NULL,
  source TEXT NOT NULL, due_on TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('queued','assigned','review','closed')),
  team TEXT REFERENCES teams(name), note TEXT, photo TEXT, ai_check TEXT, escalated INTEGER NOT NULL DEFAULT 0,
  created_on TEXT NOT NULL, closed_on TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_order_per_asset ON orders(asset_id) WHERE status <> 'closed';
CREATE TABLE IF NOT EXISTS agent_log(id INTEGER PRIMARY KEY, at TEXT NOT NULL, message TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS risk_policies(
  policy_id TEXT PRIMARY KEY,
  version INTEGER NOT NULL CHECK(version >= 1),
  complaint_criticality_threshold INTEGER NOT NULL CHECK(complaint_criticality_threshold BETWEEN 1 AND 100),
  updated_by TEXT,
  updated_by_role TEXT,
  updated_at TEXT NOT NULL,
  reason TEXT);
CREATE TABLE IF NOT EXISTS policy_audit(
  id INTEGER PRIMARY KEY,
  policy_id TEXT NOT NULL,
  previous_threshold INTEGER NOT NULL,
  new_threshold INTEGER NOT NULL,
  previous_version INTEGER NOT NULL,
  new_version INTEGER NOT NULL,
  actor_id TEXT NOT NULL,
  actor_role TEXT NOT NULL,
  reason TEXT,
  changed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS app_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings_audit(id INTEGER PRIMARY KEY, at TEXT NOT NULL, who TEXT NOT NULL, what TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chat_history(
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  role TEXT NOT NULL,
  text TEXT NOT NULL,
  actions_json TEXT,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS geo_reverse_cache(
  coord_key TEXT PRIMARY KEY,
  payload_json TEXT NOT NULL,
  expires_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS geo_rate_limits(
  name TEXT PRIMARY KEY,
  next_allowed_ms INTEGER NOT NULL);

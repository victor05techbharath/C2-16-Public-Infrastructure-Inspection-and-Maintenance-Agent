# Deployment Architecture & Security Verification

## 1. Deployment Artifacts Reviewed & Hardened

| Artifact | Purpose | Key Configuration Verified |
|---|---|---|
| `ward-asset-sentinel/wsgi.py` | WSGI application entrypoint | Exports `app = create_app()` cleanly without starting SQLite background scheduler threads on import in multi-worker environments. |
| `ward-asset-sentinel/gunicorn.conf.py` | Production/staging Gunicorn server config | `worker_class = "gthread"`, `workers` defaults to `WEB_CONCURRENCY=1` (overridable via env), `threads = 4`, `timeout = 120`, `graceful_timeout = 30`. Uses explicitly provisioned shared `SECRET_KEY`. |
| `ward-asset-sentinel/Dockerfile` | Multi-stage Node 22 + Python 3.11 container image | Stage 1 builds `static/app.js` + `static/app.css` via `npm ci --include=dev && npm run build`; Stage 2 runs non-root `appuser`, sets `HTTPS=1`, `TRUST_PROXY=1`, `STORAGE_BACKEND=mongodb`, `ENABLE_SCHEDULER=0`, and copies `static/app.js`, `static/app.css`, and `static/app.js.LEGAL.txt`. |
| `render.yaml` | Render staging blueprint | Uses `pip install -r requirements.txt && npm ci --include=dev && npm run build`, `gunicorn -c gunicorn.conf.py wsgi:app`, `healthCheckPath: /api/health`, `WARD_ENV=staging`, `MONGO_DB_NAME=c2_16_wardsense_staging`, `HTTPS=1`, `TRUST_PROXY=1`, `generateValue: true` for `SECRET_KEY`, and `sync: false` for secret env vars. |
| `docs/DEPLOYMENT.md` | Deployment reference guide | Documents dev/staging/prod env vars, ephemeral `/tmp/ward-data` constraints, and least-privilege Atlas accounts. |

---

## 2. Security Controls Verified (`ward/app.py` & `.gitignore`)

### Reverse Proxy, TLS & Session Cookies
- **`ProxyFix` Support (`ward/app.py`):** Enabled automatically when `HTTPS=1` or `TRUST_PROXY=1` (`ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1, x_prefix=1)`), ensuring accurate client IP logging (`failed_logins` brute-force throttling) and HTTPS scheme detection behind Render/load balancers.
- **Session Cookie Hardening:** `SESSION_COOKIE_HTTPONLY=True`, `SESSION_COOKIE_SAMESITE="Lax"`, `SESSION_COOKIE_SECURE=(HTTPS == "1")`.
- **Shared `SECRET_KEY` Safety:** Deployment config mandates explicit `SECRET_KEY` (`render.yaml` `generateValue: true`); local `DATA_DIR/secret.key` is created atomically (`os.O_CREAT | os.O_EXCL`, `0o600`).

### Request & Header Protections
- **CSRF Guard (`before_request`):** All mutating requests (`POST`, `PATCH`, `DELETE`, `PUT`) require `X-Ward: 1` header.
- **Security Headers (`after_request`):**
  - `X-Content-Type-Options: nosniff`
  - Strict `Content-Security-Policy` permitting `'self'`, OpenStreetMap tiles (`https://tile.openstreetmap.org`), and Google Fonts; blocking arbitrary third-party script execution.
  - `Cache-Control: no-store` on all `/api/*` endpoints.
- **Upload Safety (`save_photo` / `/api/photos/<name>`):** Validates 6 MB `MAX_CONTENT_LENGTH`, re-encodes images through Pillow JPEG, sanitizes paths via `Path(name).name`, and enforces role/ownership checks before serving photos.
- **Ephemeral Upload Storage Note:** On Render / stateless containers without a persistent disk mount, `DATA_DIR=/tmp/ward-data` is **ephemeral**; locally saved upload photos do not survive container restarts or redeployments (MongoDB GridFS/object storage is required for durable media persistence).

### Health & Readiness Endpoints
- `GET /api/health/live` -> Lightweight process liveness check (`200`, no DB call).
- `GET /api/health/ready` & `GET /api/health` -> Database-backed readiness probe (`200` on success, `503` without leaking URIs/passwords/hostnames on DB failure).

### Credential & Repository Hygiene
- `.gitignore` excludes `.env`, `data/`, `backups/`, `node_modules/`, `__pycache__/`, and `*.db`/`*.sqlite`.
- Secret template variables appear only as placeholders in `.env.example`, `.env.staging.example`, and `render.yaml` (`sync: false`).

---

## 3. Verification Boundaries (Honest Status)
- **Verified locally (offline / Flask test client):** Gunicorn/WSGI config syntax, `ProxyFix`, `SESSION_COOKIE_HTTPONLY`, `SESSION_COOKIE_SECURE`, security headers, `/api/health`, `/api/health/live`, `/api/health/ready`, frontend `npm run build` & `npm test`.
- **Not verified live yet:** Live Docker container execution in a hosted daemon, live Render deploy, and multi-restart persistence on a remote Render URL (not yet deployed).

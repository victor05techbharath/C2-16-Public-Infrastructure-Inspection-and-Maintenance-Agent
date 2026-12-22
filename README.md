# C2-16 WardSense — Public Infrastructure Inspection and Maintenance Agent

Agentic AI-powered municipal asset monitoring, deterministic 100-point risk scoring, complaint triage, Leaflet/OpenStreetMap GIS mapping, consolidated 8-stage work-order lifecycle, and role-aware operational AI assistant.

- **Documentation Entry Point:** Start with [docs/README_FIRST.md](docs/README_FIRST.md).
- **Application Directory:** `ward-asset-sentinel/`
- **Shared Staging Environment Guide:** [docs/SHARED_MONGODB_SETUP.md](docs/SHARED_MONGODB_SETUP.md)
- **Mentor Demonstration Guide:** [docs/MENTOR_DEMO_GUIDE.md](docs/MENTOR_DEMO_GUIDE.md)
- **Verification & Security Status:** [docs/RELEASE_VERIFICATION_REPORT.md](docs/RELEASE_VERIFICATION_REPORT.md) and [docs/SECURITY_STATUS.md](docs/SECURITY_STATUS.md)

## Quick Start

```bash
cd ward-asset-sentinel
pip install -r requirements.txt

# 1. Local SQLite development mode (default)
python run.py --host 127.0.0.1 --port 5000

# 2. Shared non-production MongoDB staging mode (using gitignored .env.staging.local)
cp .env.staging.local.example .env.staging.local   # fill in least-privilege wardsense_staging_app credentials
python run.py --staging --host 127.0.0.1 --port 5000
```

> **Security & Data Note:** Never commit `.env` or `.env.staging.local`, and never delete `data/` if local inspection/complaint history or local `uploads/` must be retained. Operator and Super Admin credentials must be provisioned explicitly rather than hardcoded in documentation.

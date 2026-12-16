"""Production WSGI entry point for WardSense (Gunicorn / container deployments).

Usage:
    gunicorn -c gunicorn.conf.py wsgi:app
"""
from __future__ import annotations

from run import _load_env
from ward.app import create_app

_load_env()
app = create_app()

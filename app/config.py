"""Runtime configuration for OpenKefu.

Every value can be overridden with an environment variable so the same image
can run in development and in production without code changes.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

DATA_DIR = Path(os.getenv("KEFU_DATA_DIR", BASE_DIR / "data")).resolve()
DB_PATH = Path(os.getenv("KEFU_DB_PATH", DATA_DIR / "openkefu.db"))
UPLOAD_DIR = Path(os.getenv("KEFU_UPLOAD_DIR", DATA_DIR / "uploads"))
SECRET_FILE = DATA_DIR / "secret.key"

HOST = os.getenv("KEFU_HOST", "127.0.0.1")
PORT = int(os.getenv("KEFU_PORT", "8000"))

# How long a login token stays valid (seconds).
TOKEN_TTL = int(os.getenv("KEFU_TOKEN_TTL", str(12 * 3600)))
# Maximum size of a single uploaded file (bytes).
MAX_UPLOAD = int(os.getenv("KEFU_MAX_UPLOAD_MB", "5")) * 1024 * 1024
# Seed credentials, only used the very first time the database is created.
SEED_ADMIN_USER = os.getenv("KEFU_ADMIN_USER", "admin")
SEED_ADMIN_PASSWORD = os.getenv("KEFU_ADMIN_PASSWORD", "admin123")
SEED_AGENT_USER = os.getenv("KEFU_AGENT_USER", "kefu01")
SEED_AGENT_PASSWORD = os.getenv("KEFU_AGENT_PASSWORD", "kefu123")
# Set to "1" to hide the demo credentials printed by the seeder.
QUIET_SEED = os.getenv("KEFU_QUIET", "0") == "1"


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

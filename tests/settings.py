"""The real settings, with what the tests need. The database is a real PostgreSQL 18."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

os.environ.setdefault("DESK_SECRET_KEY", "only-for-tests")
os.environ.setdefault("DESK_DB_HOST", "127.0.0.1")
os.environ.setdefault("DESK_DB_PORT", "5440")
os.environ.setdefault("DESK_DB_USER", "postgres")
os.environ.setdefault("DESK_DB_PASSWORD", "only-for-tests")
os.environ.setdefault("DESK_COMPANY_DIR", str(ROOT / "tests/company"))
os.environ.setdefault("DESK_RUNBOOKS_DIR", str(ROOT / "tests/runbooks"))

from accessops.settings import *  # noqa: E402, F403

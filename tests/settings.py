"""The real settings of the pages, with what the tests need. The database is a real PostgreSQL."""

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
os.environ.setdefault("DESK_SIGN_IN_URL", "https://login.test.example/realms/test")
os.environ.setdefault("DESK_OIDC_CLIENT_SECRET", "only-for-tests")
os.environ.setdefault("DESK_ALERT_TOKEN", "only-for-tests")

from accessops.web.settings import *  # noqa: E402, F403

# The style sheets are collected when the image is built. The tests ask for pages.
STATIC_ROOT = str(BASE_DIR / "web" / "static")  # noqa: F405
STORAGES["staticfiles"] = {  # noqa: F405
    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
}

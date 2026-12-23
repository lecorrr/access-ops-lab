"""Django's settings, read from the environment once and checked. A missing value stops the
process with a message that names the variable."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from accessops import __version__, logs

BASE_DIR = Path(__file__).resolve().parent


def required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise ImproperlyConfigured(f"{name} is not set")
    return value


def flag(name: str, default: bool) -> bool:
    value = os.environ.get(name, "true" if default else "false").lower()
    if value not in {"true", "false"}:
        raise ImproperlyConfigured(f"{name} must be true or false, got '{value}'")
    return value == "true"


def folder(name: str) -> Path:
    path = Path(required(name))
    if not path.is_dir():
        raise ImproperlyConfigured(f"{name}: {path} is not a folder")
    return path


VERSION = __version__
SECRET_KEY = required("DESK_SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS = os.environ.get("DESK_HOSTS", "localhost,127.0.0.1").split(",")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accessops.registers",
    "accessops.web",
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("DESK_DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("DESK_DB_PORT", "5432"),
        "NAME": os.environ.get("DESK_DB_NAME", "accessops"),
        "USER": os.environ.get("DESK_DB_USER", "accessops_app"),
        "PASSWORD": required("DESK_DB_PASSWORD"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        # A page that waits for minutes helps nobody, and a migration must not queue everyone.
        "OPTIONS": {
            "connect_timeout": 5,
            "options": "-c statement_timeout=15000 -c lock_timeout=5000",
        },
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "registers.DeskUser"

LANGUAGE_CODE = "uk"
TIME_ZONE = "Europe/Kyiv"
USE_I18N = True
USE_TZ = True

# Where the register, the HR table and the runbooks are.
COMPANY_DIR = folder("DESK_COMPANY_DIR")
RUNBOOKS_DIR = folder("DESK_RUNBOOKS_DIR")

LOGGING = logs.configuration(service=os.environ.get("DESK_SERVICE", "accessops"))

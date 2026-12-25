#!/usr/bin/env python3
"""Write .env with fresh random secrets, or add what a new version needs.

A value that is already there is never changed: the databases keep the passwords they were
created with. Needs nothing but Python, so it runs before anything is installed.
"""

import base64
import os
import secrets
import sys
from collections.abc import Callable
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def password() -> str:
    # URL-safe on purpose: some of these are placed inside connection strings.
    return secrets.token_urlsafe(24)


def seal_key() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode()


GENERATED: dict[str, Callable[[], str]] = {
    # PostgreSQL: the superuser, one role per application, and two roles for the desk. The
    # desk itself signs in as the one that owns nothing.
    "POSTGRES_PASSWORD": password,
    "DB_KEYCLOAK_PASSWORD": password,
    "DB_GITEA_PASSWORD": password,
    "DB_MATTERMOST_PASSWORD": password,
    "DB_GRAFANA_PASSWORD": password,
    "DB_OWNER_PASSWORD": password,
    "DB_APP_PASSWORD": password,
    # Used once by the bootstrap to give the desk accounts of its own.
    "KEYCLOAK_ADMIN_PASSWORD": password,
    "GITEA_ADMIN_PASSWORD": password,
    "MATTERMOST_ADMIN_PASSWORD": password,
    "GRAFANA_ADMIN_PASSWORD": password,
    "GITEA_SECRET_KEY": password,
    # OpenBao: the key that unseals it after a restart, and two ways in. The runner's reads the
    # passwords of the services; the one of the pages opens envelopes and nothing else.
    "OPENBAO_SEAL_KEY": seal_key,
    "OPENBAO_ROLE_ID": password,
    "OPENBAO_SECRET_ID": password,
    "OPENBAO_WEB_ROLE_ID": password,
    "OPENBAO_WEB_SECRET_ID": password,
    # Lets people in who may read the passwords of the services, and reads none itself.
    "OPENBAO_ADMIN_PASSWORD": password,
    # Backups: the repository's encryption password, the account on the backup server, and the
    # throwaway database where restores are tried.
    "RESTIC_PASSWORD": password,
    "REST_SERVER_PASSWORD": password,
    "SCRATCH_DB_PASSWORD": password,
    # The desk.
    "DESK_SECRET_KEY": lambda: secrets.token_urlsafe(48),
    "DESK_OIDC_CLIENT_SECRET": password,
    "DESK_ALERT_TOKEN": password,
}


def read(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)
    return {name.strip(): value.strip() for name, value in pairs if not name.startswith("#")}


def main() -> int:
    present = read(ENV_FILE)
    missing = [name for name in GENERATED if not present.get(name)]
    # Created with the narrow mode from the start, not narrowed after the secrets are in it.
    descriptor = os.open(ENV_FILE, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a+") as env:
        # A file that somebody has begun by hand, with a SUBNET for instance, may be open to all and
        # end in the middle of a line.
        os.fchmod(descriptor, 0o600)
        env.seek(0)
        written = env.read()
        if written and not written.endswith("\n"):
            env.write("\n")
        for name in missing:
            env.write(f"{name}={GENERATED[name]()}\n")
    if missing:
        print(f"{ENV_FILE.name}: wrote {len(missing)} secrets")
    else:
        print(f"{ENV_FILE.name} already has everything")
    return 0


if __name__ == "__main__":
    sys.exit(main())

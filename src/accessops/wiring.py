"""The real things behind the ports, built from the environment.

Two processes, two sets of keys. The pages can open envelopes and nothing more. The runner can
do everything the desk does, and no request from outside ever reaches it.
"""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from accessops.company import BY_HAND, Company, Service
from accessops.connectors.certificates import TlsProbe
from accessops.connectors.domains import Rdap
from accessops.connectors.gitea import Gitea, GiteaPassword
from accessops.connectors.grafana import Grafana, GrafanaPassword
from accessops.connectors.keycloak import Keycloak
from accessops.connectors.mattermost import Mattermost, MattermostChat, MattermostToken
from accessops.connectors.openbao import BaoEnvelopes, BaoSecrets, OpenBao
from accessops.connectors.postgres import (
    LiveFolder,
    PostgresDumper,
    PostgresPassword,
    PostgresScratch,
    Server,
)
from accessops.connectors.restic import Restic
from accessops.connectors.tables import HrFile
from accessops.ports import (
    EnvelopeStore,
    Outside,
    SecretStore,
    ServiceConnector,
)
from accessops.settings import folder, required

COPIER = "ops/databases/backup"
# Gitea builds these again by itself, and they change while we copy. The last three are what
# scripts/restore.sh keeps from before a restore, and what it is moving.
GITEA_REBUILDS = frozenset(
    {"data/indexers", "data/queues", "data/sessions", "data/tmp", "data/log", "tmp",
     "before-restore", "before-restore.part", "thrown-away"}
)  # fmt: skip


def _openbao() -> OpenBao:
    return OpenBao(
        required("DESK_OPENBAO_URL"),
        required("DESK_OPENBAO_ROLE_ID"),
        required("DESK_OPENBAO_SECRET_ID"),
    )


def envelopes() -> EnvelopeStore:
    return BaoEnvelopes(_openbao())


def kept_in(service_id: str) -> str:
    """Where the desk's own way into a service lies."""
    return f"ops/services/{service_id}"


def connector(service: Service, company: Company, secrets: SecretStore) -> ServiceConnector:
    here = kept_in(service.id)
    if here not in {credential.kept_in for credential in company.credentials}:
        # The register is the list of what has to be replaced when somebody leaves.
        raise ImproperlyConfigured(f"credentials.yaml does not mention {here}")
    url = required(f"DESK_{service.connector.upper()}_URL")
    match service.connector:
        case "keycloak":
            realm = required("DESK_KEYCLOAK_REALM")
            strong = {"operator", "auditor"}
            return Keycloak(url, realm, secrets, here, service.ranked, second_factor=strong)
        case "gitea":
            return Gitea(url, secrets, here)
        case "grafana":
            return Grafana(url, secrets, here)
        case "mattermost":
            return Mattermost(url, required("DESK_MATTERMOST_TEAM"), secrets, here)
    raise ImproperlyConfigured(f"no connector for {service.connector}")


def restic() -> Restic:
    return Restic(
        required("DESK_BACKUP_REPOSITORY"),
        required("DESK_BACKUP_KEY"),
        required("DESK_BACKUP_USER"),
        required("DESK_BACKUP_USER_PASSWORD"),
        working_folder=folder("DESK_WORK_DIR"),
    )


def outside(company: Company) -> Outside:
    bao = _openbao()
    secrets = BaoSecrets(bao)
    authority = os.environ.get("DESK_CA_FILE")
    copier = Server(required("DESK_LIVE_DB_HOST"), 5432, "backup")
    mattermost = required("DESK_MATTERMOST_URL")
    team = required("DESK_MATTERMOST_TEAM")
    built = Outside(
        hr=HrFile(Path(required("DESK_HR_FILE"))),
        services={
            service.id: connector(service, company, secrets)
            for service in company.services
            if not service.by_hand
        },
        envelopes=BaoEnvelopes(bao),
        secrets=secrets,
        passwords={
            "gitea-desk": GiteaPassword(required("DESK_GITEA_URL"), "desk"),
            "grafana-desk": GrafanaPassword(required("DESK_GRAFANA_URL"), "desk"),
            "backup-database": PostgresPassword(copier, "postgres"),
        },
        tokens={"mattermost-desk": MattermostToken(mattermost)},
        certificates=TlsProbe(Path(authority) if authority else None),
        domains=Rdap(required("DESK_RDAP_URL")),
        vault=restic(),
        dumper=PostgresDumper(
            copier,
            secrets,
            COPIER,
            {"gitea": LiveFolder(folder("DESK_GITEA_FILES"), GITEA_REBUILDS)},
        ),
        scratch=PostgresScratch(
            Server(required("DESK_SCRATCH_DB_HOST"), 5432, "postgres"),
            required("DESK_SCRATCH_DB_PASSWORD"),
        ),
        chat=MattermostChat(mattermost, team, secrets, kept_in("mattermost")),
        working_folder=folder("DESK_WORK_DIR"),
    )
    _same_rotators(company, built)
    return built


def _same_rotators(company: Company, built: Outside) -> None:
    """What the register says is replaced by itself is exactly what we know how to replace."""
    listed = {one.id for one in company.credentials if one.rotates != BY_HAND}
    known = built.passwords.keys() | built.tokens.keys()
    if listed != known:
        different = ", ".join(sorted(listed ^ known))
        raise ImproperlyConfigured(f"credentials.yaml and the code disagree about: {different}")

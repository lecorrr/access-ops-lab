"""The real connectors are built from the environment, and a gap in it is named at the start."""

from collections.abc import Mapping
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from accessops import wiring
from accessops.company import Company, load
from accessops.connectors.gitea import Gitea
from accessops.connectors.grafana import Grafana
from accessops.connectors.keycloak import Keycloak
from accessops.connectors.mattermost import Mattermost

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def company() -> Company:
    return load(ROOT / "company")


@pytest.fixture
def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mapping[str, str]:
    given = {
        "DESK_OPENBAO_URL": "http://openbao:8200",
        "DESK_OPENBAO_ROLE_ID": "role",
        "DESK_OPENBAO_SECRET_ID": "secret",
        "DESK_KEYCLOAK_URL": "http://keycloak:8080",
        "DESK_KEYCLOAK_REALM": "dzvin",
        "DESK_GITEA_URL": "http://gitea:3000",
        "DESK_MATTERMOST_URL": "http://mattermost:8065",
        "DESK_MATTERMOST_TEAM": "dzvin",
        "DESK_GRAFANA_URL": "http://grafana:3000",
        "DESK_HR_FILE": str(tmp_path / "people.csv"),
        "DESK_RDAP_URL": "http://registry.example:8080",
        "DESK_LIVE_DB_HOST": "postgres",
        "DESK_GITEA_FILES": str(tmp_path),
        "DESK_SCRATCH_DB_HOST": "scratch-db",
        "DESK_SCRATCH_DB_PASSWORD": "scratch",
        "DESK_BACKUP_REPOSITORY": "rest:http://backup-server:8000/desk/",
        "DESK_BACKUP_KEY": "key",
        "DESK_BACKUP_USER": "desk",
        "DESK_BACKUP_USER_PASSWORD": "password",
        "DESK_WORK_DIR": str(tmp_path),
    }
    for name, value in given.items():
        monkeypatch.setenv(name, value)
    return given


def test_every_service_with_an_api_gets_its_connector(
    company: Company, environment: Mapping[str, str]
) -> None:
    built = wiring.outside(company)
    assert {name: type(one) for name, one in built.services.items()} == {
        "keycloak": Keycloak,
        "gitea": Gitea,
        "grafana": Grafana,
        "mattermost": Mattermost,
    }


def test_a_missing_variable_is_named(
    company: Company, environment: Mapping[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in environment:
        monkeypatch.delenv(name)
        with pytest.raises(ImproperlyConfigured, match=f"^{name} is not set$"):
            wiring.outside(company)
        monkeypatch.setenv(name, environment[name])


def test_a_connector_has_to_be_in_the_list_of_credentials(
    company: Company, environment: Mapping[str, str]
) -> None:
    """What the list does not know is never replaced when somebody leaves."""
    forgetful = company.model_copy(
        update={"credentials": tuple(c for c in company.credentials if "gitea" not in c.id)}
    )
    with pytest.raises(ImproperlyConfigured, match="does not mention ops/services/gitea"):
        wiring.outside(forgetful)


def test_the_list_and_the_code_agree_on_what_is_replaced_by_itself(
    company: Company, environment: Mapping[str, str]
) -> None:
    forgetful = company.model_copy(
        update={"credentials": tuple(c for c in company.credentials if c.id != "backup-database")}
    )
    with pytest.raises(ImproperlyConfigured, match="disagree about: backup-database"):
        wiring.outside(forgetful)

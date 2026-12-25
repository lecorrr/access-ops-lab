"""What every container of the lab has to observe, and who can reach whom."""

import re
from ipaddress import IPv4Network
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "compose.yaml").read_text())
SERVICES: dict[str, dict[str, Any]] = COMPOSE["services"]
ONCE = {"migrate", "stack-tests", "backup-disk"}  # they do their work and end


def networks(name: str) -> set[str]:
    return set(SERVICES[name].get("networks", []))


@pytest.mark.parametrize("name", SERVICES)
def test_a_container_gets_no_more_than_it_needs(name: str) -> None:
    service = SERVICES[name]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["cap_drop"] == ["ALL"]
    assert not service.get("privileged")
    assert "cap_add" not in service
    assert service["mem_limit"]
    assert service["logging"]["options"]["max-size"]


@pytest.mark.parametrize("name", sorted(set(SERVICES) - ONCE))
def test_a_container_that_runs_says_whether_it_works(name: str) -> None:
    assert SERVICES[name]["healthcheck"]["test"]
    assert SERVICES[name]["restart"] == "unless-stopped"


@pytest.mark.parametrize("name", SERVICES)
def test_nothing_listens_beyond_this_machine(name: str) -> None:
    assert all(port.startswith("127.0.0.1:") for port in SERVICES[name].get("ports", []))


@pytest.mark.parametrize("name", SERVICES)
def test_an_image_is_ours_or_pinned(name: str) -> None:
    image = SERVICES[name]["image"]
    assert image.startswith("access-ops-lab/") or "@sha256:" in image


def ranges(file: str) -> dict[str, IPv4Network]:
    """The addresses that each network brings along when .env says nothing about them."""
    networks: dict[str, Any] = yaml.safe_load((ROOT / file).read_text()).get("networks", {})
    return {
        name: IPv4Network(re.sub(r"\$\{\w+:-(.+?)\}", r"\1", one["ipam"]["config"][0]["subnet"]))
        for name, one in networks.items()
        if one
    }


@pytest.mark.parametrize("file", ["compose.yaml", "tests/compose.yaml"])
def test_no_network_needs_addresses_from_docker(file: str) -> None:
    """It has thirty ranges to give away, and a computer with many projects has none left."""
    services = yaml.safe_load((ROOT / file).read_text())["services"].values()
    asked_for = {
        name
        for service in services
        if "network_mode" not in service
        for name in service.get("networks", ["default"])
    }
    assert asked_for <= set(ranges(file))


def test_the_networks_stay_out_of_each_others_way_and_have_room() -> None:
    found = ranges("compose.yaml")
    assert not [pair for pair in combinations(found, 2) if found[pair[0]].overlaps(found[pair[1]])]
    for name, addresses in found.items():
        members = sum(name in networks(service) for service in SERVICES)
        gateway, commands = 1, 10  # `docker compose run` starts a container for each of them
        assert len(list(addresses.hosts())) >= members + gateway + commands, name


def test_the_addresses_are_private_ones() -> None:
    """Keycloak lets nobody from anywhere else in without HTTPS, which the lab does not have."""
    private = [IPv4Network(one) for one in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    found = ranges("compose.yaml")
    assert found
    assert all(any(one.subnet_of(block) for block in private) for one in found.values())


def test_the_pages_reach_only_what_they_work_with() -> None:
    """Whoever takes them over still finds no service that the desk looks after."""
    neighbours = {name for name in SERVICES if networks(name) & networks("web")} - {"web"}
    assert neighbours == {
        "postgres", "migrate", "keycloak", "openbao",
        # They come to the pages, which is why they are on the same network.
        "front", "prometheus", "alertmanager", "blackbox",
    }  # fmt: skip


def test_people_reach_the_pages_through_the_front_and_no_other_way() -> None:
    """The pages have eight threads. Without the front, eight slow visitors are all it takes."""
    assert "ports" not in SERVICES["web"]
    assert SERVICES["front"]["ports"]
    neighbours = {name for name in SERVICES if networks(name) & networks("front")} - {"front"}
    assert neighbours == {"web", "blackbox"}


def test_the_pages_have_no_key_of_the_runner() -> None:
    given = {str(value) for value in SERVICES["web"]["environment"].values()}
    for secret in ("OPENBAO_ROLE_ID", "OPENBAO_SECRET_ID", "RESTIC_PASSWORD", "DB_OWNER_PASSWORD"):
        assert f"${{{secret}}}" not in given


def test_the_database_of_restores_is_nowhere_near_the_live_one() -> None:
    assert networks("scratch-db").isdisjoint(networks("postgres"))


def test_copies_can_be_deleted_only_by_a_person_on_the_disk_of_their_server() -> None:
    volumes = {name: service.get("volumes", []) for name, service in SERVICES.items()}
    disk = {name for name, all_of_them in volumes.items() if "backup-data:/data" in all_of_them}
    assert disk == {"backup-server", "backup-disk"}
    assert "--append-only" in SERVICES["backup-server"]["command"][-1]
    by_hand = SERVICES["backup-disk"]
    assert (by_hand["profiles"], by_hand["network_mode"]) == (["by-hand"], "none")
    assert "networks" not in by_hand

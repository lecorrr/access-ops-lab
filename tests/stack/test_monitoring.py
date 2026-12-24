"""The monitoring, the registers and the code talk about the same things by the same names."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from accessops.company import Company, load, load_runbooks
from accessops.core.triage import Severity
from accessops.runner.metrics import DeskCollector
from accessops.usecases.incidents import WATCHDOG
from accessops.web.watched import SECONDS
from tests.world import World

ROOT = Path(__file__).resolve().parents[2]
STACK = ROOT / "stack"


def read(name: str) -> Any:
    return yaml.safe_load((STACK / name).read_text())


def rules() -> Iterator[dict[str, Any]]:
    for file in sorted((STACK / "prometheus/rules").glob("*.yml")):
        for group in yaml.safe_load(file.read_text())["groups"]:
            yield from (rule for rule in group["rules"] if "alert" in rule)


ALERTS = {rule["alert"]: rule for rule in rules()}


@pytest.fixture(scope="module")
def company() -> Company:
    return load(ROOT / "company")


def test_there_are_no_two_alerts_of_one_name() -> None:
    assert len(ALERTS) == len(list(rules())) > 20


@pytest.mark.parametrize("name", ALERTS)
def test_an_alert_says_how_bad_it_is_and_what_to_do_first(name: str) -> None:
    rule = ALERTS[name]
    assert rule["labels"]["severity"] in set(Severity)
    assert len(rule["annotations"]["summary"]) > 10
    assert len(rule["annotations"]["first_step"]) > 10


def test_the_runbooks_named_by_alerts_exist(company: Company) -> None:
    known = set(load_runbooks(company, ROOT / "docs/uk/runbooks"))
    named = {rule["annotations"]["runbook"] for rule in rules() if "runbook" in rule["annotations"]}
    assert named <= known


@pytest.mark.parametrize("name", ALERTS)
def test_an_alert_is_tested_when_it_fires_and_when_it_does_not(name: str) -> None:
    fires = [
        bool(case["exp_alerts"])
        for file in (STACK / "prometheus/tests").glob("*.yml")
        for test in yaml.safe_load(file.read_text())["tests"]
        for case in test["alert_rule_test"]
        if case["alertname"] == name
    ]
    assert True in fires
    assert False in fires or name == WATCHDOG


def test_every_service_of_ours_is_asked_whether_it_works(company: Company) -> None:
    jobs = {job["job_name"]: job for job in read("prometheus/prometheus.yml")["scrape_configs"]}
    asked = {
        one["labels"]["service"]
        for name in ("health", "server")  # the machine itself has numbers and no health page
        for one in jobs[name]["static_configs"]
    }
    assert asked == {one.id for one in company.services if one.kind == "self-hosted"}


def test_the_labels_name_services_of_the_register(company: Company) -> None:
    named = {
        group["labels"]["service"]
        for job in read("prometheus/prometheus.yml")["scrape_configs"]
        for group in job["static_configs"]
        if "labels" in group
    }
    assert named <= {one.id for one in company.services}


def test_the_watched_sites_are_the_ones_whose_certificates_we_renew(company: Company) -> None:
    jobs = {job["job_name"]: job for job in read("prometheus/prometheus.yml")["scrape_configs"]}
    sites = {url for one in jobs["sites"]["static_configs"] for url in one["targets"]}
    assert sites == {f"https://{one.host}:{one.port}/" for one in company.watched.certificates}


def test_the_ways_of_asking_exist() -> None:
    known = set(read("blackbox/blackbox.yml")["modules"])
    used = {
        module
        for job in read("prometheus/prometheus.yml")["scrape_configs"]
        for module in job.get("params", {}).get("module", [])
    }
    assert used == known


def test_the_routes_speak_of_alerts_that_exist() -> None:
    settings = read("alertmanager/alertmanager.yml")
    matchers = [m for route in settings["route"]["routes"] for m in route.get("matchers", [])]
    for rule in settings["inhibit_rules"]:
        matchers += rule["source_matchers"] + rule["target_matchers"]
    named = {
        name
        for matcher in matchers
        if matcher.startswith("alertname")
        for name in matcher.split('"')[1].split("|")
    }
    assert named
    assert named <= set(ALERTS)


def test_alerts_and_dashboards_use_numbers_that_the_desk_gives(world: World) -> None:
    """A renamed metric makes an alert that never fires and a chart that stays empty."""
    given = {metric.name for metric in DeskCollector(world.company, {"orders": 1.0}).collect()}
    given |= {metric.name for metric in SECONDS.collect()}
    files = [*(STACK / "prometheus/rules").glob("*.yml"), *(STACK / "grafana").rglob("*.json")]
    used = {
        re.sub(r"_(bucket|count|sum)$", "", name)
        for file in files
        for name in re.findall(r"\baccessops_[a-z_]+", file.read_text())
    }
    assert len(used) > 10
    assert used <= given


def test_the_dashboards_have_steady_addresses() -> None:
    dashboards = [json.loads(file.read_text()) for file in (STACK / "grafana").rglob("*.json")]
    assert {one["uid"] for one in dashboards} == {"services", "desk"}
    for one in dashboards:
        assert all(panel["targets"] for panel in one["panels"])

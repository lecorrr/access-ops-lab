"""What Prometheus reads from the runner. The numbers are taken from the database when asked."""

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime

from django.db import connection
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector

from accessops import __version__
from accessops.company import Company
from accessops.usecases import readings


class DeskCollector(Collector):
    def __init__(self, company: Company, beats: Mapping[str, float]) -> None:
        self._company = company
        self._beats = beats

    def collect(self) -> Iterator[Metric]:
        try:
            state = readings.take(self._company, datetime.now(UTC))
        finally:
            # Every scrape has a thread of its own, and nobody else would close its connection.
            connection.close()
        yield _table("build_info", "The version that runs", "version", {__version__: 1})
        yield _table(
            "loop_beat_timestamp_seconds", "When each loop last went round", "loop", self._beats
        )
        yield _table(
            "control_overdue",
            "1 when a regular duty has not been done in time",
            "control",
            {one.control.id: one.overdue for one in state.controls},
        )
        yield _table(
            "control_done_timestamp_seconds",
            "When a regular duty was last done",
            "control",
            {one.control.id: one.done_at.timestamp() for one in state.controls if one.done_at},
        )
        yield _table("findings_open", "Findings without a decision", "kind", state.findings)
        yield _table("incidents_open", "Open incidents", "severity", state.incidents)
        yield _table(
            "waiting_too_long",
            "Things people wait for longer than promised",
            "what",
            {"request": state.late_requests, "task": state.late_tasks},
        )
        yield _table(
            "backup_taken_timestamp_seconds",
            "When the newest copy was made",
            "service",
            {one.service: one.taken_at.timestamp() for one in state.backups if one.taken_at},
        )
        yield _table(
            "backup_bad",
            "1 when the newest copy is missing, old, too small or unreadable",
            "service",
            {one.service: bool(one.problem) for one in state.backups},
        )
        yield _deadlines(state)
        yield _number("credentials_due", "Credentials to be replaced", state.credentials_due)
        yield _number("notices_undelivered", "Messages that do not get through", state.undelivered)
        waits = datetime.now(UTC) - state.oldest_order if state.oldest_order else None
        yield _number(
            "order_waits_seconds",
            "How long the oldest order of an operator waits",
            waits.total_seconds() if waits else 0,
        )


def _deadlines(state: readings.Readings) -> Metric:
    family = GaugeMetricFamily(
        "accessops_deadline_timestamp_seconds",
        "When a subscription, a domain or a certificate ends",
        labels=["kind", "subject"],
    )
    for one in state.deadlines:
        if one.ends_at:
            family.add_metric([one.kind, one.subject], one.ends_at.timestamp())
    return family


def _table(name: str, about: str, label: str, values: Mapping[str, float]) -> Metric:
    family = GaugeMetricFamily(f"accessops_{name}", about, labels=[label])
    for key, value in values.items():
        family.add_metric([key], float(value))
    return family


def _number(name: str, about: str, value: float) -> Metric:
    return GaugeMetricFamily(f"accessops_{name}", about, value=value)

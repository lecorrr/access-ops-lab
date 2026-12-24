"""What the pages read from: the register in git, the runbooks, the envelopes and the clock.

Each is read once per process. The register changes with a deploy, never while we run.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from functools import cache

from django.conf import settings

from accessops import wiring
from accessops.company import Company, Runbook, load, load_runbooks
from accessops.ports import EnvelopeStore


@cache
def company() -> Company:
    return load(settings.COMPANY_DIR)


@cache
def runbooks() -> Mapping[str, Runbook]:
    return load_runbooks(company(), settings.RUNBOOKS_DIR)


@cache
def envelopes() -> EnvelopeStore:
    return wiring.envelopes()


def now() -> datetime:
    return datetime.now(UTC)


def prepare() -> None:
    """Read everything at the start, so that a mistake stops the process and not a page."""
    company()
    runbooks()
    envelopes()

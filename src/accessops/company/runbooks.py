"""The runbooks beside the register: one Markdown file for each `runbook:` that it names."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from accessops.company.load import CompanyError
from accessops.company.models import Company

_TITLE = re.compile(r"\A# (.+)\n")
_REREAD = re.compile(r"^Перечитано: (\d{4}-\d{2}-\d{2}), ([a-z0-9.-]+)$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class Runbook:
    slug: str
    title: str
    reread_on: date
    reread_by: str
    text: str


def read_runbook(path: Path) -> Runbook:
    text = path.read_text(encoding="utf-8")
    title = _TITLE.match(text)
    reread = _REREAD.search(text)
    if not title:
        raise CompanyError(f"{path}: the first line must be '# title'")
    if not reread:
        raise CompanyError(f"{path}: no line 'Перечитано: YYYY-MM-DD, login'")
    try:
        day = date.fromisoformat(reread[1])
    except ValueError as error:
        raise CompanyError(f"{path}: {reread[1]} is not a date") from error
    return Runbook(path.stem, title[1], day, reread[2], text)


def load_runbooks(company: Company, directory: Path) -> Mapping[str, Runbook]:
    """Read every runbook. A service whose runbook is missing is an error, like any bad link."""
    runbooks = {path.stem: read_runbook(path) for path in sorted(directory.glob("*.md"))}
    missing = {service.runbook for service in company.services} - runbooks.keys()
    if missing:
        raise CompanyError(f"{directory}: no runbook for {', '.join(sorted(missing))}")
    return runbooks

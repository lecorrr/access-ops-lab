"""The runbooks beside the register: one Markdown file for each `runbook:` that it names."""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from accessops.company import markdown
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
    if nowhere := list(_links_to_nowhere(runbooks)):
        raise CompanyError(f"{directory}: links that lead nowhere: {', '.join(nowhere)}")
    return runbooks


def _links_to_nowhere(runbooks: Mapping[str, Runbook]) -> Iterator[str]:
    sections = {slug: markdown.sections(runbook.text) for slug, runbook in runbooks.items()}
    for slug, runbook in runbooks.items():
        for link in markdown.links(runbook.text):
            if link.section:
                found = link.section in sections.get(link.file or slug, ())
            else:
                found = link.file in sections or link.is_elsewhere
            if not found:
                yield f"{link.address} in {slug}.md"

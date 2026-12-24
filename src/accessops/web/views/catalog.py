"""The register of services, and the runbooks."""

from django.http import HttpResponse
from django.shortcuts import render
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_GET
from markdown_it import MarkdownIt

from accessops.registers.models import (
    BackupState,
    Deadline,
    Finding,
    Grant,
    Incident,
    KnownAccount,
    Person,
    SeatCount,
)
from accessops.usecases.base import NotFound, service_of
from accessops.usecases.grants import open_grants
from accessops.usecases.who import may_see_accounts
from accessops.web import register
from accessops.web.door import DeskRequest, for_people


@for_people
@require_GET
def services(request: DeskRequest) -> HttpResponse:
    company = register.company()
    mine = Grant.objects.filter(open_grants(request.now), person=request.actor.person)
    held: dict[str, list[str]] = {}
    for grant in mine:
        held.setdefault(grant.service, []).append(grant.role)
    rows = [(service, held.get(service.id, [])) for service in company.services]
    names = dict(
        Person.objects.filter(
            login__in={one.owner for one in company.services}
            | {one.deputy for one in company.services}
        ).values_list("login", "full_name")
    )
    return render(request, "desk/services.html", {"rows": rows, "names": names})


@for_people
@require_GET
def service(request: DeskRequest, service_id: str) -> HttpResponse:
    company = register.company()
    one = service_of(company, service_id)
    shown = {
        "service": one,
        "people": {
            person.login: person
            for person in Person.objects.filter(login__in=[one.owner, one.deputy])
        },
        "runbook": register.runbooks()[one.runbook],
        "sees_accounts": may_see_accounts(request.actor, one),
    }
    if shown["sees_accounts"]:
        shown |= {
            "grants": Grant.objects.filter(open_grants(request.now), service=one.id)
            .select_related("person")
            .order_by("person__full_name", "role"),
            "accounts": KnownAccount.objects.filter(service=one.id)
            .select_related("person")
            .order_by("-active", "login"),
            "robots": {robot.login: robot.what_for for robot in one.robots},
            "findings": Finding.objects.filter(service=one.id, status=Finding.Status.OPEN),
            "deadlines": Deadline.objects.filter(service=one.id),
            "backup": BackupState.objects.filter(service=one.id).first(),
            "seats": SeatCount.objects.filter(service=one.id).order_by("-counted_at").first(),
            "incidents": Incident.objects.filter(service=one.id, closed_at__isnull=True),
            "credentials": [each for each in company.credentials if each.service == one.id],
        }
    return render(request, "desk/service.html", shown)


# Raw HTML in a runbook stays text. The files are ours, and still nobody needs it there.
_markdown = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


@for_people
@require_GET
def runbooks(request: DeskRequest) -> HttpResponse:
    company = register.company()
    used: dict[str, list[str]] = {}
    for one in company.services:
        used.setdefault(one.runbook, []).append(one.name)
    rows = [(runbook, used.get(slug, [])) for slug, runbook in register.runbooks().items()]
    return render(request, "desk/runbooks.html", {"rows": rows})


@for_people
@require_GET
def runbook(request: DeskRequest, slug: str) -> HttpResponse:
    found = register.runbooks().get(slug)
    if found is None:
        raise NotFound("Такої інструкції немає.")
    body = mark_safe(_markdown.render(found.text))  # noqa: S308 - rendered with raw HTML off
    return render(request, "desk/runbook.html", {"runbook": found, "body": body})

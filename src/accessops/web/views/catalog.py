"""The register of services, and the runbooks."""

from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_GET

from accessops.company import markdown, words
from accessops.registers.models import (
    BackupState,
    Deadline,
    Finding,
    Grant,
    KnownAccount,
    SeatCount,
)
from accessops.usecases import incidents
from accessops.usecases.base import NotFound, service_of
from accessops.usecases.grants import open_grants
from accessops.usecases.who import may_see_accounts
from accessops.web import register
from accessops.web.door import DeskRequest, for_people
from accessops.web.shown import page_of


@for_people
@require_GET
def services(request: DeskRequest) -> HttpResponse:
    company = register.company()
    mine = Grant.objects.filter(open_grants(request.now), person=request.actor.person)
    held: dict[str, list[str]] = {}
    for grant in mine:
        held.setdefault(grant.service, []).append(grant.role)
    rows = [(service, held.get(service.id, [])) for service in company.services]
    return render(request, "desk/services.html", {"rows": rows})


@for_people
@require_GET
def service(request: DeskRequest, service_id: str) -> HttpResponse:
    company = register.company()
    one = service_of(company, service_id)
    shown = {
        "service": one,
        "runs_on": words.KINDS[one.kind],
        "data": words.DATA[one.data],
        "importance": words.CRITICALITY[one.criticality],
        "runbook": register.runbooks()[one.runbook],
        "sees_accounts": may_see_accounts(request.actor, one),
    }
    if shown["sees_accounts"]:
        grants = Grant.objects.filter(open_grants(request.now), service=one.id)
        accounts = KnownAccount.objects.filter(service=one.id)
        found = Finding.objects.filter(service=one.id, status=Finding.Status.OPEN)
        shown |= {
            "grants": page_of(
                grants.select_related("person"),
                ["person__full_name", "role"],
                request.GET.get("grants", ""),
            ),
            "grants_total": grants.count(),
            "accounts": page_of(
                accounts.select_related("person"),
                ["-active", "login"],
                request.GET.get("accounts", ""),
            ),
            "accounts_total": accounts.count(),
            "robots": {robot.login: robot.what_for for robot in one.robots},
            "findings": page_of(
                found, ["kind", "opened_at"], request.GET.get("findings", ""), size=10
            ),
            "deadlines": Deadline.objects.filter(service=one.id),
            "backup": BackupState.objects.filter(service=one.id).first(),
            "seats": SeatCount.objects.filter(service=one.id).order_by("-counted_at").first(),
            "troubles": incidents.troubles(one.id),
            "credentials": [each for each in company.credentials if each.service == one.id],
        }
    return render(request, "desk/service.html", shown)


@for_people
@require_GET
def runbooks(request: DeskRequest) -> HttpResponse:
    used: dict[str, list[str]] = {}
    for one in register.company().services:
        used.setdefault(one.runbook, []).append(one.name)
    rows = [(runbook, used.get(slug, [])) for slug, runbook in register.runbooks().items()]
    shown = {
        "duties": [runbook for runbook, services in rows if not services],
        "services": [(runbook, services) for runbook, services in rows if services],
    }
    return render(request, "desk/runbooks.html", shown)


@for_people
@require_GET
def runbook(request: DeskRequest, slug: str) -> HttpResponse:
    found = register.runbooks().get(slug)
    if found is None:
        raise NotFound("Такої інструкції немає.")
    html = markdown.to_html(found.text, lambda other: reverse("runbook", args=[other]))
    body = mark_safe(html)  # noqa: S308 - rendered with raw HTML off
    return render(request, "desk/runbook.html", {"runbook": found, "body": body})

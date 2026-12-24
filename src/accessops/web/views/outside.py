"""What works without signing in: the health check, the alert hook, the page after signing out."""

import hmac
import logging
from typing import Literal

from django.conf import settings
from django.db import connection
from django.db.utils import Error as DatabaseError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from mozilla_django_oidc.views import (
    OIDCAuthenticationCallbackView,
    OIDCAuthenticationRequestView,
    OIDCLogoutView,
)
from pydantic import BaseModel, Field, ValidationError

from accessops import __version__
from accessops.core.triage import Severity
from accessops.usecases import incidents
from accessops.web import register
from accessops.web.door import for_anyone

log = logging.getLogger(__name__)

sign_in = for_anyone(OIDCAuthenticationRequestView.as_view())
sign_in_answer = for_anyone(OIDCAuthenticationCallbackView.as_view())
sign_out = for_anyone(OIDCLogoutView.as_view())


@for_anyone
@require_GET
def signed_out(request: HttpRequest) -> HttpResponse:
    return render(request, "desk/signed_out.html")


@for_anyone
@require_GET
def health(request: HttpRequest) -> HttpResponse:
    """Whether this process can do its work, which takes the database and nothing else."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError as error:
        log.error("the database does not answer", extra={"problem": type(error).__name__})
        return JsonResponse({"status": "no database", "version": __version__}, status=503)
    return JsonResponse({"status": "ok", "version": __version__})


class _Labels(BaseModel):
    alertname: str = Field(min_length=1, max_length=200)
    severity: Severity
    service: str = ""


class _Annotations(BaseModel):
    summary: str = ""
    first_step: str = ""
    runbook: str = ""


class _Alert(BaseModel):
    """What Alertmanager 0.35 sends about one alert. It has more fields, which we leave."""

    status: Literal["firing", "resolved"]
    fingerprint: str = Field(min_length=1, max_length=200)
    labels: _Labels
    annotations: _Annotations = _Annotations()


class _Report(BaseModel):
    version: Literal["4"]
    alerts: list[_Alert] = Field(min_length=1)


@for_anyone
@csrf_exempt  # no cookie is read here: the caller shows a key of its own
@require_POST
def alerts(request: HttpRequest) -> HttpResponse:
    shown = request.headers.get("Authorization", "")
    if not hmac.compare_digest(shown.encode(), f"Bearer {settings.ALERT_TOKEN}".encode()):
        log.warning("refused", extra={"path": request.path})
        return JsonResponse({"error": "this needs the key of the monitoring"}, status=401)
    most = settings.ALERTS_MAX_BYTES
    body = request.read(most + 1)  # `request.body` has the limit of our forms
    if len(body) > most:
        log.error("a report of the monitoring is too long", extra={"most_bytes": most})
        return JsonResponse({"error": f"longer than {most} bytes"}, status=413)
    try:
        report = _Report.model_validate_json(body)
    except ValidationError as error:
        where = ", ".join(".".join(str(part) for part in one["loc"]) for one in error.errors())
        log.error("an alert was not understood", extra={"where": where})
        return JsonResponse({"error": f"not understood: {where}"}, status=400)
    opened = incidents.receive(
        register.company(),
        [
            incidents.Alert(
                fingerprint=one.fingerprint,
                name=one.labels.alertname,
                firing=one.status == "firing",
                severity=one.labels.severity,
                service=one.labels.service,
                summary=one.annotations.summary,
                first_step=one.annotations.first_step,
                runbook=one.annotations.runbook,
            )
            for one in report.alerts
        ],
        register.now(),
    )
    return JsonResponse({"opened": opened})

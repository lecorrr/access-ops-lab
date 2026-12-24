"""The addresses. Every view has a rule from `door`; a test walks this list."""

from django.urls import URLPattern, path

from accessops.web.views import (
    catalog,
    errors,
    exports,
    findings,
    outside,
    people,
    requests,
    reviews,
    today,
    upkeep,
    watch,
)

urlpatterns: list[URLPattern] = [
    path("", today.today, name="today"),
    path("shift/hand-over/", today.hand_over_shift, name="hand-over-shift"),
    path("mine/", today.mine, name="mine"),
    path("mine/grants/<int:grant_id>/give-back/", today.give_back, name="give-back"),
    path("mine/envelopes/<int:envelope_id>/", today.open_envelope, name="open-envelope"),
    path("envelopes/", today.to_hand_over, name="envelopes"),
    path("envelopes/<int:envelope_id>/", today.hand_over_password, name="hand-over-password"),
    path("services/", catalog.services, name="services"),
    path("services/<slug:service_id>/", catalog.service, name="service"),
    path("services/<slug:service_id>/ask/", requests.ask, name="ask"),
    path("services/<slug:service_id>/users/", findings.upload_users, name="upload-users"),
    path(
        "services/<slug:service_id>/closures/", findings.confirm_closures, name="confirm-closures"
    ),
    path("runbooks/", catalog.runbooks, name="runbooks"),
    path("runbooks/<slug:slug>/", catalog.runbook, name="runbook"),
    path("people/", people.people, name="people"),
    path("people/confirm/", findings.confirm_people, name="confirm-people"),
    path("people/<str:login>/", people.person, name="person"),
    path("people/<str:login>/close/", people.close_now, name="close-now"),
    path(
        "people/<str:login>/<slug:service_id>/password/", people.new_password, name="new-password"
    ),
    path("requests/", requests.list_requests, name="requests"),
    path("requests/<int:request_id>/", requests.show_request, name="request"),
    path("requests/<int:request_id>/decide/", requests.decide, name="decide"),
    path("requests/<int:request_id>/withdraw/", requests.withdraw, name="withdraw"),
    path("requests/services/new/", requests.wish, name="new-wish"),
    path("requests/services/<int:wish_id>/", requests.show_wish, name="wish"),
    path("requests/services/<int:wish_id>/decide/", requests.decide_wish, name="decide-wish"),
    path(
        "requests/services/<int:wish_id>/registered/",
        requests.wish_registered,
        name="wish-registered",
    ),
    path("findings/", findings.list_findings, name="findings"),
    path("findings/<int:finding_id>/accept/", findings.accept, name="accept-finding"),
    path("findings/<int:finding_id>/close/", findings.close_access, name="close-access"),
    path("tasks/", findings.tasks, name="tasks"),
    path("tasks/<int:task_id>/done/", findings.finish_task, name="finish-task"),
    path("reviews/", reviews.list_reviews, name="reviews"),
    path("reviews/<int:review_id>/", reviews.review, name="review"),
    path("reviews/<int:review_id>/decide/", reviews.decide, name="decide-review"),
    path("deadlines/", upkeep.deadlines, name="deadlines"),
    path("costs/", upkeep.costs, name="costs"),
    path("credentials/", upkeep.list_credentials, name="credentials"),
    path("credentials/<slug:credential_id>/rotate/", upkeep.rotate, name="rotate"),
    path("credentials/<slug:credential_id>/replaced/", upkeep.replaced, name="replaced"),
    path("backups/", upkeep.backups, name="backups"),
    path("backups/<slug:service_id>/copy/", upkeep.back_up, name="back-up"),
    path("backups/<slug:service_id>/drill/", upkeep.drill, name="drill"),
    path("incidents/", watch.list_incidents, name="incidents"),
    path("incidents/<int:incident_id>/", watch.incident, name="incident"),
    path("incidents/<int:incident_id>/take/", watch.take, name="take-incident"),
    path("incidents/<int:incident_id>/note/", watch.note, name="note-incident"),
    path("incidents/<int:incident_id>/escalate/", watch.escalate, name="escalate-incident"),
    path("incidents/<int:incident_id>/close/", watch.close, name="close-incident"),
    path("controls/", watch.list_controls, name="controls"),
    path("controls/<slug:control_id>/", watch.control, name="control"),
    path("controls/<slug:control_id>/ask/", watch.ask_control, name="ask-control"),
    path("orders/", watch.list_orders, name="orders"),
    path("journal/", watch.journal, name="journal"),
    path("exports/<slug:name>.csv", exports.export, name="export"),
    path("hooks/alerts/", outside.alerts, name="alerts"),
    path("health/", outside.health, name="health"),
    path("signed-out/", outside.signed_out, name="signed-out"),
    # The library looks its views up by these names.
    path("oidc/sign-in/", outside.sign_in, name="oidc_authentication_init"),
    path("oidc/callback/", outside.sign_in_answer, name="oidc_authentication_callback"),
    path("oidc/sign-out/", outside.sign_out, name="oidc_logout"),
]

handler400 = errors.not_understood
handler404 = errors.not_found
handler500 = errors.broken

"""The quarterly review, as its reviewer sees it."""

from django.db import transaction
from django.db.models import Count, Q, QuerySet
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accessops.registers.models import Review, ReviewItem
from accessops.usecases import reviews
from accessops.usecases.base import NotFound
from accessops.web import register
from accessops.web.door import DeskRequest, for_people
from accessops.web.shown import act, back, page_of


def _visible(request: DeskRequest) -> QuerySet[Review]:
    every = Review.objects.select_related("reviewer", "deputy")
    if request.actor.may_read_registers:
        return every
    me = request.actor.person
    return every.filter(Q(reviewer=me) | Q(deputy=me))


@for_people
@require_GET
def list_reviews(request: DeskRequest) -> HttpResponse:
    rows = _visible(request).annotate(
        total=Count("items"),
        undecided=Count("items", filter=Q(items__decision=ReviewItem.Decision.NONE)),
        closing=Count("items", filter=Q(items__decision=ReviewItem.Decision.CLOSE)),
    )
    shown = {
        "waiting": rows.filter(signed_at=None).order_by("due_at", "service"),
        "signed": rows.exclude(signed_at=None).order_by("-signed_at", "service")[:60],
    }
    return render(request, "desk/reviews.html", shown)


@for_people
@require_GET
def review(request: DeskRequest, review_id: int) -> HttpResponse:
    one = _visible(request).filter(pk=review_id).first()
    if one is None:
        raise NotFound("Такого перегляду немає серед ваших.")
    me = request.actor.person
    items = one.items.select_related("person", "grant", "decided_by")
    undecided = items.filter(decision=ReviewItem.Decision.NONE)
    page = page_of(
        undecided if "left" in request.GET else items,
        ["person__full_name", "grant__role"],
        request.GET.get("after", ""),
    )
    decides = one.signed_at is None and me is not None and me.pk in {one.reviewer_id, one.deputy_id}
    shown = {
        "review": one,
        "page": page,
        # One's own access is decided by the other of the two.
        "items": [
            (item, decides and me is not None and item.person_id != me.pk) for item in page.rows
        ],
        "decides": decides,
        "undecided": undecided.count(),
        "total": items.count(),
    }
    return render(request, "desk/review.html", shown)


@for_people
@require_POST
def decide(request: DeskRequest, review_id: int) -> HttpResponse:
    """A page of the review is one form: save what was chosen on it, then stay, go on or sign.

    A form of the whole review would outgrow what Django accepts: a thousand fields.
    """
    chosen = {
        int(name.removeprefix("item-")): value == "keep"
        for name, value in request.POST.items()
        if name.removeprefix("item-").isdigit() and value in {"keep", "close"}
    }
    sign = "sign" in request.POST

    @transaction.atomic
    def save() -> None:
        said_before = dict(
            ReviewItem.objects.filter(review__in=_visible(request), review=review_id)
            .filter(pk__in=chosen)
            .values_list("pk", "decision")
        )
        for item_id, keep in chosen.items():
            if item_id not in said_before:
                raise NotFound("Такого рядка немає в цьому перегляді.")
            if said_before[item_id] != ("keep" if keep else "close"):
                reviews.decide_item(request.actor, item_id, keep, request.now)

    here = back(request, reverse("review", args=[review_id]))
    answer = act(request, save, "Збережено.", here, back(request, here, "then"))
    if not sign:
        return answer
    # What was chosen stays saved even if the review cannot be signed yet.
    return act(
        request,
        lambda: reviews.sign(request.actor, register.company(), review_id, request.now),
        "Перегляд підписано.",
        here,
        reverse("review", args=[review_id]),
    )

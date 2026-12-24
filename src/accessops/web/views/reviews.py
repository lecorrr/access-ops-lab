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
from accessops.web.shown import act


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
    decides = one.signed_at is None and me is not None and me.pk in {one.reviewer_id, one.deputy_id}
    shown = {
        "review": one,
        # One's own access is decided by the other of the two.
        "items": [
            (item, decides and me is not None and item.person_id != me.pk)
            for item in items.order_by("person__full_name", "grant__role")
        ],
        "decides": decides,
        "undecided": sum(item.decision == ReviewItem.Decision.NONE for item in items),
    }
    return render(request, "desk/review.html", shown)


@for_people
@require_POST
def decide(request: DeskRequest, review_id: int) -> HttpResponse:
    """The whole page is one form: save what was chosen, and sign if that button was pressed."""
    chosen = {
        int(name.removeprefix("item-")): value == "keep"
        for name, value in request.POST.items()
        if name.removeprefix("item-").isdigit() and value in {"keep", "close"}
    }
    sign = "sign" in request.POST

    @transaction.atomic
    def save() -> None:
        now_said = dict(
            _visible(request).filter(pk=review_id).values_list("items__pk", "items__decision")
        )
        for item_id, keep in chosen.items():
            if item_id not in now_said:
                raise NotFound("Такого рядка немає в цьому перегляді.")
            if now_said[item_id] != ("keep" if keep else "close"):
                reviews.decide_item(request.actor, item_id, keep, request.now)

    address = reverse("review", args=[review_id])
    answer = act(request, save, "Збережено.", address)
    if not sign:
        return answer
    # What was chosen stays saved even if the review cannot be signed yet.
    return act(
        request,
        lambda: reviews.sign(request.actor, register.company(), review_id, request.now),
        "Перегляд підписано.",
        address,
    )

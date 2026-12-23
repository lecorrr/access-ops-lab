"""Who is asking, and what they may do here. Worked out anew for every request."""

from collections.abc import Collection
from datetime import datetime

from accessops.company import Company
from accessops.registers.models import Grant, Person
from accessops.usecases.base import Actor, NotAllowed
from accessops.usecases.grants import open_grants


def actor_for(company: Company, login: str, groups: Collection[str], now: datetime) -> Actor:
    """The rights of a signed-in person.

    A right needs both the group that the sign-in service reported and an open grant in the
    register. Somebody who puts themselves into the group past the desk gains nothing here, and
    a grant that ran out during the session ends at once.
    """
    person = Person.objects.filter(login=login).first()
    if person is None or person.has_left(now):
        raise NotAllowed("Ваш обліковий запис не має доступу до цієї служби.")
    granted = Grant.objects.filter(
        open_grants(now), person=person, service=company.about.sign_in
    ).values_list("role", flat=True)
    rights = set(granted) & set(groups)
    return Actor(login, person, is_operator="operator" in rights, is_auditor="auditor" in rights)

"""Who is asking, and what they may do here. Worked out anew for every request."""

from collections.abc import Collection
from datetime import datetime

from accessops.company import Company, Service
from accessops.registers.models import DeskUser, Grant, Incident, Person
from accessops.usecases.base import Actor, NotAllowed, record
from accessops.usecases.grants import open_grants


def remember(login: str, name: str, groups: Collection[str]) -> DeskUser:
    """What the sign-in service has just said about somebody."""
    user, _ = DeskUser.objects.update_or_create(
        login=login, defaults={"name": name, "groups": sorted(groups)}
    )
    return user


def signed_in(login: str, now: datetime) -> None:
    record(Actor(login), "signed_in", login, now)


def signed_out(login: str, now: datetime) -> None:
    record(Actor(login), "signed_out", login, now)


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


# --- who may look at what


def answers_for(actor: Actor, service: Service) -> bool:
    return actor.login in {service.owner, service.deputy}


def may_see_accounts(actor: Actor, service: Service) -> bool:
    return actor.may_read_registers or answers_for(actor, service)


def may_see_person(actor: Actor, person: Person) -> bool:
    """The desk, the person, and the manager who asks for access on their behalf."""
    mine = actor.person is not None and person.manager_id == actor.person.pk
    return actor.may_read_registers or actor.is_person(person) or mine


def may_see_incident(actor: Actor, company: Company, incident: Incident) -> bool:
    """The desk, whoever it was passed to, and whoever answers for the service."""
    services = {service.id: service for service in company.services}
    service = services.get(incident.service)
    return (
        actor.may_read_registers
        or incident.escalated_to == actor.login
        or (service is not None and answers_for(actor, service))
    )

"""Whose agreement a request needs, and for how long access may be given."""

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from enum import StrEnum


class Voice(StrEnum):
    OWNER = "owner"  # answers for the service
    SECURITY = "security"  # the second pair of eyes for administrator rights


class RequestRefused(ValueError):
    """The request cannot be made like this; the message is meant for the person asking."""


@dataclass(frozen=True, slots=True)
class RoleTerms:
    voices: tuple[Voice, ...]
    max_days: int | None  # None: may be given without an end date


@dataclass(frozen=True, slots=True)
class Deciders:
    """Who may speak for each voice on one service. Either of a pair is enough."""

    owner: str
    deputy: str
    security: str
    security_deputy: str

    def speaking_for(self, voice: Voice) -> frozenset[str]:
        if voice is Voice.OWNER:
            return frozenset({self.owner, self.deputy})
        return frozenset({self.security, self.security_deputy})


def may_decide(
    voice: Voice, deciders: Deciders, involved: Collection[str], decided: Collection[str]
) -> frozenset[str]:
    """The people whose decision counts for `voice`.

    Not the one who asks nor the one who gets the access (`involved`), and nobody twice: two
    approvals are two different people.
    """
    return deciders.speaking_for(voice) - set(involved) - set(decided)


def can_be_approved(voices: Iterable[Voice], deciders: Deciders, involved: Collection[str]) -> bool:
    """Whether enough different people remain to approve a request by the people `involved`."""
    pools = [may_decide(voice, deciders, involved, ()) for voice in voices]
    if len(pools) <= 1:
        return all(pools)
    first, second = pools
    return bool(first) and bool(second) and len(first | second) > 1


def voice_of(
    login: str,
    outstanding: Collection[Voice],
    deciders: Deciders,
    involved: Collection[str],
    decided: Collection[str],
) -> Voice | None:
    """The voice this person speaks for now, or None when the decision is not theirs.

    Someone who could speak for either takes the one that leaves the other to somebody else.
    """
    mine = [
        voice for voice in outstanding if login in may_decide(voice, deciders, involved, decided)
    ]
    for voice in mine:
        rest = [other for other in outstanding if other is not voice]
        if all(may_decide(other, deciders, involved, {*decided, login}) for other in rest):
            return voice
    return mine[0] if mine else None


def check_days(terms: RoleTerms, days: int | None) -> None:
    if days is not None and days < 1:
        raise RequestRefused("Доступ надається щонайменше на один день.")
    if terms.max_days is None:
        return
    if days is None:
        raise RequestRefused(
            f"Ця роль видається лише на строк, не довше ніж на {terms.max_days} дн."
        )
    if days > terms.max_days:
        raise RequestRefused(f"Цю роль можна отримати не довше ніж на {terms.max_days} дн.")

"""When a domain ends, asked from its registry over RDAP (RFC 9083)."""

from datetime import UTC, datetime

from pydantic import AwareDatetime, BaseModel, Field

from accessops.connectors.http import Api
from accessops.ports import OutsideError


class _Event(BaseModel):
    action: str = Field(alias="eventAction")
    at: AwareDatetime = Field(alias="eventDate")


class _Domain(BaseModel):
    events: list[_Event] = []


class Rdap:
    def __init__(self, url: str) -> None:
        """`url`: a registry, or a service that redirects to the right one, such as rdap.org."""
        self._api = Api("rdap", url, outside_our_network=True)

    def ends_at(self, domain: str) -> datetime:
        found = self._api.read(
            _Domain, f"/domain/{domain}", headers={"Accept": "application/rdap+json"}
        )
        ends = [event.at for event in found.events if event.action == "expiration"]
        if not ends:
            # Some national registries leave it out on purpose.
            raise OutsideError(f"rdap: the registry does not say when {domain} ends")
        return ends[0].astimezone(UTC)

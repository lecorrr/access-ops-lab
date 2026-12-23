from contextlib import closing
from datetime import UTC, datetime

import pytest

from accessops.connectors.domains import Rdap
from accessops.ports import NotThere, OutsideError
from tests.connectors.server import Answer, site

EXPIRES = """{"objectClassName": "domain", "events": [
  {"eventAction": "registration", "eventDate": "2019-03-01T10:00:00Z"},
  {"eventAction": "expiration", "eventDate": "%s"}]}"""


def ends_at(answer: Answer) -> datetime:
    with site(GET_domain_dzvin=answer) as here:
        registry = Rdap(here.url)
        with closing(vars(registry)["_api"]):
            return registry.ends_at("dzvin")


@pytest.mark.parametrize("said", ["2027-08-20T21:30:00Z", "2027-08-21T00:30:00+03:00"])
def test_the_end_of_a_domain_is_read_in_any_zone(said: str) -> None:
    assert ends_at(Answer(body=EXPIRES % said)) == datetime(2027, 8, 20, 21, 30, tzinfo=UTC)


def test_the_registry_may_send_us_to_another_one() -> None:
    with site(GET_domain_dzvin=Answer(body=EXPIRES % "2027-08-20T21:30:00Z")) as registry:
        there = {"Location": f"{registry.url}/domain/dzvin"}
        assert ends_at(Answer(302, headers=there)).year == 2027


@pytest.mark.parametrize(
    ("answer", "kind", "problem"),
    [
        (Answer(404), NotThere, "rdap: GET /domain/dzvin answered 404"),
        (Answer(body="{}"), OutsideError, "the registry does not say when dzvin ends"),
        (Answer(body=EXPIRES % "2027-08-20T21:30:00"), OutsideError, "events.1.eventDate"),
        (Answer(body=EXPIRES % "next year"), OutsideError, "events.1.eventDate"),
    ],
)
def test_an_answer_without_a_date_is_an_error(
    answer: Answer, kind: type[OutsideError], problem: str
) -> None:
    with pytest.raises(kind, match=problem):
        ends_at(answer)

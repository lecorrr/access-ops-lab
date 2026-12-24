import time
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True, scope="package", params=["America/Los_Angeles", "Asia/Tokyo"])
def a_server_far_from_kyiv(request: pytest.FixtureRequest) -> Iterator[None]:
    """Django gives the process the company's own time zone, and then a calculation that forgets
    the zone is right by accident. The core has to be right on any server: on one where it is
    still yesterday, and on one where it is tomorrow already."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TZ", request.param)
        time.tzset()
        yield
    time.tzset()

from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest

from accessops.connectors.mattermost import LONGEST_POST, MattermostChat
from accessops.fakes import FakeChat
from accessops.ports import Chat, NewAccount, NotThere, SecretStore
from tests.contracts.conftest import lab, real
from tests.contracts.visitors import MattermostPlace, Place, good


@dataclass(frozen=True, slots=True)
class Room:
    chat: Chat
    reader: str  # somebody who has an account
    read: Callable[[str], list[str]]  # what was posted to a person or a channel, oldest first


@pytest.fixture(params=["fake", pytest.param("mattermost", marks=real)])
def room(request: pytest.FixtureRequest, newcomer: NewAccount) -> Iterator[Room]:
    if request.param == "fake":
        fake = FakeChat()
        fake.unknown |= {"#no-such-channel", "nobody.here"}
        yield Room(fake, "reader", lambda to: [text for where, text in fake.sent if where == to])
        return
    places: dict[str, Place] = request.getfixturevalue("live_places")
    store: SecretStore = request.getfixturevalue("live_secrets")
    place = places["mattermost"]
    assert isinstance(place, MattermostPlace)
    external_id = place.connector.create(newcomer, "member", "a-first-password-aA1")
    chat = MattermostChat(
        lab("DESK_MATTERMOST_URL"), lab("DESK_MATTERMOST_TEAM"), store, "ops/services/mattermost"
    )
    yield Room(chat, newcomer.login, lambda to: posts(place, to))
    vars(chat)["_api"].close()
    place.remove(external_id)
    place.close()


def posts(place: MattermostPlace, to: str) -> list[str]:
    """Read as the administrator that the desk is."""
    desk = place._desk()
    if to.startswith("#"):
        path = f"/teams/name/{lab('DESK_MATTERMOST_TEAM')}/channels/name/{to[1:]}"
        channel = good(desk.get(path)).json()["id"]
    else:
        pair = [
            good(desk.get(path)).json()["id"] for path in ("/users/me", f"/users/username/{to}")
        ]
        channel = good(desk.post("/channels/direct", json=pair)).json()["id"]
    answer = good(desk.get(f"/channels/{channel}/posts", params={"per_page": 5})).json()
    return [answer["posts"][post_id]["message"] for post_id in reversed(answer["order"])]


def test_a_person_and_a_channel_get_what_was_sent_to_them(room: Room) -> None:
    room.chat.send(room.reader, f"Доступ для {room.reader} відкрито")
    room.chat.send("#it-desk", f"Перевірка зв'язку: {room.reader}")
    assert room.read(room.reader) == [f"Доступ для {room.reader} відкрито"]
    assert room.read("#it-desk")[-1] == f"Перевірка зв'язку: {room.reader}"


def test_nothing_of_a_long_message_is_lost(room: Room) -> None:
    text = "".join(f"{number:07d} " for number in range(LONGEST_POST // 8 + 10))
    room.chat.send(room.reader, text)
    # The chat trims the ends of each post, so only what is not a space has to be the same.
    assert "".join(room.read(room.reader)).split() == text.split()


@pytest.mark.parametrize("to", ["nobody.here", "#no-such-channel"])
def test_whoever_is_not_in_the_chat_is_said_to_be_missing(room: Room, to: str) -> None:
    with pytest.raises(NotThere):
        room.chat.send(to, "Чи є тут хтось?")

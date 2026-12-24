from dataclasses import replace
from datetime import datetime

from accessops.core.access import Account
from accessops.ports import AlreadyThere, Full, NewAccount, NotThere, Refused, Unavailable


class FakeService:
    """The accounts of one service, with the sessions and tokens that closing has to end."""

    def __init__(self, *accounts: Account) -> None:
        self._accounts = {account.external_id: account for account in accounts}
        self._made = 0
        self.passwords: dict[str, str] = {}
        self.sessions: set[str] = set()  # external ids of people who are signed in
        self.tokens: dict[str, str] = {}  # personal token -> external id
        self.is_down = False
        self.refuses_new = False  # a clash that the list of accounts does not show
        self.refuses_to_enable = False
        self.places: int | None = None  # for active accounts; None: as many as you like
        self.answers_left: int | None = None  # and then it goes silent in the middle of the work
        self.loses_answers = False  # it does what it is asked, and nobody hears of it

    def accounts(self) -> list[Account]:
        self._answer()
        return sorted(self._accounts.values(), key=lambda account: account.login)

    def create(self, who: NewAccount, role: str, first_password: str) -> str:
        self._answer()
        if self.refuses_new or any(
            account.login == who.login or account.email.casefold() == who.email.casefold()
            for account in self._accounts.values()
        ):
            raise AlreadyThere(f"an account like {who.login} exists")
        self._need_a_place()
        self._made += 1
        external_id = f"id-{self._made}"
        self._accounts[external_id] = Account(external_id, who.login, who.email, role, active=True)
        self.passwords[external_id] = first_password
        self._done()
        return external_id

    def enable(self, external_id: str) -> None:
        if self.refuses_to_enable:
            raise Refused("the service does not let the desk enable accounts")
        self._need_a_place(external_id)
        self._change(external_id, active=True)
        self._done()

    def set_role(self, external_id: str, role: str) -> None:
        self._change(external_id, role=role)
        self._done()

    def set_first_password(self, external_id: str, password: str) -> None:
        self._change(external_id)
        self.passwords[external_id] = password
        self._done()

    def disable(self, external_id: str) -> None:
        self._change(external_id, active=False)
        self._done()  # the rest are further requests, which it never gets
        self.sessions.discard(external_id)
        self.tokens = {token: owner for token, owner in self.tokens.items() if owner != external_id}

    # --- what the desk cannot do, only the world outside

    def sign_in(self, external_id: str, at: datetime) -> None:
        self._change(external_id, last_seen=at)
        self.sessions.add(external_id)

    def add_by_hand(self, account: Account) -> None:
        self._accounts[account.external_id] = account

    def delete_by_hand(self, external_id: str) -> None:
        del self._accounts[external_id]

    def account(self, login: str) -> Account:
        return next(one for one in self._accounts.values() if one.login == login)

    def _change(self, external_id: str, **changes: object) -> None:
        self._answer()
        if external_id not in self._accounts:
            raise NotThere(f"no account {external_id}")
        self._accounts[external_id] = replace(self._accounts[external_id], **changes)  # type: ignore[arg-type]  # callers name real fields

    def _need_a_place(self, external_id: str = "") -> None:
        """Whoever is in already needs no other place."""
        taken = sum(one.active for one in self._accounts.values() if one.external_id != external_id)
        if self.places is not None and taken >= self.places:
            raise Full("the service takes nobody else")

    def _answer(self) -> None:
        if self.is_down or self.answers_left == 0:
            raise Unavailable("the service does not answer")
        if self.answers_left is not None:
            self.answers_left -= 1

    def _done(self) -> None:
        if self.loses_answers:
            raise Unavailable("the answer did not come in time")

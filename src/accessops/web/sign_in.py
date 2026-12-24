"""Signing in through Keycloak. The desk has no passwords of its own."""

import logging
from typing import Any

import jwt
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.core.exceptions import SuspiciousOperation
from django.db.models import QuerySet
from django.dispatch import receiver
from django.http import HttpRequest
from django.utils.http import urlencode
from mozilla_django_oidc.auth import OIDCAuthenticationBackend

from accessops.registers.models import DeskUser
from accessops.usecases import who
from accessops.web import register

log = logging.getLogger(__name__)


class SignIn(OIDCAuthenticationBackend):  # type: ignore[misc]  # the library has no types
    """The library's sign-in with three things it leaves to us.

    It does not look at whom a token was issued by or for, so a token that another client of the
    same Keycloak received would do. And it recognises people by email, which they can change.
    """

    def authenticate(self, request: HttpRequest | None, **kwargs: Any) -> DeskUser | None:
        try:
            user: DeskUser | None = super().authenticate(request, **kwargs)
        except OSError as error:  # what requests raises: no answer, or an answer that is an error
            log.error("signing in failed", extra={"problem": type(error).__name__})
            return None
        return user

    def get_payload_data(self, token: str, key: Any) -> dict[str, Any]:
        try:
            payload: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[settings.OIDC_RP_SIGN_ALGO],
                audience=settings.OIDC_RP_CLIENT_ID,
                issuer=settings.SIGN_IN_URL,
                leeway=10,
                options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]},
            )
        except jwt.InvalidTokenError as error:
            raise SuspiciousOperation(f"the token was refused: {type(error).__name__}") from error
        return payload

    def get_userinfo(
        self, access_token: str, id_token: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return payload  # signed, checked, and it has everything we need

    def verify_claims(self, claims: dict[str, Any]) -> bool:
        groups = claims.get("groups")
        return (
            isinstance(claims.get("preferred_username"), str)
            and isinstance(groups, list)
            and all(isinstance(group, str) for group in groups)
        )

    def filter_users_by_claims(self, claims: dict[str, Any]) -> QuerySet[DeskUser]:
        return DeskUser.objects.filter(login=claims["preferred_username"])

    def create_user(self, claims: dict[str, Any]) -> DeskUser:
        login = claims["preferred_username"]
        return who.remember(login, claims.get("name") or login, claims["groups"])

    def update_user(self, user: DeskUser, claims: dict[str, Any]) -> DeskUser:
        return self.create_user(claims)


def sign_out_url(request: HttpRequest) -> str:
    """End the session at Keycloak too; otherwise the next click signs the person in again."""
    query = {
        "client_id": settings.OIDC_RP_CLIENT_ID,
        "id_token_hint": request.session.get("oidc_id_token", ""),
        "post_logout_redirect_uri": request.build_absolute_uri(settings.LOGOUT_REDIRECT_URL),
    }
    return f"{settings.SIGN_IN_URL}/protocol/openid-connect/logout?{urlencode(query)}"


@receiver(user_logged_in, dispatch_uid="desk-signed-in")
def _signed_in(sender: object, request: HttpRequest, user: DeskUser, **kwargs: Any) -> None:
    who.signed_in(user.login, register.now())
    request.session.clear_expired()  # of everybody: there is no other place that would do it


@receiver(user_logged_out, dispatch_uid="desk-signed-out")
def _signed_out(
    sender: object, request: HttpRequest, user: DeskUser | AnonymousUser | None, **kwargs: Any
) -> None:
    if isinstance(user, DeskUser):
        who.signed_out(user.login, register.now())

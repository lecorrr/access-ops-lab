"""The settings of the pages. The runner has none of these, and the pages have none of its keys."""

import os

from django.utils.csp import CSP

from accessops.settings import *  # noqa: F403
from accessops.settings import BASE_DIR, INSTALLED_APPS, flag, required

INSTALLED_APPS = [
    *INSTALLED_APPS,
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accessops.web",
]
MIDDLEWARE = [
    "accessops.web.watched.Watched",
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Asks the sign-in service again every quarter of an hour, without bothering the person.
    "mozilla_django_oidc.middleware.SessionRefresh",
    "accessops.web.door.Door",
]
ROOT_URLCONF = "accessops.web.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "web" / "templates"],
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.messages.context_processors.messages",
                "accessops.web.shown.desk",
            ],
            "builtins": ["accessops.web.templatetags.desk"],
        },
    }
]

STATIC_URL = "/static/"
STATIC_ROOT = os.environ.get("DESK_STATIC_DIR", str(BASE_DIR / "collected-static"))
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},  # nothing is uploaded
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# --- signing in

AUTHENTICATION_BACKENDS = ["accessops.web.sign_in.SignIn"]
SIGN_IN_URL = required("DESK_SIGN_IN_URL").rstrip("/")  # as browsers see it; names the issuer
_from_here = os.environ.get("DESK_SIGN_IN_URL_INSIDE", SIGN_IN_URL).rstrip("/")
OIDC_RP_CLIENT_ID = "desk"
OIDC_RP_CLIENT_SECRET = required("DESK_OIDC_CLIENT_SECRET")
OIDC_RP_SCOPES = "openid profile"
OIDC_RP_SIGN_ALGO = "RS256"
OIDC_USE_PKCE = True
OIDC_OP_AUTHORIZATION_ENDPOINT = f"{SIGN_IN_URL}/protocol/openid-connect/auth"
OIDC_OP_TOKEN_ENDPOINT = f"{_from_here}/protocol/openid-connect/token"
OIDC_OP_JWKS_ENDPOINT = f"{_from_here}/protocol/openid-connect/certs"
OIDC_OP_USER_ENDPOINT = f"{_from_here}/protocol/openid-connect/userinfo"
OIDC_OP_LOGOUT_URL_METHOD = "accessops.web.sign_in.sign_out_url"
OIDC_STORE_ID_TOKEN = True  # the sign-out page of Keycloak wants to see it
OIDC_RENEW_ID_TOKEN_EXPIRY_SECONDS = 15 * 60
OIDC_TIMEOUT = 10
LOGIN_URL = "oidc_authentication_init"
LOGIN_REDIRECT_URL = "/"
LOGIN_REDIRECT_URL_FAILURE = "/signed-out/"
LOGOUT_REDIRECT_URL = "/signed-out/"

SESSION_COOKIE_AGE = 10 * 60 * 60
# On localhost all the services of the lab share one cookie jar, so ours say whose they are.
SESSION_COOKIE_NAME = "desk_session"
SESSION_COOKIE_SAMESITE = "Lax"  # Strict would lose the session on the way back from Keycloak
CSRF_COOKIE_NAME = "desk_csrf"
CSRF_COOKIE_HTTPONLY = True
CSRF_FAILURE_VIEW = "accessops.web.views.errors.stale_form"
MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"

# --- what the browser may do with a page

SECURE_CSP = {
    "default-src": [CSP.NONE],
    "style-src": [CSP.SELF],
    "img-src": [CSP.SELF],
    # Signing out is a form that ends at the sign-in service.
    "form-action": [CSP.SELF, "/".join(SIGN_IN_URL.split("/", 3)[:3])],
    "frame-ancestors": [CSP.NONE],
    "base-uri": [CSP.NONE],
}
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# Off only in the lab, where everything is on localhost.
HTTPS = flag("DESK_HTTPS", default=True)
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = HTTPS
SECURE_HSTS_SECONDS = 365 * 24 * 60 * 60 if HTTPS else 0
# The proxy in front sets this header itself and drops the one a client sends.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if HTTPS else None

# Forms are short. The user list of a service is the one thing that comes as a file.
DATA_UPLOAD_MAX_MEMORY_SIZE = 256 * 1024
USER_LIST_MAX_BYTES = 2 * 1024 * 1024

# The monitoring shows this when it reports an alert.
ALERT_TOKEN = required("DESK_ALERT_TOKEN")
# When everything fails at once it reports everything at once, 0.9 KB for each alert, and it does
# not repeat a report that was refused.
ALERTS_MAX_BYTES = 8 * 1024 * 1024

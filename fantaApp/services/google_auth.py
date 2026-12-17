"""Sign in with Google (#363): OAuth 2.0 authorization code flow + OpenID Connect.

1. authorization_url(): the browser goes to Google with a random `state` (stops
   forged callbacks, i.e. CSRF on login) and `nonce` (stops a replayed id_token),
   both kept in the session.
2. Google sends the browser back to the callback with a one-time `code`.
3. fetch_claims(): the server swaps the code for an id_token (a JWT signed by
   Google) and verifies signature, audience, issuer, expiry and nonce.
4. find_user(): the verified claims point to an existing user, or to nobody
   (then the view starts the sign-up).
"""

import re
import secrets
import ssl
from urllib.parse import urlencode

import certifi
import jwt
import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ["https://accounts.google.com", "accounts.google.com"]

SESSION_STATE = "google_oauth_state"
SESSION_NONCE = "google_oauth_nonce"

# One client per process: it caches Google's signing keys between requests.
# PyJWKClient uses urllib, which relies on the system certificates (missing in
# the python.org builds for macOS): use certifi's, like requests does.
_jwks_client = jwt.PyJWKClient(
    JWKS_URL, timeout=10, ssl_context=ssl.create_default_context(cafile=certifi.where())
)


class GoogleAuthError(Exception):
    """The Google sign-in cannot be trusted or completed."""


def is_enabled():
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def _redirect_uri(request):
    # Must match, character by character, a redirect URI of the OAuth client.
    return request.build_absolute_uri(reverse("google_callback"))


def authorization_url(request):
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    request.session[SESSION_STATE] = state
    request.session[SESSION_NONCE] = nonce
    params = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": _redirect_uri(request),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "prompt": "select_account",
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def fetch_claims(request, code, state):
    """Verified id_token claims for the callback's code; GoogleAuthError if not trusted."""
    # pop: state and nonce are single use.
    expected_state = request.session.pop(SESSION_STATE, None)
    nonce = request.session.pop(SESSION_NONCE, None)
    if not (expected_state and state and secrets.compare_digest(state, expected_state)):
        raise GoogleAuthError("state mismatch")
    if not code:
        raise GoogleAuthError("missing code")

    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.GOOGLE_CLIENT_ID,
                "client_secret": settings.GOOGLE_CLIENT_SECRET,
                "redirect_uri": _redirect_uri(request),
                "grant_type": "authorization_code",
            },
            timeout=10,
        )
        response.raise_for_status()
        id_token = response.json()["id_token"]
    except (requests.RequestException, ValueError, KeyError) as error:
        raise GoogleAuthError("token exchange failed") from error

    return verify_id_token(id_token, nonce)


def verify_id_token(id_token, nonce):
    try:
        key = _jwks_client.get_signing_key_from_jwt(id_token).key
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=settings.GOOGLE_CLIENT_ID,
            issuer=ISSUERS,
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.PyJWTError as error:
        raise GoogleAuthError("invalid id_token") from error

    if not (nonce and secrets.compare_digest(claims.get("nonce", ""), nonce)):
        raise GoogleAuthError("nonce mismatch")
    # Only a verified email may be linked to an existing account: otherwise
    # anyone could claim someone else's address.
    if not (claims.get("email") and claims.get("email_verified")):
        raise GoogleAuthError("email not verified")
    return claims


def find_user(claims):
    """The user of these claims, linking Google to an account with the same email.

    None means nobody: the caller starts the sign-up.
    """
    User = get_user_model()
    user = User.objects.filter(google_sub=claims["sub"]).first()
    if user:
        return user

    user = User.objects.filter(email__iexact=claims["email"]).first()
    if user is None:
        return None
    if user.google_sub:
        # Same email, but a different Google account is already linked.
        raise GoogleAuthError("email linked to another Google account")
    user.google_sub = claims["sub"]
    user.save(update_fields=["google_sub"])
    return user


def suggest_username(email):
    """Free username from the email's local part, for the sign-up form."""
    User = get_user_model()
    # Same characters as Django's UnicodeUsernameValidator; room for a suffix.
    base = re.sub(r"[^\w.@+-]", "", email.split("@")[0])[:140] or "pilota"
    candidate, n = base, 1
    while User.objects.filter(username__iexact=candidate).exists():
        n += 1
        candidate = f"{base}{n}"
    return candidate

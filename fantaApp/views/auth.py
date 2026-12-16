import logging

from django.shortcuts import render, redirect
from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.utils.http import url_has_allowed_host_and_scheme
from ..forms import creations
from ..services import google_auth

# Session keys of the Google sign-in (#363).
GOOGLE_NEXT = "google_next"
GOOGLE_SIGNUP = "google_signup"
MODEL_BACKEND = "django.contrib.auth.backends.ModelBackend"

logger = logging.getLogger(__name__)


def safe_next_url(request):
    """Destinazione richiesta con ?next=, se punta dentro al sito.

    Serve agli inviti: il link porta a una pagina protetta, quindi chi non è
    autenticato viene dirottato sul login e deve tornare all'invito, non alla
    dashboard. La validazione impedisce che un ?next= manomesso rimandi
    l'utente appena autenticato su un dominio esterno.
    """
    candidate = request.POST.get("next") or request.GET.get("next")
    if candidate and url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return None


@login_required
def logout(request):
    auth_logout(request)
    return redirect("home")


def register(request):
    next_url = safe_next_url(request)

    if request.method == "POST":
        form_register = creations.CustomUserRegistrationForm(request.POST)
        if form_register.is_valid():
            user = form_register.save()
            # Si entra subito, senza ripassare dal login: chi arriva da un invito
            # torna all'invito (next), gli altri vanno ai loro campionati.
            auth_login(request, user, backend=MODEL_BACKEND)
            messages.success(
                request, f"Benvenuto, {user.username}: il tuo account è pronto."
            )
            return redirect(next_url or "user_dashboard")
    else:
        form_register = creations.CustomUserRegistrationForm()

    return render(
        request,
        "fantaApp/register.html",
        {
            "form_register": form_register,
            "password_rules": creations.password_rules(),
            "next": next_url,
            "google_enabled": google_auth.is_enabled(),
        },
    )


def login(request):
    next_url = safe_next_url(request)

    if request.method == "POST":
        form_login = creations.UsernameOrEmailAuthenticationForm(request.POST)
        if form_login.is_valid():
            user = form_login.get_user()
            auth_login(request, user)
            return redirect(next_url or "user_dashboard")
        # Credenziali errate: oltre al riquadro nel form si mostra un toast, cosi'
        # l'errore si nota anche senza rileggere la pagina.
        for error in form_login.non_field_errors():
            messages.error(request, error)
    else:
        form_login = creations.UsernameOrEmailAuthenticationForm()

    return render(
        request,
        "fantaApp/login.html",
        {
            "form_login": form_login,
            "next": next_url,
            "google_enabled": google_auth.is_enabled(),
        },
    )


def google_login(request):
    """Send the browser to Google; ?next= is kept for after the callback."""
    if not google_auth.is_enabled():
        raise Http404
    request.session[GOOGLE_NEXT] = safe_next_url(request)
    return redirect(google_auth.authorization_url(request))


def google_callback(request):
    next_url = request.session.pop(GOOGLE_NEXT, None)
    if "error" in request.GET:
        # The user closed Google's screen or refused consent.
        messages.info(request, "Accesso con Google annullato.")
        return redirect("login")

    try:
        claims = google_auth.fetch_claims(
            request, request.GET.get("code"), request.GET.get("state")
        )
        user = google_auth.find_user(claims)
    except google_auth.GoogleAuthError:
        # The player only sees "riprova": the cause goes to the server log.
        logger.warning("Google sign-in failed", exc_info=True)
        messages.error(request, "Accesso con Google non riuscito: riprova.")
        return redirect("login")

    if user is None:
        # New to the site: only the claims the sign-up needs, until the
        # username is chosen.
        request.session[GOOGLE_SIGNUP] = {
            "sub": claims["sub"],
            "email": claims["email"],
            "given_name": claims.get("given_name", ""),
            "family_name": claims.get("family_name", ""),
            "next": next_url,
        }
        return redirect("google_signup")

    if not user.is_active:
        messages.error(request, "Questo account è disattivato.")
        return redirect("login")
    auth_login(request, user, backend=MODEL_BACKEND)
    return redirect(next_url or "user_dashboard")


def google_signup(request):
    """Last step of the sign-up with Google: choose the username."""
    pending = request.session.get(GOOGLE_SIGNUP)
    if not pending:
        return redirect("login")

    if request.method == "POST":
        form = creations.GoogleSignupForm(request.POST)
        if form.is_valid():
            # The same email may have been registered meanwhile (e.g. in
            # another tab): then link to it instead of failing on the unique email.
            try:
                user = google_auth.find_user(pending)
            except google_auth.GoogleAuthError:
                del request.session[GOOGLE_SIGNUP]
                messages.error(request, "Accesso con Google non riuscito: riprova.")
                return redirect("login")
            if user is None:
                user = form.save(commit=False)
                user.email = pending["email"]
                user.first_name = pending["given_name"][:150]
                user.last_name = pending["family_name"][:150]
                user.google_sub = pending["sub"]
                # Only Google until a password is set in Account → Sicurezza.
                user.set_unusable_password()
                user.save()
                messages.success(
                    request, f"Benvenuto, {user.username}: il tuo account è pronto."
                )
            del request.session[GOOGLE_SIGNUP]
            auth_login(request, user, backend=MODEL_BACKEND)
            return redirect(pending["next"] or "user_dashboard")
    else:
        form = creations.GoogleSignupForm(
            initial={"username": google_auth.suggest_username(pending["email"])}
        )

    return render(
        request,
        "fantaApp/google_signup.html",
        {"form": form, "email": pending["email"]},
    )

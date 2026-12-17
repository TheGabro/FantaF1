from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from fantaApp.forms.account import ChangePasswordForm, SetNewPasswordForm
from fantaApp.forms.creations import password_rules


@login_required
def security(request):
    """Account → Sicurezza: cambio password, restando collegati (#98).

    Users who signed up with Google have no password (#363): they set one
    without the current one, and can then also sign in with it.
    """
    has_password = request.user.has_usable_password()
    form_class = ChangePasswordForm if has_password else SetNewPasswordForm
    if request.method == "POST":
        form = form_class(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            # Senza questo il cambio password chiuderebbe la sessione in corso.
            update_session_auth_hash(request, user)
            messages.success(
                request, "Password cambiata." if has_password else "Password impostata."
            )
            return redirect("account_security")
    else:
        form = form_class(request.user)

    return render(
        request,
        "fantaApp/account/security.html",
        {
            "account_page": "security",
            "form": form,
            "has_password": has_password,
            "password_rules": password_rules(),
        },
    )

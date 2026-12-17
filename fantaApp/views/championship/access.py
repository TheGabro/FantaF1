"""Chi può aprire le pagine di un campionato (#50).

Un campionato pubblico lo vedono tutti gli utenti collegati; un privato solo i
suoi giocatori e i suoi manager, anche quelli che non giocano. Gli altri tornano
a I miei campionati con un messaggio. Si entra in un privato con una richiesta
ai manager (#75), dalla pagina di iscrizione, che quindi resta aperta.
"""

from functools import wraps

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect

from fantaApp.models import Championship, ChampionshipJoinRequest, ChampionshipPlayer
from fantaApp.services import helper


def can_view_championship(user, championship) -> bool:
    """True se l'utente può aprire le pagine del campionato."""
    if not championship.is_private:
        return True
    return ChampionshipPlayer.objects.filter(
        user=user, championship=championship
    ).exists() or helper.is_championship_manager(user, championship)


def championship_visible(view):
    """Decoratore per le viste con championship_id, da mettere sotto
    @login_required: chi non è collegato va ancora al login. Un id che non
    esiste resta 404. Il test sulla copertura degli URL controlla che ogni
    pagina del campionato lo usi, tranne l'iscrizione."""

    @wraps(view)
    def wrapper(request, championship_id, *args, **kwargs):
        championship = get_object_or_404(Championship, pk=championship_id)
        if can_view_championship(request.user, championship):
            return view(request, championship_id, *args, **kwargs)

        if ChampionshipJoinRequest.objects.filter(
            user=request.user,
            championship=championship,
            status=ChampionshipJoinRequest.Status.PENDING,
        ).exists():
            messages.error(
                request,
                f"La tua richiesta per «{championship.name}» è in attesa del manager.",
            )
        else:
            messages.error(
                request,
                f"«{championship.name}» è privato: lo vedono solo i suoi giocatori "
                "e i suoi manager.",
            )
        return redirect("user_dashboard")

    wrapper.championship_visible = True
    return wrapper

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from fantaApp.models import (
    Championship,
    ChampionshipJoinRequest,
    ChampionshipManager,
    ChampionshipPlayer,
    League,
)
from fantaApp.services import enrollment, helper, join_requests
from fantaApp.views import dashboard
from fantaApp.views.championship.access import championship_visible


@login_required
@championship_visible
def players(request, championship_id):
    """Manage → Players (#70): enrolled players grouped by league, managers only."""
    championship, _, context = dashboard._section_context(
        request, championship_id, "manage_players"
    )

    # Hiding the tab is not access control: anyone can type the URL.
    if not context["is_manager"]:
        messages.error(request, "Questa sezione è riservata ai manager del campionato.")
        return redirect("championship_dashboard", championship_id=championship.id)

    context.update(
        {
            # Two queries in total (leagues + players with their user), however
            # many leagues and players there are.
            "leagues": championship.leagues.order_by("id").prefetch_related(
                Prefetch(
                    "participants",
                    queryset=ChampionshipPlayer.objects.select_related("user").order_by(
                        "player_name"
                    ),
                )
            ),
            # A set: the template checks membership once per player row.
            "manager_user_ids": set(
                championship.managers.values_list("user_id", flat=True)
            ),
            "board": _next_weekend_board(championship, context["open_weekends"]),
            # #75: requests to join a private championship, oldest first.
            "pending_requests": championship.join_requests.filter(
                status=ChampionshipJoinRequest.Status.PENDING
            ).select_related("user"),
            "approval_open": enrollment.approval_open(championship),
        }
    )
    return render(request, "fantaApp/championship_manage_players.html", context)


def _next_weekend_board(championship, open_weekends):
    """#71: who still has picks to make for the next weekend, one row per player.

    Only the sessions still open: the started ones can no longer be chosen.
    "Done" means a saved choice, the same rule as "Prossimo weekend". Constant
    queries: players, grids and one per choice type, however many players.
    """
    if not open_weekends:
        return None
    next_weekend = open_weekends[0]
    sessions = next_weekend["sessions"]
    dashboard._mark_missing_grids(sessions)
    chosen = dashboard._players_with_choice(championship, sessions)

    rows = []
    for player in (
        ChampionshipPlayer.objects.filter(championship=championship)
        .select_related("league")
        .order_by("player_name")
    ):
        cells = [
            player.id in chosen[(session["entity"], session["event"].id)]
            for session in sessions
        ]
        rows.append({"player": player, "cells": cells, "missing": cells.count(False)})
    # Who still has to choose first; sort() is stable, so names stay in order.
    rows.sort(key=lambda row: row["missing"] == 0)
    return {
        "weekend": next_weekend["weekend"],
        "sessions": sessions,
        "rows": rows,
        "players_missing": sum(1 for row in rows if row["missing"]),
    }


@login_required
@championship_visible
@require_POST
def promote_manager(request, championship_id, player_id):
    """Make a player of this championship a manager. All managers are peers."""
    championship = get_object_or_404(Championship, pk=championship_id)

    if not helper.is_championship_manager(request.user, championship):
        messages.error(request, "Solo un manager può nominare altri manager.")
        return redirect("championship_dashboard", championship_id=championship.id)

    # Filtering by championship too: a manager of A must not be able to
    # promote someone by passing the id of a player of championship B.
    player = get_object_or_404(
        ChampionshipPlayer.objects.select_related("user"),
        pk=player_id,
        championship=championship,
    )

    _, created = ChampionshipManager.objects.get_or_create(
        user=player.user, championship=championship
    )
    if created:
        messages.success(request, f"{player.player_name} ora è manager del campionato.")
    else:
        messages.info(request, f"{player.player_name} era già manager del campionato.")

    return redirect("championship_manage_players", championship_id=championship.id)


@login_required
@championship_visible
@require_POST
def demote_manager(request, championship_id, player_id):
    """Take the manager role away from a player. The last manager cannot leave."""
    championship = get_object_or_404(Championship, pk=championship_id)

    if not helper.is_championship_manager(request.user, championship):
        messages.error(request, "Solo un manager può togliere il ruolo a un altro manager.")
        return redirect("championship_dashboard", championship_id=championship.id)

    player = get_object_or_404(
        ChampionshipPlayer.objects.select_related("user"),
        pk=player_id,
        championship=championship,
    )

    with transaction.atomic():
        # Locking the championship row serializes demotions: two managers
        # removing each other at the same time cannot leave it with none.
        Championship.objects.select_for_update().get(pk=championship.pk)
        managers = ChampionshipManager.objects.filter(championship=championship)
        if not managers.filter(user=player.user).exists():
            messages.info(request, f"{player.player_name} non è manager del campionato.")
            return redirect("championship_manage_players", championship_id=championship.id)
        if managers.count() == 1:
            messages.error(
                request,
                "Il campionato deve avere almeno un manager: nominane un altro prima.",
            )
            return redirect("championship_manage_players", championship_id=championship.id)
        managers.filter(user=player.user).delete()

    if player.user == request.user:
        # The page is no longer theirs to see.
        messages.success(request, "Non sei più manager del campionato.")
        return redirect("championship_dashboard", championship_id=championship.id)

    messages.success(request, f"{player.player_name} non è più manager del campionato.")
    return redirect("championship_manage_players", championship_id=championship.id)


def _decide_join_request(request, championship_id, request_id, decide):
    """Shared by accept/reject: manager check, then the service does the rest."""
    championship = get_object_or_404(Championship, pk=championship_id)
    if not helper.is_championship_manager(request.user, championship):
        messages.error(request, "Solo un manager può gestire le richieste di accesso.")
        return redirect("championship_dashboard", championship_id=championship.id)

    # Filtering by championship too: a manager of A must not decide requests of B.
    join_request = get_object_or_404(
        ChampionshipJoinRequest, pk=request_id, championship=championship
    )
    try:
        decide(join_request)
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
    return redirect("championship_manage_players", championship_id=championship.id)


@login_required
@championship_visible
@require_POST
def accept_join_request(request, championship_id, request_id):
    """Accept a join request, enrolling the player in the league the manager picked."""

    def accept(join_request):
        league_id = request.POST.get("league", "")
        league = League.objects.filter(pk=league_id).first() if league_id.isdigit() else None
        if league is None:
            raise ValidationError("Scegli la lega in cui inserire il giocatore.")
        join_requests.approve(join_request, by=request.user, league=league)
        messages.success(request, f"{join_request.player_name} è entrato in «{league.name}».")

    return _decide_join_request(request, championship_id, request_id, accept)


@login_required
@championship_visible
@require_POST
def reject_join_request(request, championship_id, request_id):
    """Reject a join request; the user can send a new one later."""

    def reject(join_request):
        join_requests.reject(join_request, by=request.user)
        messages.info(request, f"Richiesta di {join_request.player_name} rifiutata.")

    return _decide_join_request(request, championship_id, request_id, reject)
